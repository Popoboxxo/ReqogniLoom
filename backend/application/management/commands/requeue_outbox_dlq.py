"""Issue #2588 — idempotently requeue dead-lettered outbox events.

Operator path for a DLQ backlog. The rows this exists for are the 272 events
the pre-#2588 reclaim budget produced: every one of them was a *deliverable*
event whose worker had died ``MAX_RETRIES`` times, so the fix in
``application.event_bus`` stops new ones from accumulating but cannot un-bury
the existing ones. This command re-inserts each DLQ row into the outbox with
both budgets reset (``retry_count`` and ``reclaim_count``) and deletes the DLQ
row, one transaction per event. Nothing is deleted without a replacement row, so
it is a *requeue*, never a purge.

Why a command and not the existing per-event tool: ``events.dlq_replay`` (MCP)
does exactly this for a single event and stays the right tool for one row; 272
rows are not practically requeueable one tool call at a time. Both paths reset
the budget for the same reason — a replayed event that kept its exhausted
counter would be dead-lettered again by the very next poll cycle without a
single new attempt.

Idempotent: a second run finds no DLQ row for the event (it was deleted) and
reports nothing to do. The outbox insert is a plain ``create`` on purpose — no
read of ``as_domain_event_outbox`` happens here, so this module stays a pure
writer of that table (see ``persistence/tests/test_rls_plain_child_models.py``,
which fails an undeclared *reader*). If the event is already back in the outbox
(a concurrent replay raced this run), the unique ``event_id`` makes the insert
fail loudly and the row is reported and **left in the DLQ** — never silently
dropped, because that DLQ row may be the only remaining copy.

Safety:

* dry-run by default — ``--apply`` is required to write anything;
* ``--workspace``, ``--event-type`` and ``--limit`` narrow the selection;
* ``--tenant`` is mandatory and is armed for the whole run: ``as_domain_event_dlq``
  is RLS-scoped, so with ``RLS_AS_ENFORCED=on`` an un-armed read would see no
  rows at all (the same chicken-and-egg the poller solves per row);
* a row whose workspace has been deleted cannot be requeued (the outbox row has
  a real FK, #1403) — it is reported and left in the DLQ for an operator, not
  silently dropped;
* a DLQ row with a NULL ``tenant_id`` is not selected at all: those are
  pre-#1183 orphans that the ``application/0031`` backfill could not resolve to
  a workspace (and under ``RLS_AS_ENFORCED`` they are unreadable without one).
  They need manual inspection instead of a bulk requeue.

Replaying is safe for the subscribers this backlog concerns: the artifact-index
projector re-reads the artifact from its current row state, so a stale
``*Updated`` event cannot resurrect old content, and an event whose artifact no
longer exists is skipped with a WARNING by ``_skip_unreadable_row``.
"""
from __future__ import annotations

from uuid import UUID

from django.core.management.base import BaseCommand
from django.db import transaction

from application.models import DomainEventDLQ, DomainEventOutbox
from persistence.middleware import clear_request_tenant, set_request_tenant
from persistence.tenancy import TenantContext


class Command(BaseCommand):
    help = (
        "Requeue dead-lettered outbox events with a fresh retry/reclaim budget. "
        "Dry-run by default; pass --apply to write. Requires --tenant."
    )

    def add_arguments(self, parser) -> None:
        parser.add_argument(
            "--tenant",
            type=UUID,
            required=True,
            help="Tenant UUID the DLQ rows belong to (required: the DLQ table "
            "is RLS-scoped, so the tenant has to be armed before reading).",
        )
        parser.add_argument(
            "--workspace",
            type=UUID,
            default=None,
            help="Restrict the requeue to one workspace UUID.",
        )
        parser.add_argument(
            "--event-type",
            default=None,
            help="Restrict the requeue to one event type, e.g. RequirementUpdated.",
        )
        parser.add_argument(
            "--limit",
            type=int,
            default=0,
            help="Requeue at most N events, oldest first (0 = all matching).",
        )
        parser.add_argument(
            "--apply",
            action="store_true",
            help="Actually requeue. Without this flag the command only reports.",
        )

    def handle(self, *args, **options) -> None:
        tenant_id: UUID = options["tenant"]
        workspace_id: UUID | None = options["workspace"]
        event_type: str | None = options["event_type"]
        limit: int = max(0, int(options["limit"] or 0))
        apply_changes: bool = bool(options["apply"])

        was_armed = TenantContext.is_set()
        previous_tenant = TenantContext.get_tenant() if was_armed else None
        set_request_tenant(tenant_id)
        try:
            queryset = DomainEventDLQ.objects.filter(tenant_id=tenant_id)
            if workspace_id is not None:
                queryset = queryset.filter(workspace_id=workspace_id)
            if event_type:
                queryset = queryset.filter(event_type=event_type)
            queryset = queryset.order_by("moved_at")
            if limit:
                queryset = queryset[:limit]

            rows = list(queryset)
            if not rows:
                self.stdout.write(self.style.SUCCESS("No DLQ events matched."))
                return

            if not apply_changes:
                self._report_selection(rows, apply_changes=False)
                self.stdout.write(
                    self.style.WARNING(
                        "Dry run — nothing was changed. Re-run with --apply to "
                        "requeue."
                    )
                )
                return

            requeued = 0
            failed = 0
            for row in rows:
                try:
                    self._requeue_one(row)
                except Exception as exc:  # noqa: BLE001 - one row must not abort the run
                    failed += 1
                    self.stderr.write(
                        self.style.ERROR(
                            f"event_id={row.event_id} ({row.event_type}): "
                            f"requeue failed — {exc}"
                        )
                    )
                else:
                    requeued += 1

            self._report_selection(
                rows, apply_changes=True, requeued=requeued, failed=failed
            )
            if failed:
                self.stdout.write(
                    self.style.WARNING(
                        f"{failed} event(s) stayed in the DLQ. They need "
                        "operator attention (see the errors above), not a "
                        "second automated attempt."
                    )
                )
            self.stdout.write(
                "Verify with /health/ready: outbox_pending should rise, "
                "outbox_dlq should fall, and outbox_reclaims shows any further "
                "lost workers."
            )
        finally:
            if was_armed and previous_tenant is not None:
                # Leave a caller-armed context alone; only clean up our own.
                set_request_tenant(previous_tenant)
            else:
                clear_request_tenant()

    @staticmethod
    def _requeue_one(row: DomainEventDLQ) -> None:
        """Re-insert one DLQ row into the outbox and delete it, atomically."""
        with transaction.atomic():
            DomainEventOutbox.objects.create(
                event_id=row.event_id,
                event_type=row.event_type,
                workspace_id=row.workspace_id,
                entity_id=row.entity_id,
                payload=dict(row.payload or {}),
                published=False,
                # Issue #2588: a fresh run of both budgets, otherwise the next
                # poll cycle dead-letters the row again untouched.
                retry_count=0,
                reclaim_count=0,
                tenant_id=row.tenant_id,
            )
            row.delete()

    def _report_selection(
        self,
        rows: list[DomainEventDLQ],
        *,
        apply_changes: bool,
        requeued: int = 0,
        failed: int = 0,
    ) -> None:
        by_type: dict[str, int] = {}
        for row in rows:
            by_type[row.event_type] = by_type.get(row.event_type, 0) + 1

        verb = "Requeued" if apply_changes else "Matched"
        self.stdout.write(
            f"{verb} {len(rows)} DLQ event(s)"
            + (
                f" ({requeued} requeued, {failed} failed)"
                if apply_changes
                else ""
            )
            + ":"
        )
        for event_type, count in sorted(by_type.items()):
            self.stdout.write(f"  {event_type}: {count}")
