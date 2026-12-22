"""
ARCH-L1-007 TraceabilityEngine — Public service facade.

leaf_id: COMP-TE-001, COMP-TE-002, COMP-TE-003, COMP-TE-004
req_id: REQ-L2-TE-001 through REQ-L2-TE-015

This module is the single public import surface for downstream consumers
(ApplicationService, BaselineService). All TraceabilityEngine operations
are accessed through these functions.

Public import paths:
    from traceability.services import (
        query,
        coverage,
        collect_trace_graph,
        create_trace_link,
        get_trace_link,
        update_trace_link,
        delete_trace_link,
        batch_create_trace_links,
        batch_delete_trace_links,
        get_coverage_data,
        generate_vcrm,
        export_vcrm_csv,
        export_vcrm_pdf,
        validate_graph_integrity,
    )

Architecture:
  docs/se/L1/Gesamtsystem/L2/TraceabilityEngineSystem/
  L2_TraceabilityEngineSystem_Architecture.md
"""
from __future__ import annotations

import logging
import uuid
from collections.abc import Callable
from typing import Any

from django.core.cache import cache
from django.db import transaction
from django.db.models import QuerySet

from traceability.coverage_calculator import CoverageCalculator
from traceability.exceptions import (  # noqa: F401  (re-exported for callers)
    CrossTenantLinkError,
    CycleDetectedError,
    InvalidFilterError,
    InvalidLinkTypeError,
    PayloadTooLargeError,
    QueryTimeoutError,
    SourceNotFoundError,
    TargetNotFoundError,
    TraceLinkError,
)
from traceability.query_engine import QueryEngine
from traceability.trace_link_manager import TraceLinkManager
from traceability.types import (  # noqa: F401  (re-exported)
    VALID_LINK_TYPES,
    CoverageData,
    CoverageReport,
    Direction,
    LinkType,
    NeighborResult,
    TraceGraphData,
    TransitiveResult,
    VCRMMatrix,
    VCRMRow,  # H1: Bug fix — was in __all__ but not imported
)
from traceability.vcrm_report_generator import VCRMReportGenerator

# Module-level singleton instances (lazy-initialized per request context)
_manager = TraceLinkManager()
_query_engine = QueryEngine()
_coverage_calc = CoverageCalculator()
_vcrm_gen = VCRMReportGenerator(
    coverage_calculator=_coverage_calc,
    query_engine=_query_engine,
)

logger = logging.getLogger(__name__)

#: Reaction-rules hook (SPEC-reaction-rules 4.4/6.6). Registered by
#: ``ApplicationConfig.ready``; receives ``(tenant_id, changes, actor_id)``
#: where ``changes`` is a list of dicts with ``action``
#: (``created``/``updated``/``deleted``), ``link_type``, ``old_link_type``,
#: ``source_id`` and ``target_id``.
LinkHook = Callable[[uuid.UUID | None, list[dict[str, Any]], uuid.UUID | None], None]
_link_hook: LinkHook | None = None


def register_link_hook(hook: LinkHook) -> None:
    """Set the hook that runs when a TraceLink is created, changed or deleted."""
    global _link_hook
    _link_hook = hook


def _notify_link_hook(
    changes: list[dict[str, Any]], actor_id: uuid.UUID | None = None
) -> None:
    if _link_hook is None or not changes:
        return
    from persistence.tenancy import TenantContext

    if not TenantContext.is_set():
        return
    # Inside the writer's transaction: a hook failure rolls the link write back
    # instead of leaving a committed link without its reaction job.
    _link_hook(TenantContext.get_tenant(), changes, actor_id)


# ---------------------------------------------------------------------------
# REQ-104 (DEEP_SYSTEM_ANALYSIS.md BE-22): VCRM matrix read-model cache
# ---------------------------------------------------------------------------
#
# Extended-rigor workspaces with thousands of trace links make the live graph
# traversal behind ``generate_vcrm`` expensive. The computed matrix is cached in
# the shared Redis cache (REQ-033) with a short TTL and invalidated on any
# TraceLink mutation (see application.cache_invalidation).
TRACEABILITY_MATRIX_CACHE_TTL = 300  # seconds (5 minutes)
_MATRIX_CACHE_PREFIX = "reqogniloom:traceability-matrix"


def traceability_matrix_cache_key(
    workspace_id: uuid.UUID | str,
    baseline_id: uuid.UUID | str | None = None,
    *,
    include_outdated: bool = False,
) -> str:
    """Return the shared-cache key for a workspace's VCRM matrix (REQ-104).

    The key is workspace-scoped and varies by baseline snapshot so baseline
    diffs never collide with the live matrix. #1977: it also varies by the
    ``include_outdated`` mode, so the default (coverage-parity) matrix and the
    explicit audit/compliance matrix never serve each other's rows. It shares
    the ``reqogniloom:`` namespace used by ``application.cache_invalidation``
    so the existing workspace pattern-invalidation also reaches these keys.
    """
    variant = str(baseline_id) if baseline_id is not None else "live"
    mode = "outdated" if include_outdated else "active"
    return f"{_MATRIX_CACHE_PREFIX}:{workspace_id}:{variant}:{mode}"


# ---------------------------------------------------------------------------
# IF-TE-EXT-IN-001: Query interface
# ---------------------------------------------------------------------------

def query(
    artifact_id: uuid.UUID,
    direction: str,
    transitive: bool = False,
    cross_project: bool = False,
) -> list[NeighborResult | TransitiveResult]:
    """Query upstream or downstream graph neighbors for an artifact.

    IF-TE-EXT-IN-001 (ApplicationService → QueryEngine).

    Args:
        artifact_id: Starting artifact UUID.
        direction: "upstream" | "downstream".
        transitive: If True, compute transitive closure (all reachable nodes).
        cross_project: If True, traverse cross-workspace links.

    Returns:
        List of NeighborResult (direct) or TransitiveResult (transitive).

    Raises:
        QueryTimeoutError: if the DB timeout fires (>5s).

    REQ-L2-TE-004, REQ-L2-TE-005
    """
    return _query_engine.query(
        artifact_id=artifact_id,
        direction=direction,
        transitive=transitive,
        cross_project=cross_project,
    )


# IF-TE-EXT-IN-004: Baseline trace graph collection
def collect_trace_graph(workspace_id: uuid.UUID) -> TraceGraphData:
    """Collect the full trace graph of a workspace for Baseline snapshots.

    IF-TE-EXT-IN-004 (BaselineService → QueryEngine).

    REQ-L2-TE-008: ≤500ms, raises PayloadTooLargeError above 100k items.
    """
    return _query_engine.collect_trace_graph(workspace_id=workspace_id)


# ---------------------------------------------------------------------------
# IF-TE-EXT-IN-002: Coverage interface
# ---------------------------------------------------------------------------

def coverage(
    workspace_id: uuid.UUID,
    artifact_type: str | None = None,
    link_type: str | None = None,
    *,
    include_unreviewed_ai: bool = False,
) -> CoverageReport:
    """Compute test coverage for Requirements in a workspace.

    IF-TE-EXT-IN-002 (ApplicationService → CoverageCalculator).

    REQ-L2-TE-006 / REQ-L2-TE-007 / REQ-L2-TE-012 (≤500ms).

    #424/R4: this facade deliberately inherits the calculator's new
    ``include_unreviewed_ai=False`` default — an unreviewed AI-generated
    TestCase is not coverage. Pass ``True`` for the raw view.
    """
    return _coverage_calc.coverage(
        workspace_id=workspace_id,
        artifact_type=artifact_type,
        link_type=link_type,
        include_unreviewed_ai=include_unreviewed_ai,
    )


def get_coverage_data(
    workspace_id: uuid.UUID,
    baseline_id: uuid.UUID | None = None,
    *,
    include_outdated: bool = False,
    include_unreviewed_ai: bool = False,
) -> CoverageData:
    """Return per-requirement test-case data (used by VCRMReportGenerator).

    IF-TE-INT-004. REQ-L2-TE-013.

    #1977: ``include_outdated`` defaults to ``False`` for parity with
    ``traceability.coverage``; pass ``True`` for the legacy all-rows
    audit/compliance behavior. The facade no longer forces ``True``.
    #424/R4: ``include_unreviewed_ai`` defaults to ``False``, so the facade
    also drops unreviewed AI test cases — the intended semantics; pass
    ``True`` for the raw view.
    """
    return _coverage_calc.get_coverage_data(
        workspace_id=workspace_id,
        baseline_id=baseline_id,
        include_outdated=include_outdated,
        include_unreviewed_ai=include_unreviewed_ai,
    )


# ---------------------------------------------------------------------------
# IF-TE-EXT-IN-003: TraceLink CRUD
# ---------------------------------------------------------------------------

def create_trace_link(
    source_id: uuid.UUID,
    target_id: uuid.UUID,
    link_type: str,
    created_by_id: uuid.UUID | None = None,
    rationale: str = "",
):
    """Create a single TraceLink.

    IF-TE-EXT-IN-003. REQ-L2-TE-001 / REQ-L2-TE-002 / REQ-L2-TE-010 / REQ-L2-TE-011.

    Args:
        rationale: Q1.6 — optional free text stating why these two artifacts
            are linked. Defaults to "" so existing callers are unaffected.

    Raises:
        InvalidLinkTypeError: link_type not in 8 valid types.
        SourceNotFoundError / TargetNotFoundError: artifact missing.
        CrossTenantLinkError: endpoints belong to different tenants.
        CycleDetectedError: creating the link would form a cycle.
    """
    with transaction.atomic():
        result = _manager.create(
            source_id=source_id,
            target_id=target_id,
            link_type=link_type,
            created_by_id=created_by_id,
            rationale=rationale,
        )
        _notify_link_hook(
            [
                {
                    "action": "created",
                    "link_type": result.link_type,
                    "source_id": result.source_id,
                    "target_id": result.target_id,
                }
            ],
            actor_id=created_by_id,
        )
        return result


def get_trace_link(link_id: uuid.UUID):
    """Retrieve a single TraceLink (tenant-scoped).

    IF-TE-EXT-IN-003. REQ-L2-TE-011.
    """
    return _manager.get(link_id=link_id)


def list_trace_links(
    workspace_id: uuid.UUID | None = None,
    filters: dict | None = None,
    link_type: str | None = None,
) -> list:
    """List the actual TraceLink rows for the active tenant (fix #264).

    IF-TE-EXT-IN-003. REQ-L2-TE-011 (tenant-scoped via TenantManager).

    ``query()`` returns :class:`NeighborResult` projections, which carry the
    *neighbour* entity but neither the TraceLink's own primary key nor both
    endpoints. Callers that must prove a link really exists in the database
    (round-trip verification after ``create_trace_link``) need the ORM rows
    themselves, hence this thin read-only facade over
    ``TraceLinkManager.get_trace_links``.

    Args:
        workspace_id: Restrict to links whose *source* lives in this workspace.
        filters: Extra ORM filter kwargs, e.g. ``{"target_id": <uuid>}``.
        link_type: Restrict to a single link type.

    Returns:
        List of TraceLink ORM instances (``source``/``target`` select_related).
    """
    return _manager.get_trace_links(
        workspace_id=workspace_id,
        filters=filters,
        link_type=link_type,
    )


def list_trace_links_queryset(
    workspace_id: uuid.UUID | None = None,
    filters: dict | None = None,
    link_type: str | None = None,
) -> QuerySet:
    """Lazy variant of :func:`list_trace_links` for paginated REST listings.

    Fix #571: unlike ``list_trace_links``, this does not materialize the
    result set — it hands back the queryset itself so a caller (DRF's
    paginator) can apply ``LIMIT``/``OFFSET`` at the database level instead
    of loading every matching row (and its wide pgvector ``embedding`` vector)
    into memory before pagination gets a chance to slice it.
    """
    return _manager.get_trace_links_queryset(
        workspace_id=workspace_id,
        filters=filters,
        link_type=link_type,
    )


def update_trace_link(
    link_id: uuid.UUID,
    link_type: str | None = None,
    modified_by_id: uuid.UUID | None = None,
):
    """Update a TraceLink's link_type.

    IF-TE-EXT-IN-003. REQ-L2-TE-010 (audit: modified_by / modified_at).
    """
    old_link_type = None
    with transaction.atomic():
        if _link_hook is not None:
            before = _manager.get(link_id=link_id)
            old_link_type = before.link_type
        result = _manager.update(
            link_id=link_id,
            link_type=link_type,
            modified_by_id=modified_by_id,
        )
        _notify_link_hook(
            [
                {
                    "action": "updated",
                    "link_type": result.link_type,
                    "old_link_type": old_link_type,
                    "source_id": result.source_id,
                    "target_id": result.target_id,
                }
            ],
            actor_id=modified_by_id,
        )
        return result


def delete_trace_link(link_id: uuid.UUID) -> None:
    """Delete a TraceLink (tenant-scoped).

    IF-TE-EXT-IN-003. REQ-L2-TE-011.
    """
    with transaction.atomic():
        before = _manager.get(link_id=link_id) if _link_hook is not None else None
        _manager.delete(link_id=link_id)
        if before is not None:
            _notify_link_hook(
                [
                    {
                        "action": "deleted",
                        "link_type": before.link_type,
                        "source_id": before.source_id,
                        "target_id": before.target_id,
                    }
                ]
            )


def batch_create_trace_links(
    items: list[dict],
    created_by_id: uuid.UUID | None = None,
) -> list:
    """Atomically create multiple TraceLinks with Tarjan cycle check.

    IF-TE-EXT-IN-003. REQ-L2-TE-003.

    items: list of {source_id, target_id, link_type}

    Raises:
        CycleDetectedError: with cycle_path if a cycle is found at batch end.
        Any per-item validation error triggers full rollback.
    """
    with transaction.atomic():
        created = _manager.batch_create(items=items, created_by_id=created_by_id)
        _notify_link_hook(
            [
                {
                    "action": "created",
                    "link_type": link.link_type,
                    "source_id": link.source_id,
                    "target_id": link.target_id,
                }
                for link in created
            ],
            actor_id=created_by_id,
        )
        return created


def batch_delete_trace_links(link_ids: list[uuid.UUID]) -> int:
    """Atomically delete multiple TraceLinks.

    IF-TE-EXT-IN-003. REQ-L2-TE-003.
    Returns the count of deleted links.
    """
    with transaction.atomic():
        before = None
        if _link_hook is not None and link_ids:
            from persistence.models import TraceLink

            before = list(
                TraceLink.objects.filter(id__in=link_ids).values(
                    "link_type", "source_id", "target_id"
                )
            )
        deleted = _manager.batch_delete(link_ids=link_ids)
        if before:
            _notify_link_hook(
                [
                    {
                        "action": "deleted",
                        "link_type": row["link_type"],
                        "source_id": row["source_id"],
                        "target_id": row["target_id"],
                    }
                    for row in before
                ]
            )
        return deleted


# ---------------------------------------------------------------------------
# VCRM report (IF-TE-EXT-IN-002 variant)
# ---------------------------------------------------------------------------

def generate_vcrm(
    workspace_id: uuid.UUID,
    baseline_id: uuid.UUID | None = None,
    *,
    include_outdated: bool = False,
) -> VCRMMatrix:
    """Generate the VCRM matrix.

    REQ-L2-TE-013.
    REQ-104: served from the shared cache when a fresh entry exists; otherwise
    recomputed via live graph traversal and cached for
    ``TRACEABILITY_MATRIX_CACHE_TTL`` seconds. Entries are invalidated on any
    TraceLink mutation (see ``application.cache_invalidation``). #1977: the
    cache key varies by ``include_outdated`` so the two modes stay isolated.

    Args:
        workspace_id: Workspace to report on.
        baseline_id: Optional baseline snapshot.
        include_outdated: Defaults to ``False`` (parity with
            ``traceability.coverage``); ``True`` selects the legacy all-rows
            audit/compliance mode.
    """
    cache_key = traceability_matrix_cache_key(
        workspace_id, baseline_id, include_outdated=include_outdated
    )
    cached = cache.get(cache_key)
    if cached is not None:
        return cached

    matrix = _vcrm_gen.generate_vcrm(
        workspace_id=workspace_id,
        baseline_id=baseline_id,
        include_outdated=include_outdated,
    )
    cache.set(cache_key, matrix, TRACEABILITY_MATRIX_CACHE_TTL)
    return matrix


def export_vcrm_csv(
    workspace_id: uuid.UUID,
    baseline_id: uuid.UUID | None = None,
    *,
    include_outdated: bool = False,
) -> str:
    """Export the VCRM matrix as a CSV string.

    REQ-L2-TE-013: mandatory CSV export.
    #1977: ``include_outdated`` defaults to ``False`` (coverage parity);
    ``True`` restores the legacy all-rows audit/compliance mode.
    """
    return _vcrm_gen.export_vcrm_csv(
        workspace_id=workspace_id,
        baseline_id=baseline_id,
        include_outdated=include_outdated,
    )


def export_vcrm_pdf(
    workspace_id: uuid.UUID,
    baseline_id: uuid.UUID | None = None,
    *,
    include_outdated: bool = False,
) -> bytes:
    """Export the VCRM matrix as PDF.

    REQ-L2-TE-013 / REQ-L2-AS-016: delegates to pdf_report_generator.
    #1977: ``include_outdated`` defaults to ``False`` (coverage parity);
    ``True`` restores the legacy all-rows audit/compliance mode.
    """
    return _vcrm_gen.export_vcrm_pdf(
        workspace_id=workspace_id,
        baseline_id=baseline_id,
        include_outdated=include_outdated,
    )


def generate_pdf_report(
    workspace_id: uuid.UUID,
    layout: str = "requirement_document",
    ctx: object = None,
) -> bytes:
    """Generate a PDF report for a workspace.

    REQ-L2-AS-016: public facade for pdf_report_generator.
    """
    from traceability.pdf_report_generator import generate_pdf_report as _gen

    return _gen(workspace_id=workspace_id, layout=layout, ctx=ctx)


# ---------------------------------------------------------------------------
# Graph integrity (IF-TE-INT-003)
# ---------------------------------------------------------------------------

def validate_graph_integrity() -> dict:
    """Validate the full tenant graph for cycles.

    IF-TE-INT-003 (called by QueryEngine / system health checks).
    Returns {'valid': bool, 'cycle_path': str | None}.
    """
    return _manager.validate_graph_integrity()


__all__ = [
    # Query
    "query",
    "collect_trace_graph",
    # Coverage
    "coverage",
    "get_coverage_data",
    # TraceLink CRUD
    "create_trace_link",
    "get_trace_link",
    "list_trace_links",
    "update_trace_link",
    "delete_trace_link",
    "batch_create_trace_links",
    "batch_delete_trace_links",
    # VCRM
    "generate_vcrm",
    "export_vcrm_csv",
    "export_vcrm_pdf",
    # VCRM matrix cache (REQ-104)
    "traceability_matrix_cache_key",
    "TRACEABILITY_MATRIX_CACHE_TTL",
    # PDF Report
    "generate_pdf_report",
    # Integrity
    "validate_graph_integrity",
    # Exceptions (re-exported)
    "TraceLinkError",
    "InvalidLinkTypeError",
    "CrossTenantLinkError",
    "SourceNotFoundError",
    "TargetNotFoundError",
    "CycleDetectedError",
    "QueryTimeoutError",
    "PayloadTooLargeError",
    "InvalidFilterError",
    # Types (re-exported)
    "LinkType",
    "VALID_LINK_TYPES",
    "Direction",
    "NeighborResult",
    "TransitiveResult",
    "TraceGraphData",
    "CoverageReport",
    "CoverageData",
    "VCRMMatrix",
    "VCRMRow",
]
