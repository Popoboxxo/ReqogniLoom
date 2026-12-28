"""Human dispositions, change-set adoption and the truncation waiver (S5.6).

Spec 2026-11-28 §4.2.4/§4.2.5/§4.5 and plan slice S5.6. Four governed writes on
a Change Request's structured analysis:

* :meth:`ChangeImpactDispositionService.set_finding_disposition` — the CCB
  decision for one finding; chains without their own override inherit it.
* :meth:`ChangeImpactDispositionService.set_chain_disposition` — an optional
  per-chain override (``None`` clears it back to "inherit").
* :meth:`ChangeImpactDispositionService.adopt_finding` — upsert the finding's
  artifact into the change set (``origin="analysis"``, ``change_action=
  "modify"``, before-state captured). Idempotent; contradicts a ``remove`` row
  with ``CONFLICT``; frozen from ``submitted`` on (``CHANGE_SET_FROZEN``).
* :meth:`ChangeImpactDispositionService.waive_truncated_impact` — the
  approver's own audited acknowledgement of a truncated analysis run.

**Human-only is an authentication statement, not a label (spec §4.5).** A
disposition may only come from an interactive human session: ``ctx.auth_method
== AuthMethod.BEARER_TOKEN`` **and** ``ctx.api_key_id is None``. A ``"user"``
API key / relay key is refused, so ``actor_type == "user"`` alone is never the
check. The truncation waiver additionally requires a second-factor session
(``"otp" in ctx.amr``). Because the MCP transport is API-key-only by
construction, these operations have **no MCP twin** (spec §4.6, AC-27); the MCP
surface stays read-only.

All writes are Layer 2 (ADR-01): REST only translates HTTP preconditions
(``If-Match`` → 412, body ``expected_version`` → 409) and owns no rule here.
"""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

from django.db import transaction
from django.db.models import F
from django.utils import timezone

from application.base import (
    ChangeImpactAdoptConflictError,
    NotFoundError,
    OptimisticLockError,
    PermissionDeniedError,
    ServiceBase,
    ValidationError,
)
from application.change_impact_summary import latest_completed_run
from application.change_request_service import ChangeRequestService
from application.models import (
    ChangeImpactChain,
    ChangeImpactFinding,
    ChangeRequest,
    ChangeRequestAffectedItem,
    DomainEventOutbox,
)

__all__ = [
    "ChangeImpactDispositionService",
    "DISPOSITION_VALUES",
    "NOTE_REQUIRED_DISPOSITIONS",
    "TRUNCATION_WAIVER_MAX_DAYS",
]

#: The complete disposition vocabulary (finding and chain share it, §4.2.4).
DISPOSITION_VALUES: frozenset[str] = frozenset(
    {"open", "accepted", "mitigated", "rejected", "waived"}
)

#: A decision that dismisses the finding needs a written reason (§4.2.4).
NOTE_REQUIRED_DISPOSITIONS: frozenset[str] = frozenset(
    {"mitigated", "waived", "rejected"}
)

#: ``expires_at`` ceiling of the truncation waiver (spec §4.5).
TRUNCATION_WAIVER_MAX_DAYS = 30


class ChangeImpactDispositionService(ServiceBase):
    """Approver dispositions, change-set adoption and the truncation waiver."""

    def __init__(self) -> None:
        self._change_requests = ChangeRequestService()

    # ------------------------------------------------------------------
    # Finding disposition (default for every chain)
    # ------------------------------------------------------------------

    @transaction.atomic
    def set_finding_disposition(
        self,
        cr_id: UUID,
        finding_id: UUID,
        *,
        disposition: str,
        note: str = "",
        ctx: Any,
        expected_version: int | None = None,
    ) -> ChangeImpactFinding:
        """Set the human disposition of one finding (spec §4.2.4).

        The finding disposition is the **default for every chain** without an
        own override; ``finding.gate_open`` is derived from it (plus the chain
        overrides), so this write is what opens/closes the gate for a blocking
        finding.

        Args:
            cr_id: UUID of the owning Change Request.
            finding_id: UUID of the ``ChangeImpactFinding`` row.
            disposition: One of :data:`DISPOSITION_VALUES`.
            note: Written justification; mandatory for ``mitigated``/``waived``
                /``rejected``.
            ctx: Resolved ``AuthContext``.
            expected_version: Last-seen finding ``version``; a stale value
                answers ``OptimisticLockError`` (409, or 412 on ``If-Match``).

        Returns:
            The persisted finding row.

        Raises:
            NotFoundError: Unknown CR, or a finding outside its runs.
            PermissionDeniedError: Not approver/admin, or not a human session.
            ValidationError: Unknown disposition or a missing mandatory note.
            OptimisticLockError: ``expected_version`` is stale.
        """
        self._set_tenant_context(ctx)
        cr = self._load_change_request(cr_id, ctx)
        roles = self._workspace_roles(cr, ctx)
        self._assert_approval(roles)
        self._assert_human_session(ctx, "A finding disposition")

        self._validate_disposition(disposition)
        cleaned_note = self._validate_note(disposition, note)

        finding = self._load_finding(cr, finding_id)
        self._assert_expected_version(finding, expected_version)

        old_disposition = finding.disposition
        updated = ChangeImpactFinding.objects.filter(
            id=finding.id, version=finding.version
        ).update(
            disposition=disposition,
            note=cleaned_note,
            decided_by_id=ctx.user_id,
            decided_at=timezone.now(),
            version=F("version") + 1,
        )
        if updated == 0:
            raise OptimisticLockError(
                "The finding changed since it was read; re-read it and retry."
            )
        finding.refresh_from_db()

        self._audit(
            ctx=ctx,
            operation="impact.disposition",
            entity_type="ChangeImpactFinding",
            entity_id=finding.id,
            change_reason=cleaned_note or None,
            details={
                "kind": "finding",
                "change_request_id": str(cr.id),
                "run_id": str(finding.run_id),
                "artifact_id": str(finding.artifact_id),
                "old_disposition": old_disposition,
                "new_disposition": disposition,
                "note": cleaned_note,
            },
        )
        return finding

    # ------------------------------------------------------------------
    # Chain disposition (optional override)
    # ------------------------------------------------------------------

    @transaction.atomic
    def set_chain_disposition(
        self,
        cr_id: UUID,
        chain_id: UUID,
        *,
        disposition: str | None,
        note: str = "",
        ctx: Any,
        expected_version: int | None = None,
    ) -> ChangeImpactChain:
        """Set (or clear) the disposition override of one effect chain.

        ``disposition=None`` clears the override, so the chain inherits the
        finding's disposition again — the documented D4 "both" model
        (spec §4.2.5: ``chain.effective = chain.disposition ?? finding.
        disposition``).

        Args:
            cr_id: UUID of the owning Change Request.
            chain_id: UUID of the ``ChangeImpactChain`` row.
            disposition: One of :data:`DISPOSITION_VALUES`, or ``None`` to
                inherit.
            note: Written justification; mandatory for ``mitigated``/``waived``
                /``rejected``.
            ctx: Resolved ``AuthContext``.
            expected_version: Last-seen chain ``version``.

        Returns:
            The persisted chain row.

        Raises:
            NotFoundError: Unknown CR, or a chain outside its findings.
            PermissionDeniedError: Not approver/admin, or not a human session.
            ValidationError: Unknown disposition or a missing mandatory note.
            OptimisticLockError: ``expected_version`` is stale.
        """
        self._set_tenant_context(ctx)
        cr = self._load_change_request(cr_id, ctx)
        roles = self._workspace_roles(cr, ctx)
        self._assert_approval(roles)
        self._assert_human_session(ctx, "A chain disposition")

        if disposition is not None:
            self._validate_disposition(disposition)
        cleaned_note = self._validate_note(disposition, note)

        chain = self._load_chain(cr, chain_id)
        self._assert_expected_version(chain, expected_version)

        old_disposition = chain.disposition
        chain.disposition = disposition
        chain.note = cleaned_note
        chain.decided_by_id = ctx.user_id
        chain.decided_at = timezone.now()
        chain.save(update_fields=["disposition", "note", "decided_by", "decided_at"])
        ChangeImpactChain.objects.filter(id=chain.id).update(version=F("version") + 1)
        chain.refresh_from_db(fields=["version"])

        self._audit(
            ctx=ctx,
            operation="impact.disposition",
            entity_type="ChangeImpactChain",
            entity_id=chain.id,
            change_reason=cleaned_note or None,
            details={
                "kind": "chain",
                "change_request_id": str(cr.id),
                "finding_id": str(chain.finding_id),
                "path_hash": chain.path_hash,
                "old_disposition": old_disposition,
                "new_disposition": disposition,
                "note": cleaned_note,
            },
        )
        return chain

    # ------------------------------------------------------------------
    # Adopt a finding into the change set
    # ------------------------------------------------------------------

    @transaction.atomic
    def adopt_finding(
        self,
        cr_id: UUID,
        finding_id: UUID,
        ctx: Any,
        *,
        expected_version: int | None = None,
    ) -> tuple[ChangeRequestAffectedItem, bool]:
        """Adopt a finding's artifact into the change set (AC-11).

        Idempotent upsert on the unique ``(change_request, item_id)`` row
        (spec §4.5, plan S5.6):

        * no row yet → create it with ``origin="analysis"``,
          ``change_action="modify"`` and a freshly captured before-state;
        * the row is already an adopted analysis item → return it unchanged
          (re-adopt is a no-op, a second click cannot duplicate it);
        * the row exists in a **conflicting** state (a ``remove`` decision) →
          ``ChangeImpactAdoptConflictError`` (409 ``CONFLICT``); overwriting it
          would silently destroy the recorded intent.

        The change set is frozen from ``submitted`` on, so adoption after that
        edge answers ``ChangeSetFrozenError`` (409, AC-26). The other rows of
        the change set are never touched (the diff-upsert path is reused).

        Args:
            cr_id: UUID of the Change Request.
            finding_id: UUID of the finding to adopt.
            ctx: Resolved ``AuthContext`` (Editor+).
            expected_version: Last-seen ``ChangeRequest.version``.

        Returns:
            ``(row, created)`` — ``created`` is ``False`` on an idempotent
            re-adopt (REST answers 200 then, 201 on creation).

        Raises:
            NotFoundError: Unknown CR, or a finding outside its runs.
            PermissionDeniedError: Caller lacks write authority.
            ChangeSetFrozenError: The change set is frozen.
            ChangeImpactAdoptConflictError: A contradicting row already exists.
            OptimisticLockError: ``expected_version`` is stale.
        """
        self._set_tenant_context(ctx)
        cr = self._load_change_request(cr_id, ctx, for_update=True)
        roles = self._workspace_roles(cr, ctx)
        self._assert_write(roles)
        self._assert_expected_version(cr, expected_version)

        ChangeRequestService.assert_change_set_mutable(cr)

        finding = self._load_finding(cr, finding_id)
        artifact_id = str(finding.artifact_id)

        existing = ChangeRequestAffectedItem.objects.filter(
            change_request_id=cr.id, item_id=artifact_id
        ).first()
        if existing is not None:
            if existing.change_action == "remove" or existing.origin != "analysis":
                raise ChangeImpactAdoptConflictError(
                    "The artifact of this finding already has an affected item "
                    "that conflicts with the adoption "
                    f"(change_action={existing.change_action!r}, "
                    f"origin={existing.origin!r}). Resolve or remove that row "
                    "first.",
                    details={
                        "change_request_id": str(cr.id),
                        "artifact_id": artifact_id,
                        "affected_item_id": str(existing.id),
                        "change_action": existing.change_action,
                        "origin": existing.origin,
                    },
                )
            return existing, False

        states = ChangeRequestService._capture_states([artifact_id], ctx.tenant_id)
        state_before = states.get(artifact_id)
        row = ChangeRequestAffectedItem.objects.create(
            tenant_id=ctx.tenant_id,
            change_request_id=cr.id,
            item_id=artifact_id,
            entity_type="item",
            version_before=(state_before or {}).get("version"),
            state_before=state_before,
            origin="analysis",
            change_action="modify",
        )

        ChangeRequest.objects.filter(id=cr.id).update(version=F("version") + 1)
        cr.refresh_from_db(fields=["version"])

        self._audit(
            ctx=ctx,
            operation="update",
            entity_type="ChangeRequest",
            entity_id=cr.id,
            details={
                "adopted_finding_id": str(finding.id),
                "affected_item_id": str(row.id),
                "artifact_id": artifact_id,
                "origin": "analysis",
                "change_action": "modify",
            },
        )
        self._emit_event(
            self._make_event(
                event_type=DomainEventOutbox.EventType.CHANGE_REQUEST_UPDATED,
                entity_id=cr.id,
                workspace_id=cr.workspace_id,
                payload={
                    "affected_item_count": ChangeRequestAffectedItem.objects.filter(
                        change_request_id=cr.id
                    ).count()
                },
            )
        )
        return row, True

    # ------------------------------------------------------------------
    # Truncation waiver
    # ------------------------------------------------------------------

    @transaction.atomic
    def waive_truncated_impact(
        self,
        cr_id: UUID,
        *,
        run_id: UUID | str,
        reason: str,
        expires_at: datetime,
        ctx: Any,
        expected_version: int | None = None,
    ) -> ChangeRequest:
        """Acknowledge a truncated analysis run (spec §4.5, AC-20/AC-27).

        A ``truncated=true`` run blocks the ``extended`` gate. This records the
        approver's **own, audited** receipt — deliberately separate from
        ``impact_override_reason`` (which is an editor-writable free-text
        addendum and must not be usable as a waiver).

        Requirements, all enforced here:

        * approver/admin role **and** an interactive human session, additionally
          with a second factor (``"otp" in ctx.amr``);
        * a non-empty reason;
        * ``expires_at`` in the future and at most
          :data:`TRUNCATION_WAIVER_MAX_DAYS` days out;
        * ``run_id`` names the CR's **latest completed** run, and that run must
          actually be ``truncated``.

        ``truncation_waiver_by`` is always the caller, so the gate's
        "``by IS NULL`` means not acknowledged" rule can never be produced from
        a successful call.

        Args:
            cr_id: UUID of the Change Request.
            run_id: The truncated run being acknowledged.
            reason: Mandatory written justification.
            expires_at: Timezone-aware expiry (max 30 days out).
            ctx: Resolved ``AuthContext``.
            expected_version: Last-seen ``ChangeRequest.version``.

        Returns:
            The updated Change Request.

        Raises:
            NotFoundError: Unknown CR, or a run outside it.
            PermissionDeniedError: Role, human-session or OTP requirement
                unmet.
            ValidationError: Blank reason, bad expiry, unknown run or a run
                that is not the latest completed/truncated one.
            OptimisticLockError: ``expected_version`` is stale.
        """
        self._set_tenant_context(ctx)
        cr = self._load_change_request(cr_id, ctx, for_update=True)
        roles = self._workspace_roles(cr, ctx)
        self._assert_approval(roles)
        self._assert_human_session(ctx, "A truncation waiver", require_otp=True)
        self._assert_expected_version(cr, expected_version)

        cleaned_reason = (reason or "").strip()
        if not cleaned_reason:
            raise ValidationError(
                "A truncation waiver requires a non-empty reason."
            )

        expires = self._validate_waiver_expiry(expires_at)

        try:
            waiver_run_id = UUID(str(run_id))
        except (TypeError, ValueError) as exc:
            raise ValidationError("run_id must be a UUID") from exc

        completed = latest_completed_run(cr.id)
        if completed is None or completed.id != waiver_run_id:
            raise ValidationError(
                "The truncation waiver must name the latest completed "
                "change-impact run of this change request."
            )
        if not completed.truncated:
            raise ValidationError(
                "The named change-impact run is not truncated; no truncation "
                "waiver is needed."
            )

        previous = {
            "run_id": (
                str(cr.truncation_waiver_run_id)
                if cr.truncation_waiver_run_id
                else None
            ),
            "reason": cr.impact_truncation_waiver_reason or "",
            "by": (
                str(cr.truncation_waiver_by_id)
                if cr.truncation_waiver_by_id
                else None
            ),
            "expires_at": (
                cr.truncation_waiver_expires_at.isoformat()
                if cr.truncation_waiver_expires_at
                else None
            ),
        }

        ChangeRequest.objects.filter(id=cr.id).update(
            truncation_waiver_run_id=completed.id,
            impact_truncation_waiver_reason=cleaned_reason,
            truncation_waiver_by_id=ctx.user_id,
            truncation_waiver_expires_at=expires,
            version=F("version") + 1,
        )
        cr.refresh_from_db(
            fields=[
                "version",
                "truncation_waiver_run_id",
                "impact_truncation_waiver_reason",
                "truncation_waiver_by_id",
                "truncation_waiver_expires_at",
            ]
        )

        self._audit(
            ctx=ctx,
            operation="impact.disposition",
            entity_type="ChangeRequest",
            entity_id=cr.id,
            change_reason=cleaned_reason,
            details={
                "kind": "truncation_waiver",
                "run_id": str(completed.id),
                "reason": cleaned_reason,
                "expires_at": expires.isoformat(),
                "previous": previous,
            },
        )
        return cr

    # ------------------------------------------------------------------
    # Validation / fences
    # ------------------------------------------------------------------

    @staticmethod
    def _validate_disposition(disposition: str) -> None:
        if disposition not in DISPOSITION_VALUES:
            raise ValidationError(
                "disposition must be one of: "
                + ", ".join(sorted(DISPOSITION_VALUES))
            )

    @staticmethod
    def _validate_note(disposition: str | None, note: str) -> str:
        """Return the trimmed note; require it for the dismissing decisions."""
        cleaned = (note or "").strip()
        if disposition in NOTE_REQUIRED_DISPOSITIONS and not cleaned:
            raise ValidationError(
                f"A note is required for disposition '{disposition}'."
            )
        return cleaned

    @staticmethod
    def _validate_waiver_expiry(expires_at: datetime) -> datetime:
        """Return *expires_at* when it is future-dated and within 30 days."""
        if not isinstance(expires_at, datetime):
            raise ValidationError("expires_at must be an ISO-8601 datetime")
        if timezone.is_naive(expires_at):
            raise ValidationError("expires_at must be timezone-aware")
        now = timezone.now()
        if expires_at <= now:
            raise ValidationError("expires_at must be in the future")
        if expires_at > now + timedelta(days=TRUNCATION_WAIVER_MAX_DAYS):
            raise ValidationError(
                "expires_at must be at most "
                f"{TRUNCATION_WAIVER_MAX_DAYS} days in the future"
            )
        return expires_at

    @staticmethod
    def _assert_human_session(ctx: Any, action: str, *, require_otp: bool = False) -> None:
        """Require an interactive human bearer session (spec §4.5).

        ``actor_type == "user"`` alone is **not** the check: a user/relay API
        key also reports that actor type. Human-only means the credential is an
        interactive bearer session (``api_key_id is None``); the truncation
        waiver additionally requires the second factor (``"otp" in ctx.amr``).
        """
        from auth_tenancy.context import AuthMethod

        if (
            getattr(ctx, "auth_method", None) != AuthMethod.BEARER_TOKEN
            or getattr(ctx, "api_key_id", None) is not None
        ):
            raise PermissionDeniedError(
                f"{action} is a human-only operation: it requires an "
                "interactive login session, not an API key (including a "
                "'user' or relay key)."
            )
        if require_otp and "otp" not in tuple(getattr(ctx, "amr", ()) or ()):
            raise PermissionDeniedError(
                f"{action} requires a second-factor session: the credential's "
                "amr must contain 'otp'."
            )

    @staticmethod
    def _assert_approval(roles: tuple[str, ...]) -> None:
        """Require approval authority (admin or approver) in the workspace."""
        from auth_tenancy.services.authorization import (
            AuthorizationService,
            Operation,
        )

        decision = AuthorizationService().decide_access(
            roles, Operation.WORKFLOW_APPROVAL
        )
        if not decision.allow:
            raise PermissionDeniedError(
                "Permission denied: a change-impact disposition requires the "
                f"'approver' or 'admin' role, user has {list(roles)}."
            )

    @staticmethod
    def _assert_write(roles: tuple[str, ...]) -> None:
        """Require WRITE authority (Editor+) in the workspace."""
        from auth_tenancy.services.authorization import (
            AuthorizationService,
            Operation,
        )

        decision = AuthorizationService().decide_access(roles, Operation.WRITE)
        if not decision.allow:
            raise PermissionDeniedError(
                "Permission denied: adopting a finding requires at least the "
                f"'editor' role, user has {list(roles)}."
            )

    @staticmethod
    def _assert_expected_version(row: Any, expected: int | None) -> None:
        """Refuse a stale ``expected_version`` (409, or 412 on ``If-Match``)."""
        if expected is None:
            return
        if isinstance(expected, bool) or not isinstance(expected, int):
            raise ValidationError("expected_version must be an integer")
        current = getattr(row, "version", None)
        if expected != current:
            raise OptimisticLockError(
                "The row changed since it was read: "
                f"expected version {expected}, current version {current}. "
                "Re-read it and retry."
            )

    def _load_change_request(
        self, cr_id: UUID, ctx: Any, *, for_update: bool = False
    ) -> ChangeRequest:
        """Load the CR tenant-scoped and workspace-fenced, else 404."""
        try:
            cr = self._change_requests.get_change_request(cr_id, ctx)
        except (NotFoundError, ValueError) as exc:
            raise NotFoundError(f"ChangeRequest {cr_id} not found") from exc

        from auth_tenancy.resource_scope import workspace_fence_denial

        if (
            workspace_fence_denial(
                getattr(ctx, "api_key_workspace_ids", ()), cr.workspace_id
            )
            is not None
        ):
            raise NotFoundError(f"ChangeRequest {cr_id} not found")

        if for_update:
            locked = (
                ChangeRequest.objects.select_for_update()
                .filter(id=cr.id, tenant_id=ctx.tenant_id)
                .first()
            )
            if locked is None:
                raise NotFoundError(f"ChangeRequest {cr_id} not found")
            return locked
        return cr

    @staticmethod
    def _workspace_roles(cr: ChangeRequest, ctx: Any) -> tuple[str, ...]:
        """Return the caller's roles in the CR's workspace, else 404.

        Tenant scoping alone would let a member of workspace A write into a CR
        of workspace B inside the same tenant (spec §4.5 workspace fence).
        """
        from auth_tenancy.services.authorization import AuthorizationService

        roles = AuthorizationService().active_roles_for(
            user_id=ctx.user_id, workspace_id=cr.workspace_id
        )
        if not roles:
            raise NotFoundError(f"ChangeRequest {cr.id} not found")
        return tuple(roles)

    @staticmethod
    def _run_scope_filter(cr: ChangeRequest) -> dict[str, Any]:
        return {
            "run__change_request_id": cr.id,
            "run__workspace_id": cr.workspace_id,
        }

    def _load_finding(self, cr: ChangeRequest, finding_id: UUID) -> ChangeImpactFinding:
        """Load a finding of this CR (workspace-fenced, row-locked), else 404.

        ``select_for_update`` is safe here: every caller runs inside the
        service's ``@transaction.atomic``. It serialises two concurrent
        dispositions so an ``expected_version`` compare cannot be lost.
        """
        finding = (
            ChangeImpactFinding.objects.select_for_update()
            .filter(id=finding_id, **self._run_scope_filter(cr))
            .first()
        )
        if finding is None:
            raise NotFoundError(
                f"ChangeImpactFinding {finding_id} not found for "
                f"ChangeRequest {cr.id}"
            )
        return finding

    def _load_chain(self, cr: ChangeRequest, chain_id: UUID) -> ChangeImpactChain:
        """Load a chain of this CR (workspace-fenced, row-locked), else 404."""
        chain = (
            ChangeImpactChain.objects.select_for_update()
            .filter(
                id=chain_id,
                finding__run__change_request_id=cr.id,
                finding__run__workspace_id=cr.workspace_id,
            )
            .first()
        )
        if chain is None:
            raise NotFoundError(
                f"ChangeImpactChain {chain_id} not found for "
                f"ChangeRequest {cr.id}"
            )
        return chain
