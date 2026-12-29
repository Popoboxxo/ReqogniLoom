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
from typing import TYPE_CHECKING, Any

from celery import shared_task

if TYPE_CHECKING:
    from auth_tenancy.context import AuthContext, AuthMethod

# Worker-context helpers are defined locally so this module does not import
# private helpers from ``application.tasks`` (ADR-03).
def _resolve_agent_context(tenant_id: str, api_key_id: str | None) -> AuthContext:
    """Rebuild the producer's agent :class:`AuthContext` inside the worker.

    ADR-03: only ``tenant_id`` and the API-key **id** cross the queue boundary,
    never the credential. The key is looked up under the propagated tenant
    (armed by ``set_request_tenant``; RLS at the DB layer narrows it further),
    so a foreign-tenant key id cannot be used to forge provenance. Fail-closed:
    a missing id, an id that does not resolve to an active key in this tenant,
    or a key whose scope cannot author content raises
    :class:`~application.base.ProducerContextRequiredError` — a human or system
    context must never produce an unstamped proposal (ADR-019 7(f)).

    #1987: the key's *principal label* is not the gate — the credential is. The
    worker accepts an agent-principal key and a user-principal plugin key with
    the explicit ``author`` scope, exactly like the dispatcher's
    :func:`~application.base.require_producer_context`, and runs that very same
    helper on the rebuilt context so the two paths cannot drift. A human bearer
    (no propagated key id) and a read-only key stay refused.
    """
    from uuid import UUID

    from django.db.models import Q
    from django.utils import timezone

    from application.base import ProducerContextRequiredError, require_producer_context
    from auth_tenancy.context import AuthContext, AuthMethod
    from auth_tenancy.models import ApiKey
    from auth_tenancy.services.authentication import resolve_api_key_actor_type

    if not api_key_id:
        raise ProducerContextRequiredError(
            "run_traceability_suggest_links: no api_key_id was propagated; "
            "refusing to produce a suggestion outside an agent/API-key context."
        )
    # No principal_type filter: a user-principal author-scoped plugin key is a
    # legitimate producer too (#1987). The scope gate below narrows this set.
    key = (
        ApiKey.objects.filter(
            id=api_key_id,
            revoked_at__isnull=True,
        )
        # H-58: an expired key is as dead as a revoked one -- rebuilding the
        # worker context must not resurrect it (same predicate the auth path
        # applies: authentication.py).
        .filter(Q(expires_at__isnull=True) | Q(expires_at__gt=timezone.now()))
        .select_related("user")
        .first()
    )
    if key is None:
        raise ProducerContextRequiredError(
            "run_traceability_suggest_links: the propagated api_key_id does not "
            "resolve to an active API key in this tenant."
        )
    ctx = AuthContext(
        user_id=key.user_id,
        tenant_id=UUID(str(tenant_id)),
        active_roles=(),
        auth_method=AuthMethod.API_KEY,
        api_key_id=key.id,
        # Keep the M2 proposal stamp / self-confirm block aligned with the
        # synchronous path for user-principal author keys as well.
        actor_type=resolve_api_key_actor_type(
            principal_type=key.principal_type, scope=key.scope
        ),
        agent_label=key.agent_label or "",
        scope=key.scope,
        api_key_workspace_ids=tuple(key.workspace_ids or ()),
    )
    # Single source of truth: the exact gate the synchronous dispatcher path
    # uses. Refuses a read-only / unknown scope and any non-key-shaped context.
    require_producer_context(ctx)
    # Narrower than the scope gate on purpose: a user-principal key with a
    # legacy scope other than 'author' keeps ``actor_type="user"``, and the M2
    # proposal stamp in TraceLinkService keys off that flag. Refusing it here
    # keeps this worker gate at least as strict as the original
    # ``principal_type="agent"`` filter — the only widening is the #1987 case
    # (author-scoped plugin keys, which resolve to ``agent`` above). No
    # unstamped, unreviewed proposal can be persisted.
    if not ctx.is_agent:
        raise ProducerContextRequiredError(
            "run_traceability_suggest_links: the propagated API key is not an "
            "agent producer context; refusing to write an unstamped proposal."
        )
    return ctx


def _coerce_auth_method(raw: str | None) -> AuthMethod:
    """Map the request's auth-method value back onto :class:`AuthMethod`.

    Only the *mechanism* crosses the queue boundary (ADR-03: never a
    credential), so ``API_KEY`` is deliberately not representable: an
    ``AuthContext`` claiming ``API_KEY`` with ``api_key_id=None`` is a context
    that never existed (see ``_resolve_agent_context`` for the path that does
    rebuild a key context — it needs the key id). Such a caller degrades to
    ``BEARER_TOKEN``, and every unknown value does too instead of guessing a
    privileged mechanism.
    """
    from auth_tenancy.context import AuthMethod

    try:
        method = raw if isinstance(raw, AuthMethod) else AuthMethod(raw)
    except ValueError:
        return AuthMethod.BEARER_TOKEN
    if method is AuthMethod.API_KEY:
        return AuthMethod.BEARER_TOKEN
    return method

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
