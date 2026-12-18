"""Asynchronous execution and watchdog of change-impact runs (plan S4.8).

The synchronous engine walk (``ChangeImpactEngine.analyze``) runs on the
request thread and is bounded by ``change_impact.max_nodes``. Above that bound —
or when the caller explicitly asked for ``async=true`` — the run is dispatched to
a Celery worker instead (see :mod:`application.change_impact_dispatch`); the
transport answers a ``pending`` run and reads the outcome through the same
``impact_run`` / ``impact_context`` read.

This module owns the worker side, in Layer 2 (ADR-01) so the Celery task body
stays a thin transport:

* :meth:`ChangeImpactRunWorker.execute` — claims the placeholder row
  (``pending -> running``, ``started_at``/``heartbeat_at``), runs the **same**
  engine with ``resume_run_id`` (no second traversal implementation), generates
  the gate summary for a completed run and marks a failure ``failed`` with the
  error text. At-least-once delivery (``task_acks_late``) makes a replayed
  message a no-op for an already completed/failed run.
* :func:`sweep_stale_runs` — the watchdog. Any run still ``pending``/``running``
  after :data:`WATCHDOG_TIMEOUT_MINUTES` without a sign of life is marked
  ``failed`` with ``error="timeout"`` (spec §4.2.3). Liveness is the most
  recent of ``heartbeat_at`` / ``started_at`` / ``created_at``: a queued run
  that only started late, or a healthy long run that keeps heartbeating, is
  not killed just because its row is old. Without the sweep an orphaned
  ``pending`` row would block both the gate and the idempotency unique forever.

Watchdog scope
--------------
``pinned``/``forced`` is **not** a watchdog exemption: pinning protects a run
from *retention* (deletion), not from a timeout. A pinned run that never
finished has no verdict to protect, and leaving it ``running`` would keep the
gate in ``CHANGE_IMPACT_INCOMPLETE`` for good. Retention/GC is a separate slice
and is deliberately not implemented here.

leaf_id : COMP-AS-021
req_id  : REQ-216
"""
from __future__ import annotations

import logging
from contextlib import contextmanager
from datetime import datetime, timedelta
from typing import Any, Iterator
from uuid import UUID

from django.conf import settings
from django.utils import timezone

from application.base import NotFoundError, ServiceBase
from application.change_impact_engine import ChangeImpactEngine
from application.models import ChangeImpactRun

logger = logging.getLogger(__name__)

#: A run that has not reached a terminal status within this many minutes is
#: considered hung. The graph walk itself is bounded by the node cap, so this is
#: a wide safety margin, not a performance budget.
WATCHDOG_TIMEOUT_MINUTES = 15

#: ``error`` text the watchdog writes (spec §4.2.3).
WATCHDOG_TIMEOUT_ERROR = "timeout"


def watchdog_timeout_minutes() -> int:
    """Return the configured watchdog timeout in minutes (``>0``)."""
    raw = getattr(
        settings, "CHANGE_IMPACT_WATCHDOG_TIMEOUT_MINUTES", WATCHDOG_TIMEOUT_MINUTES
    )
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return WATCHDOG_TIMEOUT_MINUTES
    return value if value > 0 else WATCHDOG_TIMEOUT_MINUTES


@contextmanager
def armed_tenant(tenant_id: Any) -> Iterator[None]:
    """Arm the tenant on both isolation layers for the duration of the block.

    A Celery worker runs outside any request thread, so the ORM thread-local
    *and* the Postgres RLS session variable have to be set before the first
    query (ADR-03). The previous tenant is restored on exit, so a sweep loop
    cannot leak its last tenant into the next iteration or into the caller.
    """
    from persistence.middleware import clear_request_tenant, set_request_tenant
    from persistence.tenancy import TenantContext

    tenant_was_set = TenantContext.is_set()
    previous = TenantContext.get_tenant() if tenant_was_set else None
    try:
        set_request_tenant(tenant_id)
        yield
    finally:
        if tenant_was_set and previous is not None:
            try:
                set_request_tenant(previous)
            except Exception:  # noqa: BLE001 — teardown must not mask the cause
                logger.exception("could not restore the previous tenant context")
        elif TenantContext.is_set():
            try:
                clear_request_tenant()
            except Exception:  # noqa: BLE001 — teardown must not mask the cause
                logger.exception("could not reset the tenant context")


class ChangeImpactRunWorker(ServiceBase):
    """Execute one already-persisted ``pending`` run inside a worker."""

    def __init__(self, *, engine: Any | None = None) -> None:
        self._engine = engine

    def execute(
        self,
        run_id: UUID,
        ctx: Any,
        *,
        trigger: str | None = None,
        max_depth: int | None = None,
        max_nodes: int | None = None,
        include_semantic: bool | None = None,
        include_llm: bool | None = None,
        root_item_ids: list[Any] | None = None,
        force: bool = False,
    ) -> ChangeImpactRun:
        """Run the analysis into *run_id* and return the final run row.

        Args:
            run_id: The placeholder run the transport returned (``pending``).
            ctx: Rebuilt caller context (tenant armed by the task).
            trigger: Trigger to persist; defaults to the row's own value.
            max_depth/max_nodes/include_semantic/include_llm: The clamped call
                parameters; ``None`` lets the engine resolve the policy.
            root_item_ids: Explicit roots, or ``None`` for the change set.
            force: Whether the trigger asked for a deliberately forced run.

        Returns:
            The run after the attempt — ``completed``, ``failed``, or the
            untouched row when it was already terminal / claimed elsewhere (a
            replayed Celery message).

        Raises:
            NotFoundError: The run does not exist in the caller's tenant.
        """
        self._set_tenant_context(ctx)
        run = ChangeImpactRun.objects.filter(
            id=run_id, tenant_id=ctx.tenant_id
        ).first()
        if run is None:
            raise NotFoundError(f"ChangeImpactRun {run_id} not found")

        if not self._claim(run):
            # completed/failed already, or another worker claimed it: a
            # replayed message must never run the graph walk twice.
            run.refresh_from_db()
            return run

        try:
            finished = self._get_engine().analyze(
                run.change_request_id,
                ctx,
                root_item_ids=root_item_ids,
                max_depth=max_depth,
                max_nodes=max_nodes,
                include_semantic=include_semantic,
                include_llm=include_llm,
                force=force,
                trigger=trigger or run.trigger,
                resume_run_id=run.id,
            )
        except Exception as exc:  # noqa: BLE001 — the run must end terminal
            logger.exception(
                "change-impact async run %s failed for CR %s",
                run.id,
                run.change_request_id,
            )
            return self._mark_failed(run.id, f"{type(exc).__name__}: {exc}")

        if finished.status == ChangeImpactRun.Status.COMPLETED:
            from application.change_impact_summary import generate_summary

            try:
                generate_summary(
                    finished.change_request_id, ctx=ctx, run_id=finished.id
                )
            except Exception:  # noqa: BLE001 — summary is gate glue, not verdict
                logger.exception(
                    "change-impact async run %s completed but its summary "
                    "could not be generated",
                    finished.id,
                )
        self._touch_heartbeat(finished.id)
        return finished

    # ------------------------------------------------------------------
    # Status helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _claim(run: ChangeImpactRun) -> bool:
        """Move ``pending -> running`` atomically; ``False`` if not ownable."""
        now = timezone.now()
        updated = ChangeImpactRun.objects.filter(
            id=run.id, status=ChangeImpactRun.Status.PENDING
        ).update(
            status=ChangeImpactRun.Status.RUNNING,
            started_at=now,
            heartbeat_at=now,
            error="",
            modified_at=now,
        )
        return bool(updated)

    @staticmethod
    def _touch_heartbeat(run_id: UUID) -> None:
        ChangeImpactRun.objects.filter(id=run_id).update(
            heartbeat_at=timezone.now(), modified_at=timezone.now()
        )

    @staticmethod
    def _mark_failed(run_id: UUID, error: str) -> ChangeImpactRun:
        """Finish a run as ``failed`` with a stable, non-leaking error."""
        # BE-15: `error` is part of the run DTO. Persisting f"{type}: {exc}"
        # could expose SQL fragments / provider details to clients (CWE-209).
        # Keep the class name, log the full text.
        logger.error("change_impact run %s failed: %s", run_id, error)
        safe = (str(error).split(":", 1)[0] or "analysis_failed")[:120]
        now = timezone.now()
        ChangeImpactRun.objects.filter(id=run_id).update(
            status=ChangeImpactRun.Status.FAILED,
            error=safe,
            heartbeat_at=now,
            finished_at=now,
            modified_at=now,
        )
        return ChangeImpactRun.objects.get(id=run_id)

    def _get_engine(self) -> Any:
        if self._engine is None:
            self._engine = ChangeImpactEngine()
        return self._engine


def stale_run_condition(cutoff: datetime) -> Any:
    """Return the ORM condition matching a run with no sign of life since *cutoff*.

    The watchdog must not kill a healthy run merely because its row is old: a
    run that sat in the queue before a worker picked it up has a fresh
    ``started_at``, and a long-but-healthy run keeps ``heartbeat_at`` current.
    Liveness is therefore the most recent of ``heartbeat_at``, ``started_at``
    and ``created_at`` (the last one only matters for a placeholder that never
    started, which is exactly the orphan the sweep exists for).
    """
    from django.db.models import Q

    return (
        Q(heartbeat_at__lt=cutoff)
        | Q(heartbeat_at__isnull=True, started_at__lt=cutoff)
        | Q(
            heartbeat_at__isnull=True,
            started_at__isnull=True,
            created_at__lt=cutoff,
        )
    )


def sweep_stale_runs(
    *, now: datetime | None = None, timeout_minutes: int | None = None
) -> dict[str, int]:
    """Mark hung ``pending``/``running`` runs ``failed`` with ``timeout``.

    Iterates every tenant (a beat task has no tenant of its own). A run is
    stale only when its most recent liveness stamp (``heartbeat_at``,
    ``started_at``, else ``created_at``) is older than the timeout, so a run
    that waited in the queue or is still heartbeating survives. Returns
    ``{"swept": <rows>, "tenants": <tenants scanned>}``.
    """
    from persistence.models import Tenant

    moment = now or timezone.now()
    timeout = timeout_minutes or watchdog_timeout_minutes()
    cutoff = moment - timedelta(minutes=timeout)

    swept = 0
    tenants = 0
    for tenant_id in Tenant.objects.values_list("id", flat=True).iterator():
        tenants += 1
        with armed_tenant(tenant_id):
            updated = ChangeImpactRun.objects.filter(
                stale_run_condition(cutoff),
                status__in=[
                    ChangeImpactRun.Status.PENDING,
                    ChangeImpactRun.Status.RUNNING,
                ],
            ).update(
                status=ChangeImpactRun.Status.FAILED,
                error=WATCHDOG_TIMEOUT_ERROR,
                finished_at=moment,
                heartbeat_at=moment,
                modified_at=moment,
            )
        if updated:
            logger.warning(
                "change-impact watchdog: %d stale run(s) failed (tenant=%s, "
                "older than %s min)",
                updated,
                tenant_id,
                timeout,
            )
            swept += updated
    return {"swept": swept, "tenants": tenants}


__all__ = [
    "ChangeImpactRunWorker",
    "WATCHDOG_TIMEOUT_ERROR",
    "WATCHDOG_TIMEOUT_MINUTES",
    "armed_tenant",
    "stale_run_condition",
    "sweep_stale_runs",
    "watchdog_timeout_minutes",
]
