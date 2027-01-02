"""ContextService — Layer-2 facade for the Workspace Context Graph (Issue #377, Task 6).

Per ADR-01 (single entry point): REST/MCP call only this facade, never
``context_graph/`` directly. Composes:
  - Hard edges: ``traceability.service.impact_analysis()`` — the SAME
    Layer-1 API ``traceability.query``/``traceability.suggest_links`` already
    call. No second traversal implementation.
  - Soft edges: a direct, indexed point query against ``ContextEdge`` (no
    recursive CTE — Task 6 scope is direct edges only; ``depth`` applies
    solely to the hard-edge side via ``impact_analysis``'s own parameter).

Global Constraints (binding on this module too): ``ContextEdge`` is never
merged into the hard-edge (upstream/downstream) lists, never given a
``LinkType`` value, and never treated as an input to coverage/VCRM/baseline/
SE-Auditor calculations.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from uuid import UUID

from django.core.cache import cache

from application.base import NotFoundError, PermissionDeniedError, ServiceBase, ValidationError
from application.permissions import assert_read_permission
from auth_tenancy.context import AuthContext

logger = logging.getLogger(__name__)

_CACHE_TTL_SECONDS = 300
_VALID_INCLUDE = frozenset({"upstream", "downstream", "semantic", "risks", "issues"})
_DEFAULT_INCLUDE = frozenset(_VALID_INCLUDE)


@dataclass
class ContextNodeDTO:
    artifact_id: str
    artifact_type: str
    title: str
    uid: str | None
    link_type: str
    depth: int


@dataclass
class SoftEdgeDTO:
    artifact_id: str
    artifact_type: str
    title: str
    uid: str | None
    edge_kind: str
    origin: str
    confidence: float
    evidence: dict


@dataclass
class ContextResult:
    artifact: dict
    upstream: list[ContextNodeDTO] = field(default_factory=list)
    downstream: list[ContextNodeDTO] = field(default_factory=list)
    semantic: list[SoftEdgeDTO] = field(default_factory=list)
    open_risks: list[dict] = field(default_factory=list)
    open_issues: list[dict] = field(default_factory=list)
    stale: bool = False
    generated_at: str | None = None
    truncated: bool = False


@dataclass
class RelatedResult:
    related: list[SoftEdgeDTO] = field(default_factory=list)
    scope: str = "workspace"
    truncated: bool = False


class UnsupportedScopeError(ValidationError):
    """Raised when a caller requests scope='tenant' (Folge-Issue D, not v1)."""


def _resolve_artifact_and_workspace(artifact_id: UUID, ctx: AuthContext):
    """Load *artifact_id* inside the caller's tenant and authorize the read.

    H-42: this used to be a bare ``Artifact.objects.filter(id=...)`` with no
    tenant scope and no authorization, so the read path trusted whatever
    tenant context happened to be on the thread and never checked the caller's
    roles. The tenant context is now derived from the caller's ``AuthContext``
    (never from ambient state), the lookup is explicitly tenant-scoped, and the
    read is gated by the RBAC matrix plus the item-level ``none`` rule.
    """
    from persistence.models import Artifact
    from persistence.tenancy import TenantContext

    assert_read_permission(ctx, what="reading artifact context")
    TenantContext.set_tenant(ctx.tenant_id)
    artifact = Artifact.objects.filter(id=artifact_id, tenant_id=ctx.tenant_id).first()
    if artifact is None:
        raise NotFoundError(f"Artifact {artifact_id} not found")
    ServiceBase._assert_item_read_permission(
        ctx, artifact.id, workspace_id=artifact.workspace_id
    )
    return artifact


def _staleness(workspace_id: UUID) -> bool:
    """True if the soft-edge portion is known-incomplete for this workspace.

    Per the plan: true when the workspace has no WorkspaceContextSettings
    row, when it is disabled, or when its projector's last run failed
    (last_error set). Issue #2729: the read goes through the active
    ContextGraphPort instead of a direct model query.
    """
    from context_graph.port import get_context_graph_port

    settings = get_context_graph_port().get_settings(workspace_id)
    if settings is None or not settings.enabled:
        return True
    return bool(settings.last_error)


def _watermark(workspace_id: UUID) -> str | None:
    """Opaque projection watermark used to bust the response cache key."""
    from context_graph.port import get_context_graph_port

    settings = get_context_graph_port().get_settings(workspace_id)
    if settings is None or not settings.last_event_id:
        return None
    return str(settings.last_event_id)


def _enrich_artifact_ids(artifact_ids: list[UUID], tenant_id: UUID) -> dict:
    """Batch title/uid/artifact_type lookup — reuses traceability.service's
    existing enrichment rather than a second implementation (Task 6 note)."""
    from traceability.service import _enrich

    return _enrich([str(a) for a in artifact_ids], tenant_id)


def get_context(
    artifact_id: UUID,
    ctx: AuthContext,
    depth: int = 2,
    include: list[str] | None = None,
    max_nodes: int = 50,
) -> ContextResult:
    """Return combined hard + soft context for a single artifact (Task 6)."""
    from django.utils import timezone

    from traceability.service import impact_analysis

    artifact = _resolve_artifact_and_workspace(artifact_id, ctx)
    workspace_id = artifact.workspace_id
    include_set = set(include) if include else set(_DEFAULT_INCLUDE)
    unknown = include_set - _VALID_INCLUDE
    if unknown:
        raise ValidationError(f"Unknown include value(s): {sorted(unknown)}")

    safe_max_nodes = max(1, min(int(max_nodes or 50), 200))

    watermark = _watermark(workspace_id)
    roles_key = ",".join(sorted(str(role) for role in getattr(ctx, "active_roles", ())))
    cache_key = (
        f"cg:ctx:{artifact_id}:{depth}:{safe_max_nodes}:"
        f"{getattr(ctx, 'user_id', '')}:{roles_key}:"
        f"{','.join(sorted(include_set))}:{watermark}"
    )
    cached = cache.get(cache_key)
    if cached is not None:
        return cached

    node = {
        "artifact_id": str(artifact.id),
        "artifact_type": artifact.artifact_type,
        "workspace_id": str(workspace_id),
    }

    upstream: list[ContextNodeDTO] = []
    downstream: list[ContextNodeDTO] = []
    truncated = False

    if "upstream" in include_set:
        nodes = impact_analysis(
            artifact_id=artifact_id,
            workspace_id=workspace_id,
            tenant_id=ctx.tenant_id,
            direction="incoming",
            max_depth=depth,
            limit=safe_max_nodes,
        )
        truncated = truncated or len(nodes) >= safe_max_nodes
        upstream = [
            ContextNodeDTO(n.artifact_id, n.artifact_type, n.title, n.uid, n.link_type, n.depth)
            for n in nodes
        ]

    if "downstream" in include_set:
        nodes = impact_analysis(
            artifact_id=artifact_id,
            workspace_id=workspace_id,
            tenant_id=ctx.tenant_id,
            direction="outgoing",
            max_depth=depth,
            limit=safe_max_nodes,
        )
        truncated = truncated or len(nodes) >= safe_max_nodes
        downstream = [
            ContextNodeDTO(n.artifact_id, n.artifact_type, n.title, n.uid, n.link_type, n.depth)
            for n in nodes
        ]

    semantic: list[SoftEdgeDTO] = []
    if "semantic" in include_set:
        semantic = _soft_edges_for_artifact(artifact_id, ctx.tenant_id, limit=safe_max_nodes)

    open_risks: list[dict] = []
    open_issues: list[dict] = []
    if "risks" in include_set:
        open_risks = _open_risks_for_artifact(artifact_id)
    if "issues" in include_set:
        open_issues = _open_issues_for_artifact(artifact_id)

    result = ContextResult(
        artifact=node,
        upstream=upstream,
        downstream=downstream,
        semantic=semantic,
        open_risks=open_risks,
        open_issues=open_issues,
        stale=_staleness(workspace_id),
        generated_at=timezone.now().isoformat(),
        truncated=truncated,
    )
    cache.set(cache_key, result, _CACHE_TTL_SECONDS)
    return result


def get_related(
    artifact_id: UUID,
    ctx: AuthContext,
    edge_kinds: list[str] | None = None,
    min_confidence: float = 0.5,
    limit: int = 10,
    scope: str = "workspace",
) -> RelatedResult:
    """Soft edges only, from ContextEdge (Task 6). ``scope`` must be
    ``"workspace"`` — ``"tenant"`` is Folge-Issue D and is rejected, not
    silently narrowed."""
    if scope != "workspace":
        raise UnsupportedScopeError(
            "scope='tenant' is not supported in v1 (Folge-Issue D) — only "
            "'workspace' is valid."
        )

    # Existence guard only: the returned artifact is not needed here, the
    # resolver raises NotFoundError for unknown ids.
    _resolve_artifact_and_workspace(artifact_id, ctx)
    safe_limit = max(1, min(int(limit or 10), 50))

    edges = _soft_edges_for_artifact(
        artifact_id,
        ctx.tenant_id,
        edge_kinds=edge_kinds,
        min_confidence=min_confidence,
        limit=safe_limit + 1,
    )
    truncated = len(edges) > safe_limit
    return RelatedResult(related=edges[:safe_limit], scope="workspace", truncated=truncated)


def _soft_edges_for_artifact(
    artifact_id: UUID,
    tenant_id: UUID,
    *,
    edge_kinds: list[str] | None = None,
    min_confidence: float = 0.0,
    limit: int = 50,
) -> list[SoftEdgeDTO]:
    """Load soft edges through the active graph port and enrich the other end.

    Issue #2729: the Postgres-specific query/ordering lives in
    :class:`context_graph.postgres_adapter.PostgresContextGraphAdapter`; this
    function keeps the application-level endpoint selection, enrichment and
    DTO mapping so the response shape is unchanged for every caller.
    """
    from context_graph.port import get_context_graph_port

    artifact_uuid = (
        artifact_id if isinstance(artifact_id, UUID) else UUID(str(artifact_id))
    )
    records = get_context_graph_port().list_soft_edges(
        artifact_uuid,
        tenant_id,
        edge_kinds=edge_kinds,
        min_confidence=min_confidence,
        limit=limit,
    )

    other_ids = [
        (r.target_id if r.source_id == artifact_uuid else r.source_id) for r in records
    ]
    enrichment = _enrich_artifact_ids(other_ids, tenant_id)

    result = []
    for r in records:
        other_id = r.target_id if r.source_id == artifact_uuid else r.source_id
        info = enrichment.get(str(other_id), {})
        result.append(
            SoftEdgeDTO(
                artifact_id=str(other_id),
                artifact_type=info.get("artifact_type", ""),
                title=info.get("title", ""),
                uid=info.get("uid"),
                edge_kind=r.edge_kind,
                origin=r.origin,
                confidence=r.confidence,
                evidence=r.evidence,
            )
        )
    return result


def _open_risks_for_artifact(artifact_id: UUID) -> list[dict]:
    """Risks trace-linked to *artifact_id*, excluding the Closed terminal state.

    Risk has no ``lifecycle_status``/outdate() escape hatch (Phase 0's
    universal soft-delete convention did not extend to Risk/Issue) — it
    tracks its own lifecycle via workflow transitions instead (REQ-165/166).

    Datenmodell-Konsolidierung Phase 1: the ``status`` column is no longer
    written by the workflow engine, so the current state is resolved through
    ``workflow.state_reader`` (batched, one query for all linked risks). Task
    12: the column is dropped, so a Risk that was never wired into a
    WorkflowItemState falls back to the risk_default preset's initial state
    instead (documented, reviewed data-loss tradeoff, see Task 12 report
    Finding 2).
    """
    from application.models import Risk
    from traceability.services import query as tl_query
    from workflow import state_reader

    linked_ids = {n.entity_id for n in tl_query(artifact_id=artifact_id, direction="upstream")}
    linked_ids |= {n.entity_id for n in tl_query(artifact_id=artifact_id, direction="downstream")}
    if not linked_ids:
        return []
    rows = list(
        Risk.objects.filter(artifact_id__in=linked_ids).values(
            "id", "title", "severity"
        )
    )
    if not rows:
        return []
    states = state_reader.current_states("Risk", (row["id"] for row in rows))
    risk_initial_state = state_reader.initial_state("Risk")
    result = []
    for row in rows:
        resolved_status = states.get(str(row["id"])) or risk_initial_state
        if resolved_status == Risk.RiskStatus.CLOSED:
            continue
        result.append({**row, "status": resolved_status})
    return result


def _open_issues_for_artifact(artifact_id: UUID) -> list[dict]:
    """Issues trace-linked to *artifact_id*, excluding terminal states
    (Closed/Resolved/Wontfix) — see :func:`_open_risks_for_artifact`."""
    from application.models import Issue
    from traceability.services import query as tl_query
    from workflow import state_reader

    linked_ids = {n.entity_id for n in tl_query(artifact_id=artifact_id, direction="upstream")}
    linked_ids |= {n.entity_id for n in tl_query(artifact_id=artifact_id, direction="downstream")}
    if not linked_ids:
        return []
    terminal = {Issue.IssueStatus.CLOSED, Issue.IssueStatus.RESOLVED, Issue.IssueStatus.WONTFIX}
    rows = list(
        Issue.objects.filter(artifact_id__in=linked_ids).values(
            "id", "title", "severity"
        )
    )
    if not rows:
        return []
    states = state_reader.current_states("Issue", (row["id"] for row in rows))
    # Task 12: the ``status`` column is dropped, so an Issue that was never
    # wired into a WorkflowItemState falls back to the issue_default
    # preset's initial state instead (documented, reviewed data-loss
    # tradeoff, see Task 12 report Finding 2).
    issue_initial_state = state_reader.initial_state("Issue")
    result = []
    for row in rows:
        resolved_status = states.get(str(row["id"])) or issue_initial_state
        if resolved_status in terminal:
            continue
        result.append({**row, "status": resolved_status})
    return result


# ---------------------------------------------------------------------------
# Settings (Task 9) — per-workspace on/off toggle + operational status
# ---------------------------------------------------------------------------

#: v1 accepts only "embedded" — reject anything else at the write path
#: rather than building a provider registry (plan's Task 3 model note).
_VALID_PROVIDERS = frozenset({"embedded"})

# Issue #2729: the set of selectable generators is owned by the pluggable
# ``context_graph.generators.registry`` (see ``validate_generator_names``),
# not by a hardcoded frozenset in this service. The default registry ships
# the ``glossary`` generator; additional generators register themselves.


@dataclass
class ContextGraphSettingsDTO:
    enabled: bool
    enabled_generators: list[str]
    provider: str
    last_projected_at: str | None
    last_refresh_at: str | None
    last_error: str
    node_count: int
    edge_count: int


def _settings_to_dto(row) -> ContextGraphSettingsDTO:
    return ContextGraphSettingsDTO(
        enabled=row.enabled,
        enabled_generators=list(row.enabled_generators or []),
        provider=row.provider,
        last_projected_at=row.last_projected_at.isoformat() if row.last_projected_at else None,
        last_refresh_at=row.last_refresh_at.isoformat() if row.last_refresh_at else None,
        last_error=row.last_error,
        node_count=row.node_count,
        edge_count=row.edge_count,
    )


_DEFAULT_SETTINGS_DTO = ContextGraphSettingsDTO(
    enabled=False,
    enabled_generators=[],
    provider="embedded",
    last_projected_at=None,
    last_refresh_at=None,
    last_error="",
    node_count=0,
    edge_count=0,
)


def get_settings(workspace_id: UUID, ctx: AuthContext) -> ContextGraphSettingsDTO:
    """Return the effective settings for *workspace_id* — a read path, so a
    missing row returns defaults (feature off) and is NEVER created as a
    side effect (Global Constraints). Issue #2729: the row comes from the
    active ContextGraphPort."""
    from context_graph.port import get_context_graph_port

    settings = get_context_graph_port().get_settings(workspace_id)
    if settings is None:
        return _DEFAULT_SETTINGS_DTO
    return _settings_to_dto(settings)


def update_settings(
    workspace_id: UUID,
    ctx: AuthContext,
    *,
    enabled: bool,
    enabled_generators: list[str] | None = None,
) -> ContextGraphSettingsDTO:
    """Create/update the settings row for *workspace_id* (Task 9).

    Creating the row for the first time with ``enabled=True``, or flipping an
    existing row False -> True, triggers an async rebuild (Celery — never
    synchronous in the request/response cycle). Setting ``enabled=False``
    does NOT delete existing ``ContextEdge`` rows — they simply stop being
    refreshed until re-enabled (scoping §3.4).
    """
    from django.db import transaction

    from auth_tenancy.models import ROLE_ADMIN
    from context_graph.generators.registry import (
        DEFAULT_GENERATOR_KEY,
        UnknownGeneratorError,
        validate_generator_names,
    )
    from context_graph.port import get_context_graph_port
    from persistence.models import Workspace
    from persistence.tenancy import TenantContext

    # H-43: the workspace id used to be trusted as-is. The service is the single
    # entry point (REST and MCP), so the admin gate the REST view performs must
    # live here too, and the lookup must run in the caller's tenant context
    # instead of whatever tenant happened to be active on the thread.
    if not ctx.has_role(ROLE_ADMIN):
        raise PermissionDeniedError(
            "Admin role required to change context graph settings"
        )
    TenantContext.set_tenant(ctx.tenant_id)
    workspace = Workspace.objects.filter(
        id=workspace_id, tenant_id=ctx.tenant_id
    ).first()
    if workspace is None:
        raise NotFoundError(f"Workspace {workspace_id} not found")

    generators = (
        list(enabled_generators)
        if enabled_generators is not None
        else [DEFAULT_GENERATOR_KEY]
    )
    # Issue #2729: the registry is the single source of truth for generator
    # names; an unknown selection is rejected with the same 400 message.
    try:
        validate_generator_names(generators)
    except UnknownGeneratorError as exc:
        raise ValidationError(str(exc)) from exc

    # Issue #2729: persistence goes through the active ContextGraphPort. The
    # outcome carries the prior enabled state for the False -> True rebuild
    # transition without a second read.
    outcome = get_context_graph_port().save_settings(
        workspace_id=workspace_id,
        tenant_id=ctx.tenant_id,
        enabled=enabled,
        enabled_generators=generators,
    )
    row = outcome.record

    # EXT-008: invalidation is owned by the context_graph app's post_save /
    # post_delete signal (see context_graph/signals.py) — the projector's cache
    # is a plain key, so a generation bump here would have no reader.

    if enabled and not outcome.previous_enabled:
        from context_graph.tasks import rebuild_workspace_graph_task

        # on_commit: the row must be durably written before the async worker
        # (a different process/connection) tries to read it.
        transaction.on_commit(lambda: rebuild_workspace_graph_task.delay(str(workspace_id)))

    return _settings_to_dto(row)


def trigger_manual_rebuild(workspace_id: UUID, ctx: AuthContext) -> None:
    """Manually trigger a rebuild without touching ``enabled`` (Task 9's
    "Rebuild now" button — for testing and for recovering from a
    ``last_error`` state without waiting for the next mutation)."""
    from django.db import transaction

    from auth_tenancy.models import ROLE_ADMIN
    from context_graph.port import get_context_graph_port
    from context_graph.tasks import rebuild_workspace_graph_task
    from persistence.tenancy import TenantContext

    # H-43: same gate as update_settings — admin only, and the settings lookup
    # is scoped to the caller's tenant (never an ambient one).
    if not ctx.has_role(ROLE_ADMIN):
        raise PermissionDeniedError("Admin role required to rebuild the context graph")
    TenantContext.set_tenant(ctx.tenant_id)
    from persistence.models import Workspace

    workspace = Workspace.objects.filter(
        id=workspace_id, tenant_id=ctx.tenant_id
    ).first()
    if workspace is None:
        raise NotFoundError(f"Workspace {workspace_id} not found")
    # #2725: a fresh workspace has no settings row yet. Rebuild now creates the
    # row on demand with safe defaults instead of dead-ending on "enable it
    # first", while still refusing foreign/unknown workspaces above. Issue
    # #2729: the upsert runs through the active graph port.
    get_context_graph_port().ensure_settings_for_rebuild(
        workspace_id=workspace_id,
        tenant_id=ctx.tenant_id,
    )
    transaction.on_commit(lambda: rebuild_workspace_graph_task.delay(str(workspace_id)))


__all__ = [
    "ContextGraphSettingsDTO",
    "ContextNodeDTO",
    "ContextResult",
    "RelatedResult",
    "SoftEdgeDTO",
    "UnsupportedScopeError",
    "get_context",
    "get_related",
    "get_settings",
    "trigger_manual_rebuild",
    "update_settings",
]
