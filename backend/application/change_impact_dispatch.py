"""Trigger dispatch for change-impact runs (plan S4.8 / S4.12).

The manual transport trigger (:class:`~application.change_impact_analyze_service.
ChangeImpactAnalyzeService`) and the two automatic triggers (``on_write`` and
``scheduled``) all end in the same two steps: *create the ``pending`` placeholder
run the caller polls* and *enqueue the Celery worker that fills it*. Those two
steps live here exactly once — a second copy in the transport would be a second
idempotency contract (AC-13).

Design notes
------------
* **One run, also for the async path.** The placeholder row is a real
  :class:`~persistence.models.ChangeImpactRun` in ``pending`` with a provisional
  ``graph_fingerprint`` (no caller can poll a run that does not exist yet). The
  worker writes the computed verdict *into that row*
  (``ChangeImpactEngine.analyze(..., resume_run_id=...)``), so a caller that
  reads ``impact_context`` after the trigger sees the same run id before and
  after completion. The provisional fingerprint can never collide with a real
  one (``pending:<uuid4>`` vs. a SHA-256 hex digest), so it cannot hijack the
  ``(change_request, graph_fingerprint)`` unique anchor.
* **Dispatch strictly after commit.** ``transaction.on_commit`` is not an
  optimisation here: a worker that started before the placeholder row committed
  would find no run and fail. Under ``CELERY_TASK_ALWAYS_EAGER`` (the test
  settings) the callback still runs inline, at commit time.
* **``on_write`` is debounced per change request, not per field save** (spec
  §4.2.6). The cache key :data:`ON_WRITE_DEBOUNCE_KEY_TEMPLATE` is set with
  ``cache.add`` — an add-if-absent is atomic on every backend the project uses,
  so two concurrent saves cannot both win. The TTL is
  :data:`ON_WRITE_DEBOUNCE_SECONDS`; a save inside the window is intentionally
  dropped (the run that was already queued analyses the current graph state,
  because the graph is read at execute time, not at enqueue time).
* **Only the configured trigger fires.** ``manual``/``on_submit``/``scheduled``
  never enqueue anything through this module; ``on_submit`` stays the
  synchronous pre-transition path in :mod:`workflow.change_impact_on_submit`.

leaf_id : COMP-AS-021
req_id  : REQ-216
"""
from __future__ import annotations

import logging
from typing import Any
from uuid import UUID, uuid4

from django.core.cache import cache
from django.db import transaction
from django.utils import timezone

from application.change_impact_policy import (
    LLM_ANNOTATION_KEY,
    MAX_DEPTH_KEY,
    MAX_NODES_KEY,
    SCHEDULE_INTERVAL_KEY,
    SEMANTIC_EDGES_KEY,
    TRIGGER_KEY,
    resolved_policy,
)

logger = logging.getLogger(__name__)

#: Placeholder prefix for the pre-computation graph fingerprint. Never a real
#: digest, so the partial UNIQUE ``(change_request, graph_fingerprint)`` cannot
#: treat two placeholders as the same run.
PENDING_GRAPH_FINGERPRINT_PREFIX = "pending:"

#: Debounce window of the ``on_write`` trigger (spec §4.2.6: "ein Lauf pro CR
#: und Zeitfenster, z. B. 60 s").
ON_WRITE_DEBOUNCE_SECONDS = 60

#: Cache key of the ``on_write`` debounce. Tenant **and** change request are in
#: the key: a CR id is globally unique, but the tenant keeps two tenants' caches
#: from sharing a counter after a restore that replayed a CR.
ON_WRITE_DEBOUNCE_KEY_TEMPLATE = "change_impact:on_write:{tenant_id}:{cr_id}"


# ---------------------------------------------------------------------------
# Policy helpers
# ---------------------------------------------------------------------------


def effective_policy(tenant_id: UUID, workspace_id: UUID) -> dict[str, Any]:
    """Return the resolved ``{"effective", "source"}`` policy for a workspace."""
    return resolved_policy(tenant_id=tenant_id, workspace_id=workspace_id)


def effective_trigger(tenant_id: UUID, workspace_id: UUID) -> str:
    """Return the workspace's effective ``change_impact.trigger`` value."""
    return str(
        effective_policy(tenant_id, workspace_id)["effective"][TRIGGER_KEY]
    )


def schedule_interval_hours(tenant_id: UUID, workspace_id: UUID) -> int:
    """Return the effective ``change_impact.schedule_interval_hours`` value."""
    raw = effective_policy(tenant_id, workspace_id)["effective"][
        SCHEDULE_INTERVAL_KEY
    ]
    return int(raw)


# ---------------------------------------------------------------------------
# Pending run + task dispatch
# ---------------------------------------------------------------------------


def create_pending_run(
    cr: Any,
    ctx: Any,
    *,
    trigger: str,
    root_item_ids: list[Any] | None = None,
    force: bool = False,
) -> Any:
    """Create the ``pending`` placeholder run a transport returns immediately.

    Only the fields the transport already knows are filled: the roots (explicit
    ids, or an empty list — the worker resolves the change set at execute time),
    ``trigger``, ``roots_source`` and the provisional fingerprint. Everything
    else (fingerprints, counts, findings) is written by the engine.
    """
    from application.change_impact_engine import ALGORITHM_VERSION
    from application.models import ChangeImpactRun

    policy = resolved_policy(tenant_id=ctx.tenant_id, workspace_id=cr.workspace_id)
    roots = [str(value) for value in (root_item_ids or [])]
    return ChangeImpactRun.objects.create(
        tenant_id=ctx.tenant_id,
        change_request=cr,
        workspace_id=cr.workspace_id,
        baseline_id=cr.baseline_id,
        status=ChangeImpactRun.Status.PENDING,
        trigger=trigger,
        algorithm_version=ALGORITHM_VERSION,
        root_item_ids=sorted(roots),
        roots_source=(
            ChangeImpactRun.RootsSource.EXPLICIT
            if root_item_ids is not None
            else ChangeImpactRun.RootsSource.CHANGE_SET
        ),
        gate_eligible=False,
        graph_fingerprint=f"{PENDING_GRAPH_FINGERPRINT_PREFIX}{uuid4().hex}",
        include_semantic=bool(policy["effective"][SEMANTIC_EDGES_KEY]),
        forced=bool(force),
    )


def enqueue_pending_run(
    run: Any,
    ctx: Any,
    *,
    parameters: dict[str, Any] | None = None,
    root_item_ids: list[Any] | None = None,
) -> None:
    """Enqueue the worker for an existing ``pending`` run, after commit.

    Only ids cross the queue boundary (ADR-03): the worker rebuilds the caller's
    context from ``user_id``/``api_key_id`` and re-resolves the roles.
    """
    from application.change_impact_tasks import run_change_impact_analysis

    payload = {
        "tenant_id": str(ctx.tenant_id),
        "workspace_id": str(run.workspace_id),
        "user_id": str(ctx.user_id),
        "cr_id": str(run.change_request_id),
        "run_id": str(run.id),
        "auth_method": getattr(ctx.auth_method, "value", str(ctx.auth_method)),
        "api_key_id": (
            str(ctx.api_key_id) if getattr(ctx, "api_key_id", None) else None
        ),
        "trigger": run.trigger,
        "max_depth": (parameters or {}).get(MAX_DEPTH_KEY),
        "max_nodes": (parameters or {}).get(MAX_NODES_KEY),
        "include_semantic": (parameters or {}).get(SEMANTIC_EDGES_KEY),
        "include_llm": (parameters or {}).get(LLM_ANNOTATION_KEY),
        "root_item_ids": [str(value) for value in (root_item_ids or [])] or None,
        "force": bool(run.forced),
    }
    def _dispatch() -> None:
        # BE-05: the pending row is already committed. A broker/Redis outage
        # must not turn that into an opaque 500 with an orphaned `pending` run
        # that no worker ever picks up — mark it failed instead, so a retry
        # creates a fresh run and the failure is visible.
        try:
            run_change_impact_analysis.delay(**payload)
        except Exception:  # noqa: BLE001 — dispatch failure is recorded, never re-raised
            logger.exception(
                "change_impact_dispatch: could not enqueue run %s", run.id
            )
            from application.models import ChangeImpactRun

            try:
                ChangeImpactRun.objects.filter(id=run.id).update(
                    status=ChangeImpactRun.Status.FAILED,
                    error="dispatch_failed: the task queue was unavailable",
                )
            except Exception:  # noqa: BLE001 — best effort
                logger.exception(
                    "change_impact_dispatch: could not mark run %s failed", run.id
                )

    transaction.on_commit(_dispatch)


def dispatch_async_run(
    cr: Any,
    ctx: Any,
    *,
    trigger: str,
    parameters: dict[str, Any] | None = None,
    root_item_ids: list[Any] | None = None,
    force: bool = False,
) -> Any:
    """Create the placeholder run and enqueue it; returns the pending run."""
    run = create_pending_run(
        cr,
        ctx,
        trigger=trigger,
        root_item_ids=root_item_ids,
        force=force,
    )
    enqueue_pending_run(
        run, ctx, parameters=parameters, root_item_ids=root_item_ids
    )
    return run


def should_run_async(
    *,
    cr: Any,
    effective: dict[str, Any],
    async_requested: bool,
) -> bool:
    """Return whether this run must be dispatched instead of executed inline.

    Two independent reasons (plan S4.8): the caller asked for it
    (``async=true``), or the workspace is larger than the effective
    ``max_nodes`` ceiling — in which case the sync walk would run into the cap
    and answer a truncated graph on the request thread. The heuristic counts the
    workspace's ``Artifact`` rows (one indexed count), which is an upper bound
    for any reachable node set, never an exact one: a false positive costs a
    worker round-trip, a false negative would block a request thread.
    """
    if async_requested:
        return True

    from persistence.models import Artifact

    ceiling = int(effective[MAX_NODES_KEY])
    size = Artifact.objects.filter(workspace_id=cr.workspace_id).count()
    return size > ceiling


# ---------------------------------------------------------------------------
# on_write trigger (debounced)
# ---------------------------------------------------------------------------


def maybe_enqueue_on_write_analysis(cr: Any, ctx: Any) -> bool:
    """Enqueue one debounced ``on_write`` analysis for *cr*, if policy says so.

    Called by the change-request write seams (update / affected-item writes).
    Returns ``True`` when this call actually queued a run: policy trigger is
    ``on_write`` **and** the debounce window was free. Everything else is a
    no-op — a policy read failure included (an automatic analysis must never
    turn a successful CR write into a failed one).
    """
    try:
        if effective_trigger(ctx.tenant_id, cr.workspace_id) != "on_write":
            return False
    except Exception:  # noqa: BLE001 — never break the caller's write
        logger.warning(
            "on_write impact analysis skipped for CR %s: policy unavailable",
            cr.id,
            exc_info=True,
        )
        return False

    key = ON_WRITE_DEBOUNCE_KEY_TEMPLATE.format(
        tenant_id=ctx.tenant_id, cr_id=cr.id
    )
    try:
        if not cache.add(key, timezone.now().isoformat(), timeout=ON_WRITE_DEBOUNCE_SECONDS):
            return False
    except Exception:  # noqa: BLE001 — a cache outage must not fail the write
        logger.warning(
            "on_write impact analysis skipped for CR %s: cache unavailable",
            cr.id,
            exc_info=True,
        )
        return False

    try:
        policy = effective_policy(ctx.tenant_id, cr.workspace_id)
        dispatch_async_run(
            cr,
            ctx,
            trigger="on_write",
            parameters=policy["effective"],
        )
    except Exception:  # noqa: BLE001 — the write already happened
        logger.exception(
            "on_write impact analysis dispatch failed for CR %s", cr.id
        )
        return False
    return True


__all__ = [
    "ON_WRITE_DEBOUNCE_KEY_TEMPLATE",
    "ON_WRITE_DEBOUNCE_SECONDS",
    "PENDING_GRAPH_FINGERPRINT_PREFIX",
    "create_pending_run",
    "dispatch_async_run",
    "effective_policy",
    "effective_trigger",
    "enqueue_pending_run",
    "maybe_enqueue_on_write_analysis",
    "schedule_interval_hours",
    "should_run_async",
]
