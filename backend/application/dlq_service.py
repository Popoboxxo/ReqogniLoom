"""
ARCH-L1-004 ApplicationService — DLQ service (COMP-AS-016 companion).

Provides admin-only inspection and replay of the Domain-Event Dead-Letter
Queue (REQ-L3-DEB-007). Backed by ``application.models.DomainEventDLQ``
and the ``DomainEventBus`` outbox.

Public API (used by the MCP AuditToolGroup, see ``mcp_server/tools/audit.py``):

  DlqService.list_dlq(ctx, event_type=None, limit=100)
      -> List[DomainEventDLQ]
  DlqService.replay_dlq_event(ctx, event_id)
      -> DomainEventDLQ  (the row that was just re-queued)

Both methods enforce the admin role via :class:`ServiceBase`.

Replay semantics
----------------
A replayed event is **re-inserted into the Outbox** with a fresh
``retry_count=0`` and ``published=False``. The DLQ row is removed in the
same atomic block. The event then re-enters the normal
``poll_and_dispatch`` cycle; subscribers will be invoked again on the next
worker tick. This matches the standard "dead-letter replay" pattern: the
event gets a fresh retry budget and is observable in the outbox
monitoring the same way as a never-dispatched event.

Architecture:
  docs/se/se/L1/Gesamtsystem/L2/ApplicationServiceSystem/
    Components/COMP-AS-016_DomainEventBus/
      L3_COMP-AS-016_DomainEventBus_Architecture.md
"""
from __future__ import annotations

import logging
from uuid import UUID

from django.db import transaction

from application.base import (
    NotFoundError,
    ServiceBase,
)
from application.models import DomainEventDLQ, DomainEventOutbox
from auth_tenancy.context import AuthContext
from persistence.models import Workspace

logger = logging.getLogger(__name__)


# Hard cap to match BackupService / AuditLogQuery (defensive against accidental
# large pulls from MCP clients).
LIST_LIMIT_CAP: int = 1000
DEFAULT_LIMIT: int = 100


class DlqService:
    """Admin-only operations on the Domain-Event Dead-Letter Queue.

    Public surface (see ``backend/admin_ops/services/INTERFACES.md`` §2.1
    for the parallel BackupService contract):

    * :meth:`list_dlq`      — admin overview listing of DLQ entries.
    * :meth:`replay_dlq_event` — re-insert a single event into the Outbox.

    Stateless. All callers must have the ``admin`` role.
    """

    # ------------------------------------------------------------------
    # Read: list
    # ------------------------------------------------------------------

    def list_dlq(
        self,
        ctx: AuthContext,
        *,
        workspace_id: UUID,
        event_type: str | None = None,
        limit: int = DEFAULT_LIMIT,
    ) -> list[DomainEventDLQ]:
        """Return DLQ entries for one workspace, ordered by ``-moved_at`` (admin-only).

        Args:
            ctx: Caller AuthContext (must have the ``admin`` role).
            workspace_id: Target workspace. Required — security fix:
                ``DomainEventDLQ`` is a plain (non-tenant-scoped) model
                keyed by a bare ``workspace_id`` UUID field, not an FK, so
                ``DomainEventDLQ.objects`` was never filtered at all —
                previously this returned every DLQ row across every
                workspace of every tenant in the system. Ownership is
                verified via ``Workspace.objects`` (tenant-scoped), which
                also makes a foreign-tenant workspace_id indistinguishable
                from an unknown one (ADR-03).
            event_type: Optional filter on ``DomainEventDLQ.event_type``.
            limit: Maximum number of rows to return (1..LIST_LIMIT_CAP,
                default DEFAULT_LIMIT=100). Negative or non-integer
                inputs are coerced to safe defaults.

        Returns:
            List of :class:`DomainEventDLQ` rows. The QuerySet is
            evaluated into a list before the function returns so the
            caller may iterate it outside a DB transaction.

        Raises:
            NotFoundError: workspace_id does not exist for this tenant.
        """
        ServiceBase._assert_permission(ctx, "admin")
        ServiceBase._set_tenant_context(ctx)

        if not Workspace.objects.filter(id=workspace_id).exists():
            raise NotFoundError(f"Workspace {workspace_id} not found")

        try:
            parsed_limit = int(limit or DEFAULT_LIMIT)
        except (TypeError, ValueError):
            parsed_limit = DEFAULT_LIMIT
        safe_limit = max(1, min(parsed_limit, LIST_LIMIT_CAP))

        qs = (
            DomainEventDLQ.objects.filter(workspace_id=workspace_id)
            .order_by("-moved_at")
        )
        if event_type:
            qs = qs.filter(event_type=event_type)
        return list(qs[:safe_limit])

    # ------------------------------------------------------------------
    # Write: replay
    # ------------------------------------------------------------------

    def replay_dlq_event(
        self, ctx: AuthContext, event_id: UUID, *, workspace_id: UUID
    ) -> _DlqSnapshot:
        """Re-insert a DLQ event into the Outbox and remove the DLQ row.

        Admin-only. The replay is atomic: either both the new outbox row
        and the DLQ deletion happen, or neither does. The original DLQ
        row is returned to the caller so it can be reported back in the
        MCP response (with the original error_message, retry_count, etc.)
        — the actual replayed event is the new outbox row.

        Args:
            ctx: Caller AuthContext (must have the ``admin`` role).
            event_id: UUID of the original :class:`DomainEventDLQ.event_id`.
            workspace_id: Workspace the event belongs to. Required — see
                ``list_dlq``'s docstring for why (DomainEventDLQ has no
                tenant scoping of its own; this previously let an admin of
                ANY workspace, in ANY tenant, replay ANY other tenant's
                DLQ event just by supplying its event_id).

        Returns:
            The `_DlqSnapshot` of the removed DLQ row (snapshot fields before delete).

        Raises:
            PermissionDeniedError: If the caller is not an admin.
            NotFoundError: If no DLQ row with the given ``event_id`` exists
                in ``workspace_id`` for this tenant.
        """
        ServiceBase._assert_permission(ctx, "admin")
        ServiceBase._set_tenant_context(ctx)

        if not Workspace.objects.filter(id=workspace_id).exists():
            raise NotFoundError(f"Workspace {workspace_id} not found")

        with transaction.atomic():
            dlq_row = (
                DomainEventDLQ.objects
                .filter(event_id=event_id, workspace_id=workspace_id)
                .first()
            )
            if dlq_row is None:
                raise NotFoundError(
                    f"DomainEventDLQ entry with event_id={event_id} not found."
                )

            # Snapshot fields before we delete the DLQ row.
            snapshot_event_id = dlq_row.event_id
            snapshot_event_type = dlq_row.event_type
            snapshot_workspace_id = dlq_row.workspace_id
            snapshot_entity_id = dlq_row.entity_id
            snapshot_payload = dict(dlq_row.payload or {})
            snapshot_error_message = dlq_row.error_message
            snapshot_retry_count = dlq_row.retry_count

            # Re-insert into the outbox with a fresh budget.
            #
            # Both budgets are reset (issue #2588): an event that sits in the
            # DLQ carries an exhausted one by definition, so replaying it with
            # the counters intact would put it straight back into the DLQ on the
            # next poll cycle without a single new attempt. ``reclaim_count`` is
            # reset for the same reason on the lost-worker budget — a replay is
            # a new delivery sequence, and the prior attempts are still recorded
            # in the DLQ row's error message (which names the exhausted budget
            # and its count) and in the audit entry below, with the historical
            # ``retry_count`` carried in ``previous_retry_count``.
            #
            # #1183 / A4: stamp the tenant anchor. The caller is an admin whose
            # ``ctx.tenant_id`` was just verified against this ``workspace_id``
            # via the tenant-scoped ``Workspace.objects``, and DRF authentication
            # armed ``app.current_tenant`` to the same value — so the staged
            # ``as_*`` policy's WITH CHECK accepts the row under enforcement.
            # Never derive the tenant from the (untrusted) DLQ payload.
            DomainEventOutbox.objects.create(
                event_id=snapshot_event_id,
                event_type=snapshot_event_type,
                workspace_id=snapshot_workspace_id,
                entity_id=snapshot_entity_id,
                payload=snapshot_payload,
                published=False,
                retry_count=0,
                reclaim_count=0,
                tenant_id=ctx.tenant_id,
            )

            dlq_row.delete()

            ServiceBase._audit(
                ctx,
                # "events.replay" is the AuditEntry.OP_EVENTS_REPLAY choice
                # (#626). The pre-#1183 value "replay" matched no choice, so
                # full_clean() rejected it and a *successful* replay aborted in
                # this audit write (the replay is only reachable directly or via
                # tests because the MCP handoff suppresses _audit). Fixed while
                # adding the tenant stamp below.
                operation="events.replay",
                entity_type="DomainEventDLQ",
                entity_id=snapshot_event_id,
                change_reason=(
                    f"events.dlq_replay event_type={snapshot_event_type} "
                    f"previous_retry_count={snapshot_retry_count}"
                ),
                details={
                    "operation_kind": "events.dlq_replay",
                    "event_type": snapshot_event_type,
                    "workspace_id": str(snapshot_workspace_id),
                    "entity_id": str(snapshot_entity_id),
                    "previous_retry_count": snapshot_retry_count,
                    "previous_error_message": snapshot_error_message,
                },
            )

            logger.info(
                "DlqService: replayed DLQ event_id=%s type=%s workspace=%s",
                snapshot_event_id,
                snapshot_event_type,
                snapshot_workspace_id,
            )

            # Return the snapshot for the caller (the actual DB row is
            # already deleted, so we cannot return the ORM instance
            # directly).
            return _frozen_snapshot(
                event_id=snapshot_event_id,
                event_type=snapshot_event_type,
                workspace_id=snapshot_workspace_id,
                entity_id=snapshot_entity_id,
                payload=snapshot_payload,
                error_message=snapshot_error_message,
                retry_count=snapshot_retry_count,
            )


# ---------------------------------------------------------------------------
# Internal helper: in-memory snapshot returned by replay_dlq_event
# ---------------------------------------------------------------------------


class _DlqSnapshot:
    """Read-only snapshot of a DLQ row that has just been replayed.

    Used as the return value of :meth:`DlqService.replay_dlq_event` so the
    caller (e.g. the MCP handler) can report original fields to the user
    after the underlying row has been deleted.
    """

    __slots__ = (
        "event_id",
        "event_type",
        "workspace_id",
        "entity_id",
        "payload",
        "error_message",
        "retry_count",
    )

    def __init__(
        self,
        *,
        event_id: UUID,
        event_type: str,
        workspace_id: UUID,
        entity_id: UUID,
        payload: dict,
        error_message: str,
        retry_count: int,
    ) -> None:
        self.event_id = event_id
        self.event_type = event_type
        self.workspace_id = workspace_id
        self.entity_id = entity_id
        self.payload = payload
        self.error_message = error_message
        self.retry_count = retry_count


def _frozen_snapshot(
    *,
    event_id: UUID,
    event_type: str,
    workspace_id: UUID,
    entity_id: UUID,
    payload: dict,
    error_message: str,
    retry_count: int,
) -> _DlqSnapshot:
    return _DlqSnapshot(
        event_id=event_id,
        event_type=event_type,
        workspace_id=workspace_id,
        entity_id=entity_id,
        payload=payload,
        error_message=error_message,
        retry_count=retry_count,
    )


__all__ = ["DEFAULT_LIMIT", "LIST_LIMIT_CAP", "DlqService", "_DlqSnapshot"]
