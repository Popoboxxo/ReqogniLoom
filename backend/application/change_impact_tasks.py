"""Celery transports for change-impact runs (plan S4.8 / S7.9).

The worker, watchdog and retention task bodies live here, not in
:mod:`application.tasks`, so that the change-impact cluster stays a *sink* of
the application import graph.

Why a separate module (R2S-009)
-------------------------------
``application.tasks`` is itself part of the pre-existing
``ServiceBase``/event-bus service SCC. Every task body that reaches into the
change-impact cluster (``change_impact_async``, ``change_impact_retention``)
closes a cycle ``tasks -> change_impact_* -> application.base -> ... -> tasks``.
The architecture gate (``tests/test_architecture_contracts.py``) resolves
imports with ``ast.walk``, so a function-local import is still an edge —
deferring the import does not help, the edge has to move out of the cyclic
module.

Hosting these transports in their own module removes those edges while keeping
every task name (and therefore the beat schedule in
``reqogniloom.settings.CELERY_BEAT_SCHEDULE``) unchanged. The module is loaded at
worker start via ``app.autodiscover_tasks(['application'],
related_name='change_impact_tasks')`` in :mod:`reqogniloom.celery`; it is
deliberately **not** imported by ``application.tasks``.

The ``scheduled`` scan transport lives in
:mod:`application.change_impact_scheduler` instead: that module imports
:mod:`application.change_impact_dispatch` (it creates and enqueues the pending
runs), so a transport here that imported it back would close a second cycle
``dispatch -> transport -> scheduler -> dispatch``.

Each body stays a thin transport: the decisions are taken in
:mod:`application.change_impact_async` (worker + watchdog) and
:mod:`application.change_impact_retention` (GC).

leaf_id : COMP-AS-021
req_id  : REQ-216
"""
from __future__ import annotations

import logging
from typing import Any

from celery import shared_task

# Shared worker-context helpers: only ids cross the queue boundary (ADR-03), the
# worker re-arms the tenant and rebuilds the caller's context. Kept in
# ``application.tasks`` because the traceability/release long-runners use the
# same helpers.
from application.tasks import _coerce_auth_method, _resolve_agent_context

logger = logging.getLogger(__name__)


@shared_task(name="application.run_change_impact_analysis")
def run_change_impact_analysis(
    tenant_id: str,
    workspace_id: str,
    user_id: str,
    cr_id: str,
    run_id: str,
    *,
    auth_method: str | None = None,
    api_key_id: str | None = None,
    trigger: str | None = None,
    max_depth: int | None = None,
    max_nodes: int | None = None,
    include_semantic: bool | None = None,
    include_llm: bool | None = None,
    root_item_ids: list[str] | None = None,
    force: bool = False,
) -> dict[str, Any]:
    """Execute one ``pending`` change-impact run inside a worker (S4.8).

    The transport already persisted and returned the ``pending`` run, so this
    task fills *that* row (``resume_run_id``) rather than creating a second one;
    status is read back through the normal ``impact_run`` / ``impact_context``
    projection.

    Only ids cross the queue boundary (ADR-03) — never the credential. The
    worker re-arms both isolation layers and rebuilds the caller's context: from
    the API-key row when ``api_key_id`` was propagated (scheduled runs), or from
    the user's roles in the workspace (a human ``async=true`` run).

    The run is **terminal, not retried**: the worker marks a failure ``failed``
    with its error text (so the caller gets a verdict instead of a ``running``
    row forever) and swallows it. A replayed message (``task_acks_late``) finds
    a completed/failed row and returns it unchanged.
    """
    from uuid import UUID

    from application.change_impact_async import ChangeImpactRunWorker, armed_tenant
    from auth_tenancy.context import AuthContext
    from auth_tenancy.services.authorization import AuthorizationService

    with armed_tenant(tenant_id):
        run_uuid = None
        try:
            run_uuid = UUID(str(run_id))
            tenant_uuid = UUID(str(tenant_id))
            workspace_uuid = UUID(str(workspace_id))
            if api_key_id:
                ctx = _resolve_agent_context(tenant_id, api_key_id)
            else:
                user_uuid = UUID(str(user_id))
                ctx = AuthContext(
                    user_id=user_uuid,
                    tenant_id=tenant_uuid,
                    active_roles=AuthorizationService().active_roles_for(
                        user_id=user_uuid, workspace_id=workspace_uuid
                    ),
                    auth_method=_coerce_auth_method(auth_method),
                    api_key_id=None,
                    workspace_id=workspace_uuid,
                )
            run = ChangeImpactRunWorker().execute(
                run_uuid,
                ctx,
                trigger=trigger,
                max_depth=max_depth,
                max_nodes=max_nodes,
                include_semantic=include_semantic,
                include_llm=include_llm,
                root_item_ids=root_item_ids,
                force=force,
            )
            return {
                "run_id": str(run.id),
                "change_request_id": str(run.change_request_id),
                "status": run.status,
                "error": run.error,
            }
        except Exception as exc:  # noqa: BLE001 — terminal, never retry
            logger.exception(
                "run_change_impact_analysis failed for run=%s", run_id
            )
            if run_uuid is not None:
                try:
                    ChangeImpactRunWorker._mark_failed(  # noqa: SLF001 — shared failure seam
                        run_uuid, f"{type(exc).__name__}: {exc}"
                    )
                except Exception:  # noqa: BLE001 — marking failure must not mask it
                    logger.exception(
                        "could not mark change-impact run %s failed", run_uuid
                    )
            return {
                "run_id": str(run_id),
                "change_request_id": str(cr_id),
                "status": "failed",
                "error": type(exc).__name__,
            }


@shared_task(name="application.sweep_change_impact_runs")
def sweep_change_impact_runs() -> dict[str, int]:
    """Watchdog: fail ``pending``/``running`` runs older than the timeout (S4.8).

    Registered as a short-interval beat task. Errors are logged and swallowed so
    a transient database outage never crashes the beat loop — the next tick
    sweeps the same rows.
    """
    from application.change_impact_async import sweep_stale_runs

    try:
        return sweep_stale_runs()
    except Exception:  # noqa: BLE001 — beat task must never crash the loop
        logger.exception("sweep_change_impact_runs failed")
        return {"swept": 0, "tenants": 0}


@shared_task(name="application.purge_change_impact_runs")
def purge_change_impact_runs() -> dict[str, int | bool]:
    """Beat tick: delete old, unprotected change-impact runs (S7.9).

    Bounds the ``as_change_impact_*`` tables (spec §5.2: newest N per change
    request or TTL). Every decision is taken in
    :func:`application.change_impact_retention.purge_runs`; this body is only
    the transport. Errors are logged and swallowed so a transient database
    outage never crashes the beat loop — the next tick retries.
    """
    from application.change_impact_retention import empty_summary, purge_runs

    try:
        summary = purge_runs()
        if summary["runs"]:
            logger.info("purge_change_impact_runs: %s", summary)
        return summary
    except Exception:  # noqa: BLE001 — beat task must never crash the loop
        logger.exception("purge_change_impact_runs failed")
        return empty_summary(enabled=True)
