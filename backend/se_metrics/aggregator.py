"""
ARCH-L1-015 SeMetrics — MetricsAggregator (COMP-SM-002).

leaf_id: COMP-SM-002
req_id: REQ-L1-031, REQ-L2-SM-001, REQ-L2-SM-008, REQ-L2-SM-011

Orchestrates the four external data-source queries (IF-L1-044..IF-L1-047)
and delegates metric calculation to the four specialized Calculator components
(COMP-SM-003..006) via internal interfaces IF-SM-INT-002..005.
Also delegates ThresholdEvaluator (COMP-SM-007) via IF-SM-INT-006.

External source interfaces:
    IF-L1-044: audit.services.query() — AuditLog for Volatility
    IF-L1-045: traceability.services.coverage() — TraceabilityEngine for Coverage
    IF-L1-046: WorkflowEngine via direct ORM query (find_incomplete_states)
    IF-L1-047: application.services.RiskService — ApplicationService for Risks

SE read-model discipline (REQ-L2-SM-008):
    All four external source accesses are READ-ONLY.
    No writes to Requirements, TraceLinks, WorkflowStates, or AuditLog.
    Only COMP-SM-008 (via IF-L1-048) is allowed to write (cache + threshold config).

Parallelism (REQ-L2-SM-011):
    Four external source queries run in parallel via concurrent.futures.ThreadPoolExecutor.
    On source failure, the corresponding metric returns a safe empty result.

Architecture:
    docs/se/L1/Gesamtsystem/L2/SeMetricsSystem/L2_SeMetricsSystem_Architecture.md
"""
from __future__ import annotations

import logging
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from audit.services import AuditQueryFilters
from audit.services import query as audit_query
from persistence.middleware import tenant_scoped
from persistence.tenancy import TenantContext
from se_metrics.calculators import (
    CoverageCalculator,
    RiskClassifier,
    ThresholdEvaluator,
    VerificationCoverageCalculator,
    VolatilityCalculator,
    WorkflowGapDetector,
)
from se_metrics.types import (
    CoverageResult,
    IncompleteState,
    MetricsResult,
    RiskResult,
    ThresholdConfig,
    VerificationCoverageResult,
    VolatileRequirement,
    VolatilityResult,
    WorkflowGapResult,
)
from traceability.services import coverage as traceability_coverage

logger = logging.getLogger(__name__)

# Default timeframe if none provided (REQ-L2-SM-002)
DEFAULT_TIMEFRAME_DAYS = 30
DEFAULT_TIMEFRAME = f"P{DEFAULT_TIMEFRAME_DAYS}D"

#: ``Requirement.verification_method`` values that count as verification
#: evidence without an explicit ``verifies`` link (#1267). Mirrors the set used
#: by the Extended approval gate in
#: ``workflow.precondition_rules.check_requirement_verification_evidence``.
_NON_TEST_VERIFICATION_METHODS = frozenset(
    {"analysis", "inspection", "demonstration"}
)

# Worker thread pool for parallel source queries (REQ-L2-SM-011)
_MAX_WORKERS = 4


def _parse_timeframe_days(timeframe: str) -> int:
    """Parse an ISO-8601 period string (e.g. 'P30D') to days.

    Supports: PnD (days only). Falls back to ``DEFAULT_TIMEFRAME_DAYS`` on
    parse failure. REQ-L2-SM-002: only PnD format is required by the spec.

    AUD-025: every fallback derives from the same constant as
    ``DEFAULT_TIMEFRAME``, so changing the default cannot drift from the
    parser's answer for "no timeframe".
    """
    if not timeframe or not timeframe.startswith("P"):
        return DEFAULT_TIMEFRAME_DAYS
    body = timeframe[1:]  # strip leading 'P'
    if body.endswith("D"):
        try:
            return int(body[:-1])
        except ValueError:
            return DEFAULT_TIMEFRAME_DAYS
    return DEFAULT_TIMEFRAME_DAYS


# ---------------------------------------------------------------------------
# External source adapters
# (each is called in its own thread — errors produce safe empty results)
#
# fix #405: each worker below runs on its own OS thread, which means it
# also gets its own DB connection (Django connections are thread-local).
# ``TenantContext.set_tenant`` alone only sets the Python-side thread-local
# used by TenantManager (COMP-PL-002) — it does NOT set the PostgreSQL
# session variable ``app.current_tenant`` that the RLS policies match on
# (COMP-PL-006). That variable is normally set once per *request* thread by
# ``persistence.middleware.set_request_tenant`` (called from the request
# middleware); worker threads spawned here never go through that middleware,
# so their connection had no RLS context and every tenant-scoped query
# silently returned zero rows (coverage always computed 0/0).
#
# AUD-017: every site now uses ``persistence.middleware.tenant_scoped``, the
# nesting-safe arm/restore pair, instead of hand-rolling
# ``set_request_tenant`` + teardown. On these fresh worker threads there is no
# previous context to restore, so its exit path is the same unconditional
# clear the old code performed; on the caller-thread helpers
# (``_resolve_requirement_titles``, ``_fetch_verification_coverage``) it
# restores the request's tenant instead of disarming it.
# ---------------------------------------------------------------------------


def _fetch_audit_entries(workspace_id: str, timeframe: str, tenant_id: UUID) -> list[Any]:
    """IF-L1-044: Query AuditLog for Requirement change events.

    Returns list of AuditEntry objects (or empty list on error).
    Tenant isolation (app-layer thread-local + Postgres RLS session
    variable, fix #405) is established for this worker thread's own
    connection via ``set_request_tenant``.

    Fix #572: ``AuditQueryFilters`` has no ``workspace_id`` concept — it only
    scopes by tenant (RLS) and ``entity_type``/``entity_id``. Because a
    tenant can have several workspaces, the unfiltered query returned every
    "Requirement update" audit entry for the whole *tenant*, so every
    workspace's volatility metric was computed from the same tenant-wide
    entry set (byte-identical ``volatility`` blocks across workspaces,
    leaking one workspace's requirement titles into another's dashboard).

    Review fix (F1): restricting to this workspace's Requirement ids used to
    happen by fetching a tenant-wide, timestamp-truncated page (up to 10000
    entries, newest first) and filtering it in Python *after* the fact. A
    tenant whose total "Requirement update" volume across *all* workspaces
    exceeds that 10000-entry budget for the period would silently under-count
    (in the worst case: zero) a given workspace's volatility, with no warning
    surfaced anywhere. ``AuditQueryFilters.entity_ids`` (additive to the
    existing single-id ``entity_id`` filter) pushes the workspace membership
    check down to the DB via ``entity_id__in``, so the 10000-entry budget
    applies *per workspace*, not once for the whole tenant, and no Python
    post-filter is needed.
    """
    with tenant_scoped(tenant_id):
        try:
            from persistence.models import Requirement

            # Fix #572: restrict to Requirement ids that live in this workspace
            # (Requirement has a direct `workspace` FK — no join through Artifact
            # needed). Requirement.objects is tenant-scoped via TenantManager, so
            # this also can't cross the tenant boundary set by tenant_scoped
            # above.
            workspace_requirement_ids = list(
                Requirement.objects.filter(
                    workspace_id=UUID(str(workspace_id))
                ).values_list("id", flat=True)
            )
            if not workspace_requirement_ids:
                return []

            days = _parse_timeframe_days(timeframe)
            cutoff = datetime.now(tz=UTC) - timedelta(days=days)
            filters = AuditQueryFilters(
                entity_type="Requirement",
                entity_ids=workspace_requirement_ids,
                timestamp_from=cutoff,
            )
            # Fetch up to 10000 entries (performance SLA: REQ-L2-SM-011) — this
            # budget now applies to *this workspace's* Requirements only (F1),
            # not the whole tenant.
            result = audit_query(filters=filters, page=1, page_size=200)
            entries = list(result.entries)

            # If more pages exist, fetch them (max 50 pages = 10000 entries)
            current_page = 1
            while len(result.entries) == 200 and current_page < 50:
                current_page += 1
                result = audit_query(filters=filters, page=current_page, page_size=200)
                entries.extend(result.entries)

            return entries
        except Exception:
            logger.warning(
                "MetricsAggregator: IF-L1-044 audit query failed for ws=%s",
                workspace_id,
                exc_info=True,
            )
            return []


def _fetch_coverage(workspace_id: str, tenant_id: UUID) -> Any:
    """IF-L1-045: Query TraceabilityEngine for traceability coverage.

    Returns CoverageReport or None on error. Tenant isolation (fix #405) is
    established for this worker thread's own connection via
    ``set_request_tenant``.
    """
    with tenant_scoped(tenant_id):
        try:
            return traceability_coverage(workspace_id=UUID(str(workspace_id)))
        except Exception:
            logger.warning(
                "MetricsAggregator: IF-L1-045 coverage query failed for ws=%s",
                workspace_id,
                exc_info=True,
            )
            return None


def _fetch_incomplete_states(workspace_id: str, tenant_id: UUID) -> list[IncompleteState]:
    """IF-L1-046: Query WorkflowEngine for items with incomplete state history.

    Implements find_incomplete_states(workspace_id) via direct ORM query on
    WorkflowItemState and WorkflowHistoryEntry.

    Logic: For each WorkflowItemState in the workspace, check if the item
    has visited all mandatory waypoint states in its WorkflowEngineDefinition.
    Terminal states (``is_outdated_equivalent`` or graph sinks with no outgoing
    transition) are destinations, not waypoints, and are excluded. Items that
    have never had a history entry for a mandatory waypoint are gaps.

    Returns list of IncompleteState or empty list on error/no definition.
    Tenant isolation (fix #405) is established for this worker thread's own
    connection via ``set_request_tenant``.
    """
    with tenant_scoped(tenant_id):
        try:
            from workflow.definition_store import get_state_meta
            from workflow.models import (
                WorkflowEngineDefinition,
                WorkflowHistoryEntry,
                WorkflowItemState,
            )

            ws_uuid = UUID(str(workspace_id))

            # Get all definitions for this workspace
            definitions = list(
                WorkflowEngineDefinition.unscoped.filter(workspace_id=ws_uuid)
            )
            if not definitions:
                return []

            # Build the set of mandatory *waypoint* states per item_type.
            #
            # EXT-005: the old implementation treated every declared state as
            # mandatory, which flagged a healthy ``approved`` item for never
            # having visited ``rejected`` — a terminal dead end it must never
            # enter. Terminal states are destinations, not waypoints, so they
            # are excluded here using the existing workflow vocabulary (no new
            # "mandatory" flag, no migration):
            #   * ``state_meta[state].is_outdated_equivalent`` marks preset dead
            #     ends (rejected / deprecated / wontfix / ...);
            #   * a state with no outgoing transition is a graph sink (approved /
            #     done / verified / ...).
            # Only states that have an outgoing transition and are not flagged as
            # outdated-equivalent remain mandatory.
            mandatory_states_by_type: dict[str, set[str]] = {}
            for defn in definitions:
                wf_json = defn.workflow_json or {}
                states = set(wf_json.get("states", []))
                outgoing = {
                    transition.get("from_state")
                    for transition in wf_json.get("transitions", [])
                    if isinstance(transition, dict) and transition.get("from_state")
                }
                mandatory_states_by_type[defn.item_type] = {
                    state
                    for state in states
                    if state in outgoing
                    and not get_state_meta(wf_json, str(state)).get(
                        "is_outdated_equivalent"
                    )
                }

            # Get all items in this workspace
            item_states = list(
                WorkflowItemState.unscoped.filter(workspace_id=ws_uuid).select_related(
                    "definition"
                )
            )
            if not item_states:
                return []

            # Get visited states per item (from WorkflowHistoryEntry)
            gaps: list[IncompleteState] = []
            for item_state in item_states:
                item_type = item_state.item_type
                mandatory = mandatory_states_by_type.get(item_type, set())
                if not mandatory:
                    continue

                # Collect all states this item has visited (from_state + to_state)
                history_entries = WorkflowHistoryEntry.unscoped.filter(
                    item_state=item_state
                ).values_list("from_state", "to_state")
                visited = set()
                for from_s, to_s in history_entries:
                    visited.add(from_s)
                    visited.add(to_s)
                # Also count the initial state from WorkflowItemState
                visited.add(item_state.current_state)

                # Detect missing mandatory states
                for state in mandatory:
                    if state not in visited:
                        gaps.append(
                            IncompleteState(
                                item_id=str(item_state.item_id),
                                item_type=item_type,
                                missing_state=state,
                            )
                        )

            return gaps

        except Exception:
            logger.warning(
                "MetricsAggregator: IF-L1-046 workflow gap query failed for ws=%s",
                workspace_id,
                exc_info=True,
            )
            return []


def _fetch_risks(workspace_id: str, tenant_id: UUID) -> list[Any]:
    """IF-L1-047: Query ApplicationService for all risks in this workspace.

    Uses RiskService.list_risks() to get all risks, then RiskClassifier
    filters out closed ones. We pass all severity levels to get a complete
    picture — RiskClassifier handles status filtering.

    Note: RiskService.query_risks_by_severity() requires one severity at a
    time. We use list_risks() instead to get all risks in one call, which
    is more efficient for the aggregation use case.

    Returns list of Risk ORM objects or empty list on error. Tenant
    isolation (fix #405) is established for this worker thread's own
    connection via ``set_request_tenant``.
    """
    with tenant_scoped(tenant_id):
        try:
            from application.services import RiskService

            # Create a minimal AuthContext for read-only access. SeMetrics is a
            # read-only system; it reads risks without modifying them. The
            # RiskService._set_tenant_context() will be called internally. We
            # construct a minimal context that satisfies the interface.
            #
            # fix #406: AuthContext is a frozen dataclass with a *required*
            # ``auth_method`` field (see auth_tenancy/context.py) — omitting it
            # raised a TypeError on every call. That TypeError was swallowed by
            # the broad `except Exception` below, so `_fetch_risks` silently
            # returned `[]` on every single invocation, and the dashboard
            # rendered "0 open risks / green" regardless of the real risk data.
            # BEARER_TOKEN mirrors the pattern used by other internal/system
            # callers that construct a synthetic AuthContext outside an actual
            # HTTP request (see migrate_se_docs.py).
            from auth_tenancy.context import AuthContext, AuthMethod

            ctx = AuthContext(
                user_id=UUID("00000000-0000-0000-0000-000000000000"),
                tenant_id=tenant_id,
                active_roles=("viewer",),
                auth_method=AuthMethod.BEARER_TOKEN,
            )

            svc = RiskService()
            # H-139: list_risks() returns a *lazy* QuerySet. Returning it as-is
            # deferred evaluation to RiskClassifier on the caller's thread --
            # after ``tenant_scoped`` had already restored the outer context --
            # so the tenant filter/RLS GUC active at SQL time was no longer
            # this worker's tenant. Materialise inside the scope instead.
            return list(svc.list_risks(workspace_id=UUID(str(workspace_id)), ctx=ctx))

        except Exception:
            logger.warning(
                "MetricsAggregator: IF-L1-047 risk query failed for ws=%s",
                workspace_id,
                exc_info=True,
            )
            return []


def _resolve_requirement_titles(
    volatile_requirements: list[VolatileRequirement], tenant_id: UUID
) -> None:
    """Resolve human-readable titles for VolatilityCalculator's top10 entries.

    Runs after VolatilityCalculator (COMP-SM-003), which deliberately stays
    audit-log-only (no DB access, easy to unit-test in isolation). Title
    resolution needs a Requirement lookup, so it belongs in MetricsAggregator
    (COMP-SM-002) alongside the other DB-touching source adapters in this
    module, not in the calculator.

    Bulk-loads all titles in a single query for up to 10 ids (no N+1) via
    the tenant-scoped ``Requirement.objects`` manager, so RLS
    (REQ-L3-PL002-002) applies — a requirement id belonging to another
    tenant can never leak its title here, it just falls through to the
    fallback below like any other unresolved id.

    Mutates ``volatile_requirements`` in place (dataclass instances),
    filling in ``.title``. Falls back to the first 8 characters of
    ``requirement_id`` when a requirement no longer exists (AuditLog
    entries outlive hard-deletes), has an empty title, or title resolution
    fails outright — so the caller never renders an empty row.

    The tenant is armed with :func:`persistence.middleware.tenant_scoped`
    (thread-local context *and* PostgreSQL ``app.current_tenant``), so this also
    works for a direct caller outside the request middleware; the previous
    state is restored on exit, including on the two early-return paths. This
    function runs on the caller's thread, so the restore (not a blind clear) is
    what keeps the caller's own isolation intact.

    Args:
        volatile_requirements: top10_volatile entries from VolatilityResult.
        tenant_id: Active tenant, used to scope the Requirement lookup.
    """
    with tenant_scoped(tenant_id):
        if not volatile_requirements:
            return

        id_by_uuid: dict[UUID, VolatileRequirement] = {}
        for vr in volatile_requirements:
            try:
                id_by_uuid[UUID(str(vr.requirement_id))] = vr
            except (ValueError, TypeError):
                # Not a parseable UUID (e.g. legacy/test data) — fallback applies.
                vr.title = vr.requirement_id[:8]

        if not id_by_uuid:
            return

        try:
            from persistence.models import Requirement  # lazy import

            titles: dict[UUID, str] = dict(
                Requirement.objects.filter(id__in=id_by_uuid.keys()).values_list(
                    "id", "title"
                )
            )
        except Exception:
            logger.warning(
                "MetricsAggregator: requirement title resolution failed, "
                "falling back to short ids",
                exc_info=True,
            )
            titles = {}

        for req_uuid, vr in id_by_uuid.items():
            title = titles.get(req_uuid)
            vr.title = title if title else vr.requirement_id[:8]


def _compute_verification_coverage(
    *, total: int, covered: int, uncovered_ids: list[str]
) -> VerificationCoverageResult:
    """Percent + rounding for the verification-coverage metric (#1267)."""
    return VerificationCoverageCalculator().calculate(
        total=total, covered=covered, uncovered_ids=uncovered_ids
    )


def _fetch_verification_coverage(
    workspace_id: str, tenant_id: UUID
) -> VerificationCoverageResult:
    """#1267: share of active Requirements with verification evidence.

    A Requirement counts as covered when it carries an incoming ``verifies``
    trace link (TestCase = source, Requirement = target) or declares a
    non-test ``verification_method``. Soft-deleted (``outdated``) Requirements
    are excluded from both numerator and denominator — they are not active.

    Runs on the calling thread (unlike the four ``_fetch_*`` source adapters):
    it reuses the request thread's tenant context but re-arms both that context
    and the RLS session variable defensively via
    :func:`persistence.middleware.tenant_scoped`, so a direct call outside the
    middleware cannot read across tenants. Never raises for a lookup failure —
    the metric degrades to an empty result (REQ-L2-SM-008).
    """
    with tenant_scoped(tenant_id):
        try:
            from persistence.models import Requirement, TraceLink
            from traceability.types import LinkType
            from workflow.state_reader import OUTDATED_STATUS

            ws_uuid = UUID(str(workspace_id))
            rows = list(
                Requirement.objects.filter(workspace_id=ws_uuid)
                .exclude(artifact__lifecycle_status=OUTDATED_STATUS)
                .values_list("id", "artifact_id", "verification_method")
            )
            if not rows:
                return VerificationCoverageResult()

            linked_target_ids = set(
                TraceLink.objects.filter(
                    link_type=LinkType.VERIFIES.value,
                    target_id__in=[artifact_id for _id, artifact_id, _m in rows],
                ).values_list("target_id", flat=True)
            )

            covered = 0
            uncovered_ids: list[str] = []
            for requirement_id, artifact_id, method in rows:
                normalized = (method or "").strip().lower()
                if (
                    artifact_id in linked_target_ids
                    or normalized in _NON_TEST_VERIFICATION_METHODS
                ):
                    covered += 1
                else:
                    uncovered_ids.append(str(requirement_id))

            return _compute_verification_coverage(
                total=len(rows), covered=covered, uncovered_ids=uncovered_ids
            )
        except Exception:
            logger.warning(
                "MetricsAggregator: verification-coverage query failed for ws=%s",
                workspace_id,
                exc_info=True,
            )
            return VerificationCoverageResult()


# ---------------------------------------------------------------------------
# MetricsAggregator — COMP-SM-002
# ---------------------------------------------------------------------------


class MetricsAggregator:
    """COMP-SM-002 — Metrics Aggregation Orchestrator.

    Coordinates the four external source queries (IF-L1-044..047) in parallel,
    delegates calculations to Calculator components (COMP-SM-003..006), and
    evaluates thresholds via ThresholdEvaluator (COMP-SM-007).

    leaf_id: COMP-SM-002
    req_id: REQ-L2-SM-001, REQ-L2-SM-008, REQ-L2-SM-011
    """

    def __init__(self) -> None:
        self._volatility_calc = VolatilityCalculator()
        self._coverage_calc = CoverageCalculator()
        self._gap_detector = WorkflowGapDetector()
        self._risk_classifier = RiskClassifier()
        self._threshold_eval = ThresholdEvaluator()

    def compute(
        self,
        workspace_id: str,
        timeframe: str | None = None,
        scope_filter: list[str] | None = None,
        threshold_config: ThresholdConfig | None = None,
    ) -> MetricsResult:
        """Compute the full MetricsResult for a workspace.

        IF-SM-INT-001 / IF-SM-INT-009 contract.

        Runs four external source queries in parallel (REQ-L2-SM-011).
        Each failed source produces a safe empty result (no HTTP 5xx).
        Threshold evaluation runs after all four metrics are assembled.

        Args:
            workspace_id: Workspace UUID string.
            timeframe: ISO-8601 period string (e.g. "P30D"). Default: P30D.
            scope_filter: Optional list of artifact types to filter.
                          (Reserved for future use — not applied in v1.)
            threshold_config: Pre-loaded ThresholdConfig from COMP-SM-008.
                              If None, no threshold warnings are generated.

        Returns:
            Complete MetricsResult with all four metric categories and warnings.
        """
        effective_timeframe = timeframe or DEFAULT_TIMEFRAME
        computed_at = datetime.now(tz=UTC)

        # Parallel data fetch from four external sources (REQ-L2-SM-011)
        audit_entries: list[Any] = []
        coverage_data: Any = None
        incomplete_states: list[IncompleteState] = []
        risk_artifacts: list[Any] = []

        # Get the current tenant to pass to workers
        tenant_id = TenantContext.get_tenant()

        with ThreadPoolExecutor(max_workers=_MAX_WORKERS) as executor:
            future_audit = executor.submit(_fetch_audit_entries, workspace_id, effective_timeframe, tenant_id)
            future_coverage = executor.submit(_fetch_coverage, workspace_id, tenant_id)
            future_gaps = executor.submit(_fetch_incomplete_states, workspace_id, tenant_id)
            future_risks = executor.submit(_fetch_risks, workspace_id, tenant_id)

            for future in as_completed(
                [future_audit, future_coverage, future_gaps, future_risks]
            ):
                if future is future_audit:
                    audit_entries = future.result()
                elif future is future_coverage:
                    coverage_data = future.result()
                elif future is future_gaps:
                    incomplete_states = future.result()
                elif future is future_risks:
                    risk_artifacts = future.result()

        # #1267: verification coverage is derived from the Requirement rows on
        # the calling thread (see _fetch_verification_coverage). It runs
        # before the volatility calculation because its ``total`` -- the
        # workspace's active Requirement population -- is also the
        # denominator of avg_changes_per_req (H-140): audit entries alone
        # only know the changed subset and would inflate the average.
        verification_coverage: VerificationCoverageResult = (
            _fetch_verification_coverage(workspace_id, tenant_id)
        )

        # Delegate to Calculator components (IF-SM-INT-002..005)
        volatility: VolatilityResult = self._volatility_calc.calculate(
            audit_entries=audit_entries,
            timeframe=effective_timeframe,
            workspace_requirement_count=verification_coverage.total,
        )
        _resolve_requirement_titles(volatility.top10_volatile, tenant_id)

        coverage: CoverageResult = self._coverage_calc.calculate(
            coverage_data=coverage_data,
        )

        gaps: WorkflowGapResult = self._gap_detector.detect(
            incomplete_states=incomplete_states,
        )

        risks: RiskResult = self._risk_classifier.classify(
            risk_artifacts=risk_artifacts,
        )

        # Assemble partial result for threshold evaluation
        result = MetricsResult(
            workspace_id=workspace_id,
            computed_at=computed_at,
            timeframe=effective_timeframe,
            volatility=volatility,
            traceability_coverage=coverage,
            workflow_gaps=gaps,
            open_risks=risks,
            verification_coverage=verification_coverage,
            warnings=[],
        )

        # Evaluate thresholds (IF-SM-INT-006)
        warnings = self._threshold_eval.evaluate(
            metrics_result=result,
            workspace_id=workspace_id,
            threshold_config=threshold_config,
        )
        result.warnings = warnings

        return result


__all__ = [
    "DEFAULT_TIMEFRAME",
    "DEFAULT_TIMEFRAME_DAYS",
    "MetricsAggregator",
    "_parse_timeframe_days",
]
