"""Tenant-wide workspace overview aggregation (Issue #2131).

The dashboard used to collect its per-workspace metrics client-side: one
``GET /api/v1/requirements/?workspace_id=…`` per workspace, i.e. 77 requests on
a 77-workspace tenant. This service answers the whole overview in ONE request
with a **constant** number of DB queries — no per-workspace loop, no N+1.

It lives in the application layer (ADR-01 single entry point) so the REST
``WorkspaceViewSet`` only maps the result to a response; no ORM access in the
view.

KPI semantics are shared with the existing readers rather than re-invented:

* ``open_requirements`` — not in a terminal-positive state of the workspace's
  active Requirement workflow. That is exactly the rule
  ``workflow.services.terminal_positive_states`` implements and
  ``workspace.get_context`` exposes as ``open_requirements_count``
  (SYSTEMAUDIT SA-56).
* ``open_issues`` — neither terminal-positive (``closed``) nor
  outdated-equivalent (``wontfix``) in the Issue workflow.
* ``change_requests_awaiting_approval`` — the states that are neither the
  initial state, nor terminal-positive, nor outdated-equivalent. For the stock
  ``ccb_approval`` graph that is ``{"submitted", "under_review"}``, derived from
  the workspace's actual definition (never a hardcoded literal).
* ``last_activity_at`` — the newest ``modified_at``/``updated_at`` across the
  workspace's artifact-backed rows.

All three state groups come from :func:`workflow.services.state_sets_from_workflow_json`,
applied to definitions fetched in one query, so the derivation cannot drift
from :func:`workflow.services.terminal_positive_states`.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

from django.db.models import Count, Max, Q
from django.utils import timezone

from persistence.models import (
    Artifact,
    ChangeRequest,
    Issue,
    LifecycleStatus,
    Requirement,
)
from workflow.models import WorkflowEngineDefinition, WorkflowItemState
from workflow.services import DerivedStateSets, state_sets_from_workflow_json

from .base import ServiceBase
from .workspace_service import WorkspaceService

#: A workspace counts as "active" when it saw artifact activity in this window.
ACTIVITY_WINDOW_DAYS = 30

_ITEM_TYPES: tuple[str, ...] = ("Requirement", "Issue", "ChangeRequest")

_EMPTY_STATE_SETS = DerivedStateSets(frozenset(), frozenset(), frozenset())


def _empty_totals(workspaces: int = 0) -> dict[str, int]:
    return {
        "workspaces": workspaces,
        "open_requirements": 0,
        "open_issues": 0,
        "change_requests_awaiting_approval": 0,
        "active_workspaces_30d": 0,
    }


def _group_state_counts(
    item_type: str, workspace_ids: list[UUID], active_ids: Any
) -> dict[UUID, dict[str, int]]:
    """Count the current workflow state of the active items, per workspace.

    Args:
        item_type: Workflow item type (``"Requirement"``, …).
        workspace_ids: Workspaces to include.
        active_ids: A ``values("id")`` QuerySet of the (non-outdated) item ids.

    Returns:
        ``{workspace_id: {state: count}}``.
    """
    rows = (
        WorkflowItemState.objects.filter(
            item_type=item_type,
            workspace_id__in=workspace_ids,
            item_id__in=active_ids,
        )
        .values("workspace_id", "current_state")
        .annotate(total=Count("id"))
    )
    grouped: dict[UUID, dict[str, int]] = {}
    for row in rows:
        grouped.setdefault(row["workspace_id"], {})[row["current_state"]] = row["total"]
    return grouped


def _totals_by_workspace(queryset: Any, workspace_field: str) -> dict[UUID, int]:
    """``{workspace_id: row count}`` for a grouped queryset (one query)."""
    rows = queryset.values(workspace_field).annotate(total=Count("id"))
    return {row[workspace_field]: row["total"] for row in rows}


def _sum_states(counts: dict[str, int], states: frozenset[str]) -> int:
    return sum(count for state, count in counts.items() if state in states)


class WorkspaceOverviewService(ServiceBase):
    """COMP-AS-WS — dashboard overview read over the caller's readable workspaces."""

    def build_overview(self, ctx: Any) -> dict[str, Any]:
        """Return per-workspace KPIs plus totals for every readable workspace.

        #2341: the row set is exactly ``WorkspaceService.list_workspaces``
        (role assignments, tenant-admin, or API-key fence) — not the whole
        tenant.

        Args:
            ctx: The resolved :class:`AuthContext`.

        Returns:
            ``{"workspaces": [{workspace_id, name, open_requirements,
            open_issues, change_requests_awaiting_approval, last_activity_at}],
            "totals": {...}}``. An empty tenant yields ``workspaces: []`` and
            zeroed totals.
        """
        self._set_tenant_context(ctx)

        workspace_rows = list(
            WorkspaceService().list_workspaces(ctx).values("id", "name")
        )
        if not workspace_rows:
            return {"workspaces": [], "totals": _empty_totals()}

        workspace_ids = [row["id"] for row in workspace_rows]

        state_sets = self._load_state_sets(workspace_ids)
        requirement_totals, requirement_states = self._count(
            Requirement,
            "Requirement",
            workspace_ids,
            # Requirement's authoritative workspace lives on its backing
            # Artifact (the denormalized ``workspace`` column may be NULL on
            # rows created before #133).
            Q(
                artifact__workspace_id__in=workspace_ids,
                artifact__lifecycle_status=LifecycleStatus.ACTIVE,
            ),
            totals_field="artifact__workspace_id",
        )
        issue_totals, issue_states = self._count_loosely_backed(
            Issue, "Issue", workspace_ids
        )
        cr_totals, cr_states = self._count_loosely_backed(
            ChangeRequest, "ChangeRequest", workspace_ids
        )
        last_activity = self._last_activity(workspace_ids)

        cutoff = timezone.now() - timedelta(days=ACTIVITY_WINDOW_DAYS)
        rows: list[dict[str, Any]] = []
        active_workspaces = 0
        for row in workspace_rows:
            workspace_id = row["id"]
            sets = state_sets.get(workspace_id, {})

            requirement_sets = sets.get("Requirement", _EMPTY_STATE_SETS)
            open_requirements = max(
                0,
                requirement_totals.get(workspace_id, 0)
                - _sum_states(
                    requirement_states.get(workspace_id, {}),
                    requirement_sets.terminal_positive,
                ),
            )

            issue_sets = sets.get("Issue", _EMPTY_STATE_SETS)
            open_issues = max(
                0,
                issue_totals.get(workspace_id, 0)
                - _sum_states(
                    issue_states.get(workspace_id, {}),
                    issue_sets.terminal_positive | issue_sets.outdated_equivalent,
                ),
            )

            cr_sets = sets.get("ChangeRequest", _EMPTY_STATE_SETS)
            awaiting_approval = _sum_states(
                cr_states.get(workspace_id, {}), cr_sets.awaiting_approval
            )

            activity = last_activity.get(workspace_id)
            if activity is not None and activity >= cutoff:
                active_workspaces += 1

            rows.append(
                {
                    "workspace_id": str(workspace_id),
                    "name": row["name"],
                    "open_requirements": open_requirements,
                    "open_issues": open_issues,
                    "change_requests_awaiting_approval": awaiting_approval,
                    "last_activity_at": activity.isoformat() if activity else None,
                }
            )

        totals = {
            "workspaces": len(rows),
            "open_requirements": sum(r["open_requirements"] for r in rows),
            "open_issues": sum(r["open_issues"] for r in rows),
            "change_requests_awaiting_approval": sum(
                r["change_requests_awaiting_approval"] for r in rows
            ),
            "active_workspaces_30d": active_workspaces,
        }
        return {"workspaces": rows, "totals": totals}

    # -- internals ---------------------------------------------------------

    @staticmethod
    def _load_state_sets(
        workspace_ids: list[UUID],
    ) -> dict[UUID, dict[str, DerivedStateSets]]:
        """One query: every relevant definition, derived in memory."""
        definitions = WorkflowEngineDefinition.objects.filter(
            workspace_id__in=workspace_ids, item_type__in=_ITEM_TYPES
        ).values("workspace_id", "item_type", "workflow_json")

        by_workspace: dict[UUID, dict[str, DerivedStateSets]] = {}
        for definition in definitions:
            by_workspace.setdefault(definition["workspace_id"], {})[
                definition["item_type"]
            ] = state_sets_from_workflow_json(definition["workflow_json"] or {})
        return by_workspace

    @staticmethod
    def _count(
        model: Any,
        item_type: str,
        workspace_ids: list[UUID],
        filter_q: Q,
        *,
        totals_field: str,
    ) -> tuple[dict[UUID, int], dict[UUID, dict[str, int]]]:
        """Totals + state counts for a strictly artifact-backed item type."""
        totals = _totals_by_workspace(
            model.objects.filter(filter_q),
            totals_field,
        )
        active_ids = model.objects.filter(filter_q).values("id")
        states = _group_state_counts(item_type, workspace_ids, active_ids)
        return totals, states

    @staticmethod
    def _count_loosely_backed(
        model: Any, item_type: str, workspace_ids: list[UUID]
    ) -> tuple[dict[UUID, int], dict[UUID, dict[str, int]]]:
        """Totals + state counts for Issue/ChangeRequest (nullable artifact)."""
        # A row with no backing Artifact cannot be soft-deleted; only an
        # outdated backing Artifact excludes the row.
        active_filter = Q(artifact__isnull=True) | Q(
            artifact__lifecycle_status=LifecycleStatus.ACTIVE
        )
        totals = _totals_by_workspace(
            model.objects.filter(workspace_id__in=workspace_ids).filter(active_filter),
            "workspace_id",
        )
        active_ids = (
            model.objects.filter(workspace_id__in=workspace_ids)
            .filter(active_filter)
            .values("id")
        )
        states = _group_state_counts(item_type, workspace_ids, active_ids)
        return totals, states

    @staticmethod
    def _last_activity(workspace_ids: list[UUID]) -> dict[UUID, datetime]:
        """Newest activity timestamp per workspace (three grouped queries)."""
        activity: dict[UUID, datetime] = {}
        sources = (
            (Artifact, "workspace", "modified_at"),
            (Issue, "workspace_id", "updated_at"),
            (ChangeRequest, "workspace_id", "updated_at"),
        )
        for model, workspace_field, time_field in sources:
            rows = (
                model.objects.filter(**{f"{workspace_field}__in": workspace_ids})
                .values(workspace_field)
                .annotate(latest=Max(time_field))
            )
            for row in rows:
                workspace_id = row[workspace_field]
                latest = row["latest"]
                if latest is None:
                    continue
                current = activity.get(workspace_id)
                if current is None or latest > current:
                    activity[workspace_id] = latest
        return activity
