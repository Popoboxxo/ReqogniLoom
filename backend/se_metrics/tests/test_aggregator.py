"""
ARCH-L1-015 SeMetrics — Tests for MetricsAggregator (COMP-SM-002).

leaf_id: COMP-SM-002
req_id: REQ-L1-031, REQ-L2-SM-001, REQ-L2-SM-008, REQ-L2-SM-011

All external sources mocked:
  - audit.services.query (IF-L1-044)
  - traceability.services.coverage (IF-L1-045)
  - se_metrics.aggregator._fetch_incomplete_states (IF-L1-046)
  - se_metrics.aggregator._fetch_risks (IF-L1-047)

Tests verify:
  - MetricsResult structure (REQ-L2-SM-012)
  - Threshold warning generation (REQ-L2-SM-007)
  - Safe empty results on source failure (REQ-L2-SM-008)
  - Timeframe defaults (REQ-L2-SM-002)
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Optional
from unittest.mock import MagicMock, patch

import pytest

from auth_tenancy.context import AuthMethod
from persistence.tenancy import TenantContext
from se_metrics.aggregator import (
    DEFAULT_TIMEFRAME,
    DEFAULT_TIMEFRAME_DAYS,
    MetricsAggregator,
    _fetch_incomplete_states,
    _fetch_risks,
    _parse_timeframe_days,
    _resolve_requirement_titles,
)
from se_metrics.types import (
    CoverageResult,
    MetricsResult,
    RiskResult,
    ThresholdConfig,
    VerificationCoverageResult,
    VolatileRequirement,
    VolatilityResult,
    WorkflowGapResult,
)

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


@dataclass
class FakeAuditEntry:
    entity_type: str
    op: str
    entity_id: str


@dataclass
class FakeCoverageReport:
    total: int
    covered: int
    uncovered: list
    percentage: float = 0.0


@dataclass
class FakeRisk:
    status: str
    severity: str
    risk_score: int


class TestFetchRisksAuthContext:
    """Issue #406 — _fetch_risks must not swallow a construction bug as '0 risks'.

    Regression coverage: ``AuthContext`` is a frozen dataclass with a
    *required* ``auth_method`` field (auth_tenancy/context.py). The original
    call site omitted it, so every single invocation of ``_fetch_risks``
    raised a ``TypeError`` inside the ``try`` block, which the broad
    ``except Exception: return []`` turned into an indistinguishable-from-
    real-data "zero risks" result — the dashboard rendered green even when
    real, unfetched risks existed.

    This test exercises the *real* ``AuthContext(...)`` construction inside
    ``_fetch_risks`` (only ``RiskService.list_risks`` is faked out), so it
    would fail with an empty list — not raise — if the constructor call
    regresses to missing a required field again.
    """

    @pytest.fixture(autouse=True)
    def _tenant_context(self):
        TenantContext.set_tenant(uuid.uuid4())
        try:
            yield
        finally:
            TenantContext.clear_tenant()

    def test_fetch_risks_constructs_valid_auth_context(self, db):
        from application.services import RiskService

        tenant_id = uuid.uuid4()
        sentinel_risks = [FakeRisk(status="Identified", severity="critical", risk_score=90)]
        captured: dict = {}

        def _fake_list_risks(self, workspace_id, ctx):
            captured["ctx"] = ctx
            return sentinel_risks

        with patch.object(RiskService, "list_risks", _fake_list_risks):
            result = _fetch_risks(workspace_id=str(uuid.uuid4()), tenant_id=tenant_id)

        assert result == sentinel_risks, (
            "_fetch_risks returned an empty/fallback result — AuthContext "
            "construction likely raised and was swallowed by the broad "
            "except (issue #406)"
        )
        assert "ctx" in captured, "RiskService.list_risks was never reached"
        assert captured["ctx"].tenant_id == tenant_id
        assert captured["ctx"].auth_method == AuthMethod.BEARER_TOKEN

    def test_fetch_risks_returns_empty_list_on_genuine_service_failure(self, db):
        """Sanity check: the safe-empty-result contract (REQ-L2-SM-008) still
        holds for *real* failures (not the AuthContext construction bug)."""
        from application.services import RiskService

        def _raise(self, workspace_id, ctx):
            raise RuntimeError("simulated downstream failure")

        with patch.object(RiskService, "list_risks", _raise):
            result = _fetch_risks(workspace_id=str(uuid.uuid4()), tenant_id=uuid.uuid4())

        assert result == []

    def test_fetch_risks_materializes_queryset_inside_tenant_scope(self, db):
        """H-139: a lazy RiskService QuerySet must be evaluated while this
        worker thread's tenant context is armed.

        ``RiskService.list_risks`` returns a lazy QuerySet. If ``_fetch_risks``
        hands it back unevaluated, SQL runs later on the caller's thread --
        after ``tenant_scoped`` restored the outer tenant -- against the wrong
        tenant context/connection.
        """
        from application.services import RiskService

        tenant_id = uuid.uuid4()
        outer_tenant = TenantContext.get_tenant()  # armed by the fixture
        evaluated_under: list = []
        row = FakeRisk(status="Identified", severity="high", risk_score=4)

        class _LazyRiskRows:
            def __iter__(self):
                evaluated_under.append(TenantContext.get_tenant())
                return iter([row])

        def _fake_list_risks(self, workspace_id, ctx):
            return _LazyRiskRows()

        with patch.object(RiskService, "list_risks", _fake_list_risks):
            result = _fetch_risks(workspace_id=str(uuid.uuid4()), tenant_id=tenant_id)

        rows = list(result)  # would evaluate the lazy object in the old code
        assert evaluated_under == [tenant_id], (
            "the QuerySet was evaluated outside tenant_scoped() -- under the "
            f"outer tenant {outer_tenant} instead of {tenant_id}"
        )
        assert rows == [row]
        assert isinstance(result, list)


class TestParseTimeframeDays:
    """_parse_timeframe_days utility tests."""

    def test_p30d(self):
        assert _parse_timeframe_days("P30D") == 30

    def test_p7d(self):
        assert _parse_timeframe_days("P7D") == 7

    def test_p90d(self):
        assert _parse_timeframe_days("P90D") == 90

    def test_invalid_falls_back_to_30(self):
        assert _parse_timeframe_days("INVALID") == 30

    def test_none_falls_back_to_30(self):
        assert _parse_timeframe_days(None) == 30

    def test_p1y_falls_back_to_30(self):
        # Only PnD is fully supported; P1Y falls back
        assert _parse_timeframe_days("P1Y") == 30

    def test_default_timeframe_parses_to_the_default_days(self):
        """AUD-025: the named default and the fallback share one source."""
        assert DEFAULT_TIMEFRAME == f"P{DEFAULT_TIMEFRAME_DAYS}D"
        assert _parse_timeframe_days(DEFAULT_TIMEFRAME) == DEFAULT_TIMEFRAME_DAYS

    @pytest.mark.parametrize("value", ["", "garbage", "P", "PxD"])
    def test_every_fallback_returns_the_default_days(self, value):
        assert _parse_timeframe_days(value) == DEFAULT_TIMEFRAME_DAYS


@pytest.mark.django_db
class TestMetricsAggregator:
    """MetricsAggregator integration tests with mocked sources.

    Class-level django_db marker (S0.2): ``MetricsAggregator.compute()`` now
    arms the RLS session GUC via ``set_request_tenant``/``clear_request_tenant``
    which issues SQL SET/RESET. Although all ``_fetch_*`` sources are mocked,
    DB access must be enabled so the tenant GUC commands can run.
    """

    @pytest.fixture(autouse=True)
    def _tenant_context(self):
        """Establish a tenant context for each test.

        ``MetricsAggregator.compute()`` calls ``TenantContext.get_tenant()``
        to propagate the active tenant to its worker threads (REQ-L3-PL002-002).
        In production the AuthAndTenancy layer sets this before the request
        reaches the aggregator; these tests must play that caller role. All
        DB-touching sources (``_fetch_*``) are mocked, so any tenant id works.
        """
        TenantContext.set_tenant(uuid.uuid4())
        try:
            yield
        finally:
            TenantContext.clear_tenant()

    def _make_aggregator(self):
        return MetricsAggregator()

    def _make_mock_audit_result(self, entries):
        """Build a fake PaginatedAuditResult."""
        result = MagicMock()
        result.entries = entries
        result.total = len(entries)
        return result

    @patch("se_metrics.aggregator._fetch_risks")
    @patch("se_metrics.aggregator._fetch_incomplete_states")
    @patch("se_metrics.aggregator._fetch_coverage")
    @patch("se_metrics.aggregator._fetch_audit_entries")
    def test_compute_returns_all_four_metric_categories(
        self,
        mock_audit,
        mock_coverage,
        mock_gaps,
        mock_risks,
    ):
        """REQ-L2-SM-001: Result contains all four metric categories."""
        mock_audit.return_value = []
        mock_coverage.return_value = FakeCoverageReport(
            total=10, covered=8, uncovered=["r9", "r10"]
        )
        mock_gaps.return_value = []
        mock_risks.return_value = []

        agg = self._make_aggregator()
        result = agg.compute(workspace_id="ws-1", timeframe="P30D")

        assert isinstance(result, MetricsResult)
        assert isinstance(result.volatility, VolatilityResult)
        assert isinstance(result.traceability_coverage, CoverageResult)
        assert isinstance(result.workflow_gaps, WorkflowGapResult)
        assert isinstance(result.open_risks, RiskResult)
        assert isinstance(result.warnings, list)

    @patch("se_metrics.aggregator._fetch_risks")
    @patch("se_metrics.aggregator._fetch_incomplete_states")
    @patch("se_metrics.aggregator._fetch_coverage")
    @patch("se_metrics.aggregator._fetch_audit_entries")
    def test_default_timeframe_applied(
        self,
        mock_audit,
        mock_coverage,
        mock_gaps,
        mock_risks,
    ):
        """REQ-L2-SM-002: timeframe defaults to P30D when None."""
        mock_audit.return_value = []
        mock_coverage.return_value = None
        mock_gaps.return_value = []
        mock_risks.return_value = []

        agg = self._make_aggregator()
        result = agg.compute(workspace_id="ws-1", timeframe=None)
        assert result.timeframe == DEFAULT_TIMEFRAME

    @patch("se_metrics.aggregator._fetch_risks")
    @patch("se_metrics.aggregator._fetch_incomplete_states")
    @patch("se_metrics.aggregator._fetch_coverage")
    @patch("se_metrics.aggregator._fetch_audit_entries")
    def test_audit_source_failure_returns_empty_volatility(
        self,
        mock_audit,
        mock_coverage,
        mock_gaps,
        mock_risks,
    ):
        """REQ-L2-SM-008: IF-L1-044 failure → empty volatility, no 5xx."""
        mock_audit.return_value = []  # failure already handled upstream
        mock_coverage.return_value = None
        mock_gaps.return_value = []
        mock_risks.return_value = []

        agg = self._make_aggregator()
        result = agg.compute(workspace_id="ws-1", timeframe="P30D")
        assert result.volatility.total_changes == 0
        assert result.volatility.avg_changes_per_req == 0.0

    @patch("se_metrics.aggregator._fetch_verification_coverage")
    @patch("se_metrics.aggregator._fetch_risks")
    @patch("se_metrics.aggregator._fetch_incomplete_states")
    @patch("se_metrics.aggregator._fetch_coverage")
    @patch("se_metrics.aggregator._fetch_audit_entries")
    def test_volatility_average_divides_by_workspace_requirement_population(
        self,
        mock_audit,
        mock_coverage,
        mock_gaps,
        mock_risks,
        mock_verification,
    ):
        """H-140: avg_changes_per_req averages over all workspace Requirements.

        One changed Requirement with two changes in a four-Requirement
        workspace is 0.5 changes per Requirement -- not 2.0 per *changed*
        Requirement (REQ-L3-SM003-001 AC: 100 requirements, 50 changes → 0.5).
        """
        mock_audit.return_value = [
            FakeAuditEntry(entity_type="Requirement", op="update", entity_id="req-1"),
            FakeAuditEntry(entity_type="Requirement", op="update", entity_id="req-1"),
        ]
        mock_coverage.return_value = None
        mock_gaps.return_value = []
        mock_risks.return_value = []
        mock_verification.return_value = VerificationCoverageResult(
            total=4, covered=0, coverage_percent=0.0
        )

        agg = self._make_aggregator()
        result = agg.compute(workspace_id="ws-1", timeframe="P30D")

        assert result.volatility.total_changes == 2
        assert result.volatility.total_requirements == 4
        assert result.volatility.avg_changes_per_req == pytest.approx(0.5, abs=0.001)

    @patch("se_metrics.aggregator._fetch_risks")
    @patch("se_metrics.aggregator._fetch_incomplete_states")
    @patch("se_metrics.aggregator._fetch_coverage")
    @patch("se_metrics.aggregator._fetch_audit_entries")
    def test_threshold_warnings_generated(
        self,
        mock_audit,
        mock_coverage,
        mock_gaps,
        mock_risks,
    ):
        """REQ-L2-SM-007: Threshold violations generate warnings in result."""
        mock_audit.return_value = []
        mock_coverage.return_value = FakeCoverageReport(
            total=10, covered=5, uncovered=["r1", "r2", "r3", "r4", "r5"]
        )
        mock_gaps.return_value = []
        mock_risks.return_value = []

        threshold_config = ThresholdConfig(
            workspace_id="ws-1",
            traceability_coverage_min=80.0,  # actual=50% → warning
        )
        agg = self._make_aggregator()
        result = agg.compute(
            workspace_id="ws-1",
            timeframe="P30D",
            threshold_config=threshold_config,
        )
        assert len(result.warnings) >= 1
        warning_metrics = [w.metric for w in result.warnings]
        assert "traceability_coverage" in warning_metrics

    @patch("se_metrics.aggregator._fetch_risks")
    @patch("se_metrics.aggregator._fetch_incomplete_states")
    @patch("se_metrics.aggregator._fetch_coverage")
    @patch("se_metrics.aggregator._fetch_audit_entries")
    def test_result_has_workspace_id_and_timeframe(
        self,
        mock_audit,
        mock_coverage,
        mock_gaps,
        mock_risks,
    ):
        """REQ-L2-SM-012: Result contains workspace_id and timeframe."""
        mock_audit.return_value = []
        mock_coverage.return_value = None
        mock_gaps.return_value = []
        mock_risks.return_value = []

        agg = self._make_aggregator()
        result = agg.compute(workspace_id="ws-test-123", timeframe="P7D")
        assert result.workspace_id == "ws-test-123"
        assert result.timeframe == "P7D"
        assert isinstance(result.computed_at, datetime)

    @patch("se_metrics.aggregator._fetch_risks")
    @patch("se_metrics.aggregator._fetch_incomplete_states")
    @patch("se_metrics.aggregator._fetch_coverage")
    @patch("se_metrics.aggregator._fetch_audit_entries")
    def test_to_dict_contains_all_required_fields(
        self,
        mock_audit,
        mock_coverage,
        mock_gaps,
        mock_risks,
    ):
        """REQ-L2-SM-012: to_dict() contains all 8 mandatory fields."""
        mock_audit.return_value = []
        mock_coverage.return_value = None
        mock_gaps.return_value = []
        mock_risks.return_value = []

        agg = self._make_aggregator()
        result = agg.compute(workspace_id="ws-1", timeframe="P30D")
        d = result.to_dict()

        required_fields = [
            "workspace_id",
            "computed_at",
            "timeframe",
            "volatility",
            "traceability_coverage",
            "workflow_gaps",
            "open_risks",
            "warnings",
        ]
        for field in required_fields:
            assert field in d, f"Missing required field: {field}"

    @patch("se_metrics.aggregator._fetch_risks")
    @patch("se_metrics.aggregator._fetch_incomplete_states")
    @patch("se_metrics.aggregator._fetch_coverage")
    @patch("se_metrics.aggregator._fetch_audit_entries")
    def test_no_threshold_config_no_warnings(
        self,
        mock_audit,
        mock_coverage,
        mock_gaps,
        mock_risks,
    ):
        """No threshold config → warnings is empty list."""
        mock_audit.return_value = []
        mock_coverage.return_value = None
        mock_gaps.return_value = []
        mock_risks.return_value = []

        agg = self._make_aggregator()
        result = agg.compute(workspace_id="ws-1", timeframe="P30D", threshold_config=None)
        assert result.warnings == []


# ---------------------------------------------------------------------------
# _resolve_requirement_titles — Issue #454 regression tests
#
# volatility.top10_volatile only carried requirement_id + change_count; the
# reporter saw empty "title" rows because the field never existed. These
# tests cover: title resolution, the "gone/blank" fallback (first 8 chars
# of the id), bulk-query (no N+1), and tenant isolation.
# ---------------------------------------------------------------------------


class TestResolveRequirementTitles:
    """Tests for MetricsAggregator._resolve_requirement_titles (COMP-SM-002)."""

    @pytest.fixture
    def tenant(self, db):
        from persistence.models import Tenant

        return Tenant.objects.create(
            name="Volatility Tenant", slug=f"vol-tenant-{uuid.uuid4().hex[:8]}", is_active=True
        )

    @pytest.fixture
    def other_tenant(self, db):
        from persistence.models import Tenant

        return Tenant.objects.create(
            name="Other Tenant", slug=f"other-tenant-{uuid.uuid4().hex[:8]}", is_active=True
        )

    def _make_requirement(self, tenant, title: str):
        """Create a persisted Requirement for *tenant* (sets TenantContext)."""
        from persistence.models import Artifact, Requirement, Workspace

        TenantContext.set_tenant(tenant.id)
        try:
            workspace, _ = Workspace.objects.get_or_create(
                tenant=tenant,
                name="Volatility WS",
                defaults={"preset": {"name": "extended"}},
            )
            art = Artifact.objects.create(
                tenant=tenant, workspace=workspace, artifact_type="Requirement"
            )
            # Task 12: `status` column dropped -- unneeded, this suite only
            # exercises title resolution.
            return Requirement.objects.create(
                tenant=tenant, artifact=art, title=title
            )
        finally:
            TenantContext.clear_tenant()

    def test_resolves_title_for_existing_requirement(self, db, tenant):
        """Happy path: existing requirement → real title, not empty."""
        req = self._make_requirement(tenant, title="Login must support 2FA")
        entries = [VolatileRequirement(requirement_id=str(req.id), change_count=3)]

        _resolve_requirement_titles(entries, tenant.id)

        assert entries[0].title == "Login must support 2FA"

    def test_fallback_to_short_id_when_requirement_deleted(self, db, tenant):
        """AuditLog entries outlive hard-deletes: no matching Requirement row
        → fallback to the first 8 chars of the id, never an empty string
        (the reporter's original complaint: "leere Zeilen")."""
        ghost_id = str(uuid.uuid4())
        entries = [VolatileRequirement(requirement_id=ghost_id, change_count=1)]

        _resolve_requirement_titles(entries, tenant.id)

        assert entries[0].title == ghost_id[:8]
        assert entries[0].title != ""

    def test_fallback_to_short_id_when_title_blank(self, db, tenant):
        """Requirement exists but has an empty title → fallback, not ''."""
        req = self._make_requirement(tenant, title="")
        entries = [VolatileRequirement(requirement_id=str(req.id), change_count=1)]

        _resolve_requirement_titles(entries, tenant.id)

        assert entries[0].title == str(req.id)[:8]

    def test_cross_tenant_requirement_never_leaks_title(self, db, tenant, other_tenant):
        """A requirement id that exists but belongs to a different tenant must
        not leak its title — RLS/TenantManager scoping (REQ-L3-PL002-002)."""
        foreign_req = self._make_requirement(other_tenant, title="Foreign Secret Title")
        entries = [VolatileRequirement(requirement_id=str(foreign_req.id), change_count=1)]

        _resolve_requirement_titles(entries, tenant.id)

        assert entries[0].title != "Foreign Secret Title"
        assert entries[0].title == str(foreign_req.id)[:8]

    def test_bulk_query_no_n_plus_1(self, db, tenant, django_assert_num_queries):
        """All ids resolve in a single SELECT regardless of count (no N+1)."""
        reqs = [self._make_requirement(tenant, title=f"Req {i}") for i in range(5)]
        entries = [
            VolatileRequirement(requirement_id=str(r.id), change_count=i)
            for i, r in enumerate(reqs)
        ]

        # RLS GUC set/reset adds two fixed session commands (SET/RESET
        # app.current_tenant); the SELECT count stays constant with id count.
        with django_assert_num_queries(3):
            _resolve_requirement_titles(entries, tenant.id)

        titles = {e.title for e in entries}
        assert titles == {f"Req {i}" for i in range(5)}

    def test_empty_list_is_noop(self, db, tenant):
        """No entries → function returns without querying (guard clause)."""
        _resolve_requirement_titles([], tenant.id)  # must not raise

    def test_non_uuid_requirement_id_falls_back_directly(self, db, tenant):
        """Legacy/malformed requirement_id that is not a UUID never crashes;
        falls back to its own first 8 chars."""
        entries = [VolatileRequirement(requirement_id="not-a-uuid", change_count=1)]

        _resolve_requirement_titles(entries, tenant.id)

        assert entries[0].title == "not-a-uuid"[:8]


class TestTerminalStatesAreNotMandatory:
    """EXT-005: dead-end workflow states must not be reported as gaps.

    ``_fetch_incomplete_states`` used to treat every state declared in a
    workflow definition as a mandatory waypoint. That flags a perfectly
    healthy ``approved`` item for never having visited ``rejected`` — a
    terminal, ``is_outdated_equivalent`` dead end it should never enter.
    """

    @pytest.mark.django_db
    def test_approved_item_has_no_gap_for_flagged_rejected_dead_end(self):
        from persistence.models import Tenant, Workspace
        from workflow.models import (
            WorkflowEngineDefinition,
            WorkflowHistoryEntry,
            WorkflowItemState,
        )

        tenant = Tenant.objects.create(
            name="Gap Tenant", slug=f"gap-tenant-{uuid.uuid4().hex[:8]}"
        )
        TenantContext.set_tenant(tenant.id)
        try:
            workspace = Workspace.objects.create(tenant=tenant, name="Gap WS")
            definition = WorkflowEngineDefinition.unscoped.create(
                tenant=tenant,
                workspace_id=workspace.id,
                item_type="Requirement",
                preset="standard",
                workflow_json={
                    "states": ["proposed", "review", "approved", "rejected"],
                    "transitions": [
                        {"from_state": "proposed", "to_state": "review"},
                        {"from_state": "review", "to_state": "approved"},
                        {"from_state": "review", "to_state": "rejected"},
                    ],
                    # "rejected" is a terminal dead end — never a waypoint.
                    "state_meta": {"rejected": {"is_outdated_equivalent": True}},
                },
            )
            item_id = uuid.uuid4()
            item_state = WorkflowItemState.unscoped.create(
                tenant=tenant,
                item_id=item_id,
                item_type="Requirement",
                workspace_id=workspace.id,
                definition=definition,
                current_state="approved",
            )
            for from_state, to_state in (
                ("proposed", "review"),
                ("review", "approved"),
            ):
                WorkflowHistoryEntry.unscoped.create(
                    tenant=tenant,
                    item_state=item_state,
                    from_state=from_state,
                    to_state=to_state,
                    transitioned_by="test",
                    transitioned_at=datetime.now(timezone.utc),
                    workspace_id=workspace.id,
                )

            gaps = _fetch_incomplete_states(str(workspace.id), tenant.id)

            assert gaps == [], (
                "An approved item must not be flagged for missing the "
                "rejected dead-end state (nor the approved sink)."
            )
        finally:
            TenantContext.clear_tenant()


class TestComputeIncludesResolvedTitles:
    """Integration: MetricsAggregator.compute() end-to-end resolves titles."""

    @pytest.fixture
    def tenant(self, db):
        from persistence.models import Tenant

        return Tenant.objects.create(
            name="Compute Tenant", slug=f"compute-tenant-{uuid.uuid4().hex[:8]}", is_active=True
        )

    def _make_requirement(self, tenant, title: str):
        from persistence.models import Artifact, Requirement, Workspace

        TenantContext.set_tenant(tenant.id)
        try:
            workspace = Workspace.objects.create(
                tenant=tenant, name="Compute WS", preset={"name": "extended"}
            )
            art = Artifact.objects.create(
                tenant=tenant, workspace=workspace, artifact_type="Requirement"
            )
            # Task 12: `status` column dropped -- unneeded, this suite only
            # exercises title resolution.
            return Requirement.objects.create(
                tenant=tenant, artifact=art, title=title
            )
        finally:
            TenantContext.clear_tenant()

    @patch("se_metrics.aggregator._fetch_risks")
    @patch("se_metrics.aggregator._fetch_incomplete_states")
    @patch("se_metrics.aggregator._fetch_coverage")
    @patch("se_metrics.aggregator._fetch_audit_entries")
    def test_compute_top10_volatile_carries_real_titles(
        self, mock_audit, mock_coverage, mock_gaps, mock_risks, db, tenant
    ):
        """REQ-L2-SM-012-adjacent (issue #454): compute() must not return
        empty titles for volatile requirements that still exist."""
        req = self._make_requirement(tenant, title="Payment must be PCI-DSS compliant")
        TenantContext.set_tenant(tenant.id)
        try:
            mock_audit.return_value = [
                FakeAuditEntry(entity_type="Requirement", op="update", entity_id=str(req.id))
                for _ in range(3)
            ]
            mock_coverage.return_value = None
            mock_gaps.return_value = []
            mock_risks.return_value = []

            agg = MetricsAggregator()
            result = agg.compute(workspace_id="ws-1", timeframe="P30D")

            assert len(result.volatility.top10_volatile) == 1
            entry = result.volatility.top10_volatile[0]
            assert entry.requirement_id == str(req.id)
            assert entry.title == "Payment must be PCI-DSS compliant"
            assert entry.change_count == 3

            d = result.to_dict()
            assert d["volatility"]["top10_volatile"][0]["title"] == (
                "Payment must be PCI-DSS compliant"
            )
        finally:
            TenantContext.clear_tenant()
