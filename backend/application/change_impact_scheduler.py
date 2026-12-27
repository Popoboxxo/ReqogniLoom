"""Scheduled change-impact scan (plan S4.12, ``trigger == "scheduled"``).

A Celery-beat task ticks every few minutes
(:data:`~reqogniloom.settings.CHANGE_IMPACT_SCHEDULE_TICK_MINUTES`) and this
module decides, **per workspace**, whether the workspace's own cadence
(``change_impact.schedule_interval_hours``) is due. The tick is therefore a
single, cheap beat entry for every workspace instead of one beat row per
workspace and interval — beat rows are persisted in ``django_celery_beat`` and a
per-workspace row would have to be created, resynced and deleted whenever the
policy changes.

Cadence and budget
------------------
* The cadence gate is a cache key per ``(tenant, workspace)`` created with
  ``cache.add(key, ..., timeout=interval)``: add-if-absent is atomic, so two beat
  replicas cannot both scan the same workspace in the same interval.
* Only workspaces whose **effective** trigger is ``scheduled`` are scanned; a
  ``manual``/``on_submit``/``on_write`` workspace costs one policy read.
* Each enqueued run charges the same workspace/day budget the manual trigger
  uses (``admin_ops.rate_limits.consume_change_impact_analyze_budget``). When it
  is exhausted the scan **stops** for that workspace instead of retrying every
  candidate — the next interval gets a fresh window.

"Missing or stale"
------------------
A change request in ``draft``/``submitted`` is a candidate when its latest run
is missing, older than the workspace interval, or **older than the change
request's last modification** (the change set moved after the run). The third
rule is the cheap, index-friendly approximation of the gate's
``gate_fingerprint`` re-check; the authoritative freshness verdict stays where
it belongs — the gate re-derives it from the stored frontier and answers
``CHANGE_IMPACT_STALE``. Re-running the full fingerprint here would repeat the
graph walk the analysis is supposed to do.

Actor
-----
A scheduled run has no interactive caller, so — like
``quality_auto_assess``/``artifact_summary_sweep`` — it runs as the deployment's
configured agent key (``CHANGE_IMPACT_SCHEDULED_AGENT_KEY_ID``). Without that
key the scan is **disabled** rather than forging authority for a random user;
one warning log states it. The key must be an active ``principal_type="agent"``
API key whose user holds a write role in the workspace.

leaf_id : COMP-AS-021
req_id  : REQ-216
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

from celery import shared_task
from django.conf import settings
from django.core.cache import cache
from django.utils import timezone

from application.change_impact_async import armed_tenant
from application.change_impact_dispatch import (
    dispatch_async_run,
    effective_trigger,
    schedule_interval_hours,
)
from application.change_impact_policy import resolved_policy
from application.models import ChangeImpactRun, ChangeRequest

logger = logging.getLogger(__name__)

#: Cache key of the per-workspace cadence gate; the TTL *is* the interval.
LAST_SCAN_KEY_TEMPLATE = "change_impact:schedule:last_scan:{tenant_id}:{workspace_id}"

#: Workflow states a scheduled scan covers (spec §4.2.6).
SCANNED_STATES: tuple[str, ...] = ("draft", "submitted")

#: Upper bound of change requests enqueued per workspace and tick. The budget
#: bounds the cost as well; this bounds the loop itself on a huge backlog.
MAX_ENQUEUED_PER_WORKSPACE = 50


def _setting(name: str, default: Any) -> Any:
    return getattr(settings, name, default)


def scheduled_agent_key_id() -> UUID | None:
    """Return the configured agent API key id, or ``None`` when unset/invalid."""
    raw = str(_setting("CHANGE_IMPACT_SCHEDULED_AGENT_KEY_ID", "") or "").strip()
    if not raw:
        return None
    try:
        return UUID(raw)
    except (TypeError, ValueError):
        logger.warning(
            "CHANGE_IMPACT_SCHEDULED_AGENT_KEY_ID is not a UUID; the scheduled "
            "change-impact scan stays disabled."
        )
        return None


def _agent_context(tenant_id: UUID, workspace_id: UUID) -> Any | None:
    """Build the scheduled run's agent context, or ``None`` when unavailable."""
    from auth_tenancy.context import AuthContext, AuthMethod
    from auth_tenancy.models import ApiKey
    from auth_tenancy.services.authorization import AuthorizationService

    key_id = scheduled_agent_key_id()
    if key_id is None:
        logger.warning(
            "scheduled change-impact scan skipped: "
            "CHANGE_IMPACT_SCHEDULED_AGENT_KEY_ID is unset."
        )
        return None
    key = (
        ApiKey.objects.filter(id=key_id, principal_type="agent", revoked_at__isnull=True)
        .select_related("user")
        .first()
    )
    if key is None:
        logger.warning(
            "scheduled change-impact scan skipped: the configured agent key is "
            "missing or revoked."
        )
        return None
    if key.workspace_ids and str(workspace_id) not in {
        str(ws) for ws in key.workspace_ids
    }:
        logger.warning(
            "scheduled change-impact scan skipped for workspace %s: the agent "
            "key is not scoped to that workspace.",
            workspace_id,
        )
        return None
    roles = AuthorizationService().active_roles_for(
        user_id=key.user_id, workspace_id=workspace_id
    )
    if not roles:
        logger.warning(
            "scheduled change-impact scan skipped for workspace %s: the agent "
            "key's user has no role there.",
            workspace_id,
        )
        return None
    return AuthContext(
        user_id=key.user_id,
        tenant_id=tenant_id,
        active_roles=roles,
        auth_method=AuthMethod.API_KEY,
        api_key_id=key.id,
        workspace_id=workspace_id,
        actor_type="agent",
        agent_label=key.agent_label or "",
        scope=key.scope,
        api_key_workspace_ids=tuple(key.workspace_ids or ()),
    )


def _is_due(tenant_id: UUID, workspace_id: UUID, interval_hours: int) -> bool:
    """Return whether this workspace's cadence allows a scan now."""
    key = LAST_SCAN_KEY_TEMPLATE.format(
        tenant_id=tenant_id, workspace_id=workspace_id
    )
    return bool(
        cache.add(
            key,
            timezone.now().isoformat(),
            timeout=max(1, int(interval_hours)) * 3600,
        )
    )


def _stale_change_requests(
    workspace_id: UUID, *, interval_hours: int, now: datetime
) -> list[ChangeRequest]:
    """Return the workspace's ``draft``/``submitted`` CRs needing a new run."""
    from workflow.models import WorkflowItemState

    state_rows = WorkflowItemState.objects.filter(
        item_type="ChangeRequest",
        workspace_id=workspace_id,
        current_state__in=SCANNED_STATES,
    ).values_list("item_id", flat=True)
    item_ids = list(state_rows)
    if not item_ids:
        return []

    latest_by_cr: dict[UUID, Any] = {}
    for run in (
        ChangeImpactRun.objects.filter(
            workspace_id=workspace_id, change_request_id__in=item_ids
        )
        .order_by("created_at", "id")
        .values("change_request_id", "created_at")
    ):
        # Ascending (created_at, id), so the last write per CR is the newest
        # run; id deterministically breaks ties between equal timestamps.
        latest_by_cr[run["change_request_id"]] = run["created_at"]

    cutoff = now - timedelta(hours=max(1, int(interval_hours)))
    stale: list[ChangeRequest] = []
    for cr in ChangeRequest.objects.filter(
        id__in=item_ids, workspace_id=workspace_id
    ).order_by("id"):
        latest = latest_by_cr.get(cr.id)
        if latest is None or latest < cutoff or latest < cr.modified_at:
            stale.append(cr)
    return stale


def scan_workspace(
    tenant_id: UUID,
    workspace_id: UUID,
    *,
    now: datetime | None = None,
) -> dict[str, int | bool]:
    """Scan one workspace and enqueue an analysis per stale change request."""
    counts: dict[str, int | bool] = {
        "enqueued": 0,
        "skipped": 0,
        "budget": 0,
        "scheduled": False,
    }
    if effective_trigger(tenant_id, workspace_id) != "scheduled":
        return counts
    counts["scheduled"] = True

    interval = schedule_interval_hours(tenant_id, workspace_id)
    moment = now or timezone.now()

    ctx = _agent_context(tenant_id, workspace_id)
    if ctx is None:
        counts["skipped"] = 1
        return counts

    if not _is_due(tenant_id, workspace_id, interval):
        counts["skipped"] = 1
        return counts

    from admin_ops.rate_limits import (
        AnalyzeBudgetExceeded,
        consume_change_impact_analyze_budget,
    )

    parameters = resolved_policy(
        tenant_id=tenant_id, workspace_id=workspace_id
    )["effective"]
    candidates = _stale_change_requests(
        workspace_id, interval_hours=interval, now=moment
    )
    for cr in candidates[:MAX_ENQUEUED_PER_WORKSPACE]:
        try:
            consume_change_impact_analyze_budget(
                tenant_id=tenant_id, workspace_id=workspace_id
            )
        except AnalyzeBudgetExceeded:
            counts["budget"] = 1
            break
        try:
            dispatch_async_run(
                cr, ctx, trigger="scheduled", parameters=parameters
            )
        except Exception:  # noqa: BLE001 — one CR must not stop the scan
            logger.exception(
                "scheduled change-impact dispatch failed for CR %s", cr.id
            )
            counts["skipped"] += 1
            continue
        counts["enqueued"] += 1
    return counts


def scan_all_workspaces(*, now: datetime | None = None) -> dict[str, int | bool]:
    """Scan every tenant's workspaces; the beat task's entry point."""
    from persistence.models import Tenant

    totals: dict[str, int | bool] = {
        "enqueued": 0,
        "skipped": 0,
        "budget": 0,
        "workspaces": 0,
        "disabled": scheduled_agent_key_id() is None,
    }
    if totals["disabled"]:
        # No actor ⇒ no scheduled run. Logged once per tick instead of forging
        # authority for an arbitrary user.
        logger.info(
            "scheduled change-impact scan disabled: "
            "CHANGE_IMPACT_SCHEDULED_AGENT_KEY_ID is unset."
        )
        return totals

    for tenant_id in Tenant.objects.values_list("id", flat=True).iterator():
        with armed_tenant(tenant_id):
            workspace_ids = sorted(
                {
                    row
                    for row in ChangeRequest.objects.filter(
                        tenant_id=tenant_id
                    ).values_list("workspace_id", flat=True)
                }
            )
        totals["workspaces"] += len(workspace_ids)
        for workspace_id in workspace_ids:
            try:
                with armed_tenant(tenant_id):
                    counts = scan_workspace(tenant_id, workspace_id, now=now)
            except Exception:  # noqa: BLE001 — one workspace must not stop the sweep
                logger.exception(
                    "scheduled change-impact scan failed for workspace %s",
                    workspace_id,
                )
                totals["skipped"] += 1
                continue
            if not counts["scheduled"]:
                continue
            totals["enqueued"] += int(counts["enqueued"])
            totals["skipped"] += int(counts["skipped"])
            totals["budget"] += int(counts["budget"])
    return totals


# ---------------------------------------------------------------------------
# Celery transport (S4.12)
# ---------------------------------------------------------------------------
#
# Registered here rather than in ``application.change_impact_tasks``: this
# module imports ``change_impact_dispatch`` (it creates and enqueues the pending
# runs), so a transport module that imported it back would close the cycle
# ``dispatch -> transport -> scheduler -> dispatch`` (R2S-009). The task name is
# referenced by ``CELERY_BEAT_SCHEDULE`` and must not change.


@shared_task(name="application.scan_scheduled_change_impact")
def scan_scheduled_change_impact() -> dict[str, int | bool]:
    """Beat tick: enqueue the ``scheduled`` analyses that are due (S4.12).

    The per-workspace interval is evaluated inside :func:`scan_all_workspaces`,
    so this single beat entry serves every workspace and cadence.
    """
    try:
        return scan_all_workspaces()
    except Exception:  # noqa: BLE001 — beat task must never crash the loop
        logger.exception("scan_scheduled_change_impact failed")
        return {"enqueued": 0, "skipped": 0, "budget": 0, "workspaces": 0}


__all__ = [
    "LAST_SCAN_KEY_TEMPLATE",
    "MAX_ENQUEUED_PER_WORKSPACE",
    "SCANNED_STATES",
    "scan_all_workspaces",
    "scan_scheduled_change_impact",
    "scan_workspace",
    "scheduled_agent_key_id",
]
