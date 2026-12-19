"""
COMP-TE-003 CoverageCalculator — Coverage report tests.

Covers:
  REQ-L2-TE-006: Coverage calculation (verifies links → TestCase)
  REQ-L2-TE-007: Filtered coverage by artifact_type and link_type
  REQ-L2-TE-011: Tenant isolation for coverage queries
"""
from __future__ import annotations

import uuid

import pytest

from traceability.coverage_calculator import CoverageCalculator
from traceability.exceptions import BaselineCoverageNotSupportedError, InvalidFilterError
from traceability.tests.conftest import (
    active_tenant,
    make_artifact,
    make_requirement,
    make_test_case,
    make_trace_link,
)

pytestmark = pytest.mark.django_db


@pytest.fixture
def calc() -> CoverageCalculator:
    return CoverageCalculator()


# ---------------------------------------------------------------------------
# REQ-L2-TE-006: Coverage calculation
# ---------------------------------------------------------------------------

class TestCoverageCalculation:
    """REQ-L2-TE-006: Test coverage report computation."""

    def test_coverage_7_of_10(self, calc, tenant_a, workspace_a):
        """10 Requirements, 7 with verifies links → 70.0%."""
        with active_tenant(tenant_a):
            req_arts = []
            for i in range(10):
                art, _ = make_requirement(tenant_a, workspace_a, f"Req-{i}")
                req_arts.append(art)

            tc_art, _ = make_test_case(tenant_a, workspace_a, "TC-1")

            # Link first 7 requirements to the test case.
            # SE convention: TestCase is source, Requirement is target.
            for i in range(7):
                make_trace_link(tc_art, req_arts[i], tenant_a, "verifies")

            report = calc.coverage(workspace_a.id)

        assert report.total == 10
        assert report.covered == 7
        assert len(report.uncovered) == 3
        assert report.percentage == 70.0

    def test_coverage_empty_workspace(self, calc, tenant_a, workspace_a):
        """Empty workspace → {total:0, covered:0, uncovered:[], percentage:0.0}."""
        with active_tenant(tenant_a):
            report = calc.coverage(workspace_a.id)

        assert report.total == 0
        assert report.covered == 0
        assert report.uncovered == []
        assert report.percentage == 0.0

    def test_coverage_zero_percent(self, calc, tenant_a, workspace_a):
        """Requirements with no verifies links → 0%."""
        with active_tenant(tenant_a):
            for i in range(5):
                make_requirement(tenant_a, workspace_a, f"Req-{i}")

            report = calc.coverage(workspace_a.id)

        assert report.total == 5
        assert report.covered == 0
        assert report.percentage == 0.0
        assert len(report.uncovered) == 5

    def test_coverage_100_percent(self, calc, tenant_a, workspace_a):
        """All requirements covered → 100.0%."""
        with active_tenant(tenant_a):
            req_arts = []
            for i in range(3):
                art, _ = make_requirement(tenant_a, workspace_a, f"Req-{i}")
                req_arts.append(art)

            tc_art, _ = make_test_case(tenant_a, workspace_a, "TC-1")
            for art in req_arts:
                make_trace_link(tc_art, art, tenant_a, "verifies")

            report = calc.coverage(workspace_a.id)

        assert report.covered == 3
        assert report.percentage == 100.0
        assert report.uncovered == []

    def test_typless_test_case_with_legacy_subtype_tag_still_counts(
        self, calc, tenant_a, workspace_a
    ):
        """#953: a `verifies` link counts, whatever the test case's type says.

        Reported from QA: a requirement was shown as "kein Test" although a
        `verifies` link existed. The test case had been created through the UI
        with `test_type = NULL`, and legacy rows additionally carry their type
        as the deprecated `"TestCase:<Type>"` artifact_type tag. Neither may
        influence coverage — the link is what counts.
        """
        with active_tenant(tenant_a):
            art_req, req = make_requirement(tenant_a, workspace_a, "R-typless")
            tc_art, tc = make_test_case(tenant_a, workspace_a, "TC-typless")
            tc.test_type = None
            tc.save(update_fields=["test_type"])
            # Pre-#816 row shape: the type lives in the artifact_type tag.
            tc_art.artifact_type = "TestCase:unit"
            tc_art.save(update_fields=["artifact_type"])
            make_trace_link(tc_art, art_req, tenant_a, "verifies")

            report = calc.coverage(workspace_a.id)
            data = calc.get_coverage_data(workspace_a.id)

        assert report.total == 1
        assert report.covered == 1
        assert report.percentage == 100.0
        assert report.uncovered == []

        # The VCRM path applies the same TestCase-type filter and must list it.
        entry = next(e for e in data.entries if e.requirement_id == str(req.id))
        assert [tc_row["id"] for tc_row in entry.test_cases] == [str(tc_art.id)]

    def test_percentage_one_decimal_place(self, calc, tenant_a, workspace_a):
        """Percentage is rounded to 1 decimal place (ADR-L3-TE3-02)."""
        with active_tenant(tenant_a):
            # 1 of 3 = 33.3...%
            req_arts = []
            for i in range(3):
                art, _ = make_requirement(tenant_a, workspace_a, f"Req-{i}")
                req_arts.append(art)

            tc_art, _ = make_test_case(tenant_a, workspace_a, "TC-1")
            make_trace_link(tc_art, req_arts[0], tenant_a, "verifies")

            report = calc.coverage(workspace_a.id)

        assert report.percentage == 33.3

    def test_non_testcase_source_does_not_count_as_coverage(
        self, calc, tenant_a, workspace_a
    ):
        """GH-396: a `verifies` link whose SOURCE is not a TestCase (e.g. an
        ADR) must not be counted as verification coverage, even though the
        raw TraceLink row matches on link_type/target_id alone."""
        with active_tenant(tenant_a):
            art_req, req = make_requirement(tenant_a, workspace_a, "R-A")
            art_adr = make_artifact(tenant_a, workspace_a, "adr")
            # An ADR incorrectly linked as `verifies` -> Requirement.
            make_trace_link(art_adr, art_req, tenant_a, "verifies")

            report = calc.coverage(workspace_a.id)

        assert report.total == 1
        assert report.covered == 0
        assert report.uncovered == [str(req.id)]
        assert report.percentage == 0.0

    def test_non_testcase_source_excluded_even_with_include_outdated(
        self, calc, tenant_a, workspace_a
    ):
        """GH-396: the TestCase-source-type restriction applies regardless
        of the include_outdated flag (unlike the GH-484 outdated-exclusion,
        which is conditional)."""
        with active_tenant(tenant_a):
            art_req, _ = make_requirement(tenant_a, workspace_a, "R-A")
            art_adr = make_artifact(tenant_a, workspace_a, "adr")
            make_trace_link(art_adr, art_req, tenant_a, "verifies")

            report = calc.coverage(workspace_a.id, include_outdated=True)

        assert report.covered == 0
        assert report.percentage == 0.0

    def test_to_dict_serializable(self, calc, tenant_a, workspace_a):
        """CoverageReport.to_dict() returns correct structure."""
        with active_tenant(tenant_a):
            art, _ = make_requirement(tenant_a, workspace_a, "R1")
            tc_art, _ = make_test_case(tenant_a, workspace_a, "TC-1")
            make_trace_link(tc_art, art, tenant_a, "verifies")

            report = calc.coverage(workspace_a.id)

        d = report.to_dict()
        assert d["total"] == 1
        assert d["covered"] == 1
        assert d["percentage"] == 100.0
        assert isinstance(d["uncovered"], list)


# ---------------------------------------------------------------------------
# REQ-L2-TE-007: Filtered coverage
# ---------------------------------------------------------------------------

class TestFilteredCoverage:
    """REQ-L2-TE-007: Optional artifact_type and link_type filtering."""

    def test_invalid_artifact_type_raises(self, calc, tenant_a, workspace_a):
        """REQ-L2-TE-007: Invalid artifact_type raises InvalidFilterError."""
        with active_tenant(tenant_a):
            with pytest.raises(InvalidFilterError):
                calc.coverage(workspace_a.id, artifact_type="invalid-type")

    def test_custom_link_type_filter(self, calc, tenant_a, workspace_a):
        """REQ-L2-TE-007: Filtering by link_type='references' only counts those links."""
        with active_tenant(tenant_a):
            art_req, _ = make_requirement(tenant_a, workspace_a, "R-A")
            art_arch = make_artifact(tenant_a, workspace_a, "architecture_element")
            # _get_covered_artifact_ids matches on target_id regardless of the
            # link type's real allowed_pairs (raw SQL, no catalog check) — the
            # requirement artifact must be the link TARGET to count as covered.
            make_trace_link(art_arch, art_req, tenant_a, "references")

            # No verifies links → standard coverage is 0
            standard = calc.coverage(workspace_a.id)
            # With references filter → covered = 1
            filtered = calc.coverage(workspace_a.id, link_type="references")

        assert standard.covered == 0
        assert filtered.covered == 1

    def test_artifact_type_filter_selects_the_coverage_target(
        self, calc, tenant_a, workspace_a
    ):
        """#2518 H-194: artifact_type narrows the report instead of being ignored.

        REQ-L2-TE-007 AC:
        ``coverage(workspace_id, artifact_type='ArchitectureElement',
        link_type='satisfies')`` must return a report over the architecture
        elements, not the (unfiltered) Requirement report.
        """
        from persistence.models import ArchitectureElement

        with active_tenant(tenant_a):
            art_req, _ = make_requirement(tenant_a, workspace_a, "R-A")
            arch_art = make_artifact(tenant_a, workspace_a, "architecture_element")
            ArchitectureElement.objects.create(
                tenant=tenant_a, artifact=arch_art, title="A-1"
            )
            # Requirement --satisfies--> ArchitectureElement
            make_trace_link(art_req, arch_art, tenant_a, "satisfies")

            default = calc.coverage(workspace_a.id)
            filtered = calc.coverage(
                workspace_a.id,
                artifact_type="ArchitectureElement",
                link_type="satisfies",
            )
            legacy_alias = calc.coverage(
                workspace_a.id,
                artifact_type="architecture_element",
                link_type="satisfies",
            )

        # Without the filter, the Requirement is the denominator and the
        # satisfies link is not a verifies link -> nothing covered.
        assert default.total == 1
        assert default.covered == 0
        # With the filter, ArchitectureElements are the denominator and the
        # single satisfies link covers the only element.
        assert filtered.total == 1
        assert filtered.covered == 1
        assert filtered.percentage == 100.0
        # The legacy snake_case spelling resolves to the same target type.
        assert legacy_alias.total == 1
        assert legacy_alias.covered == 1


# ---------------------------------------------------------------------------
# REQ-L2-TE-011: Tenant isolation for coverage
# ---------------------------------------------------------------------------

class TestCoverageIsolation:
    """REQ-L2-TE-011: Coverage report only includes own-tenant links."""

    def test_tenant_isolation_in_coverage(
        self, calc, tenant_a, workspace_a, tenant_b, workspace_b_tenant_b
    ):
        """Tenant-B's coverage report excludes Tenant-A's links."""
        with active_tenant(tenant_a):
            art_req, _ = make_requirement(tenant_a, workspace_a, "R-A")
            tc_art, _ = make_test_case(tenant_a, workspace_a, "TC-A")
            make_trace_link(tc_art, art_req, tenant_a, "verifies")

        # Tenant-B has no requirements
        with active_tenant(tenant_b):
            from persistence.models import Workspace
            ws_b = Workspace.objects.create(tenant=tenant_b, name="ws-cov-b")
            report = calc.coverage(ws_b.id)

        assert report.total == 0


# ---------------------------------------------------------------------------
# get_coverage_data (IF-TE-INT-004)
# ---------------------------------------------------------------------------

class TestGetCoverageData:
    """IF-TE-INT-004: per-requirement test-case data for VCRM."""

    def test_returns_entries_for_all_requirements(
        self, calc, tenant_a, workspace_a
    ):
        """get_coverage_data returns one entry per requirement."""
        with active_tenant(tenant_a):
            for i in range(3):
                make_requirement(tenant_a, workspace_a, f"Req-{i}")

            data = calc.get_coverage_data(workspace_a.id)

        assert len(data.entries) == 3

    def test_requirement_with_verifies_link_has_test_case(
        self, calc, tenant_a, workspace_a
    ):
        """Requirement with verifies link has test_cases populated."""
        with active_tenant(tenant_a):
            art_req, req = make_requirement(tenant_a, workspace_a, "R-1")
            tc_art, tc = make_test_case(tenant_a, workspace_a, "TC-1")
            make_trace_link(tc_art, art_req, tenant_a, "verifies")

            data = calc.get_coverage_data(workspace_a.id)

        entry = next(e for e in data.entries if e.requirement_id == str(req.id))
        assert len(entry.test_cases) == 1
        assert entry.test_cases[0]["id"] == str(tc_art.id)
        # #1978: distinct id spaces — ``id`` is the Artifact id used by the
        # trace graph; ``test_case_id`` is the entity id the VCRM must export.
        assert entry.test_cases[0]["test_case_id"] == str(tc.id)
        assert entry.test_cases[0]["test_case_id"] != entry.test_cases[0]["id"]

    def test_empty_workspace_returns_empty_entries(
        self, calc, tenant_a, workspace_a
    ):
        """Empty workspace → CoverageData with empty entries list."""
        with active_tenant(tenant_a):
            data = calc.get_coverage_data(workspace_a.id)

        assert data.entries == []

    def test_non_testcase_source_not_listed_as_test_case(
        self, calc, tenant_a, workspace_a
    ):
        """GH-396: a `verifies` link whose SOURCE is not a TestCase (e.g. an
        ADR) must not show up in the VCRM's test_cases list either — this
        was already the intended behaviour of the VCRM path, this test just
        pins it down explicitly."""
        with active_tenant(tenant_a):
            art_req, req = make_requirement(tenant_a, workspace_a, "R-1")
            art_adr = make_artifact(tenant_a, workspace_a, "adr")
            make_trace_link(art_adr, art_req, tenant_a, "verifies")

            data = calc.get_coverage_data(workspace_a.id)
            data_incl_outdated = calc.get_coverage_data(
                workspace_a.id, include_outdated=True
            )

        entry = next(e for e in data.entries if e.requirement_id == str(req.id))
        assert entry.test_cases == []

        entry_incl = next(
            e for e in data_incl_outdated.entries if e.requirement_id == str(req.id)
        )
        assert entry_incl.test_cases == []

    def test_test_case_without_run_defaults_to_not_run(
        self, calc, tenant_a, workspace_a
    ):
        """K4: a TestCase with no recorded run reports 'Not Run'."""
        with active_tenant(tenant_a):
            art_req, req = make_requirement(tenant_a, workspace_a, "R-1")
            tc_art, tc = make_test_case(tenant_a, workspace_a, "TC-1")
            make_trace_link(tc_art, art_req, tenant_a, "verifies")

            data = calc.get_coverage_data(workspace_a.id)

        entry = next(e for e in data.entries if e.requirement_id == str(req.id))
        assert entry.test_cases[0]["result"] == "Not Run"

    def test_test_case_result_reflects_latest_testrun_status(
        self, calc, tenant_a, workspace_a
    ):
        """K4: get_coverage_data wires the latest TestRunResult into the VCRM."""
        from datetime import timedelta

        from django.utils import timezone

        from persistence.models import TestRun, TestRunResult

        with active_tenant(tenant_a):
            art_req, req = make_requirement(tenant_a, workspace_a, "R-1")
            tc_art, tc = make_test_case(tenant_a, workspace_a, "TC-1")
            make_trace_link(tc_art, art_req, tenant_a, "verifies")

            run = TestRun.objects.create(
                tenant=tenant_a, workspace=workspace_a, name="Run-1"
            )
            # Older failed result ...
            TestRunResult.objects.create(
                tenant=tenant_a,
                test_run=run,
                test_case=tc,
                test_case_title="TC-1",
                status="failed",
                executed_at=timezone.now() - timedelta(hours=1),
            )
            # ... superseded by a newer passed result.
            TestRunResult.objects.create(
                tenant=tenant_a,
                test_run=run,
                test_case=tc,
                test_case_title="TC-1",
                status="passed",
                executed_at=timezone.now(),
            )

            data = calc.get_coverage_data(workspace_a.id)

        entry = next(e for e in data.entries if e.requirement_id == str(req.id))
        assert entry.test_cases[0]["result"] == "Passed"

    # -----------------------------------------------------------------------
    # PERF-010: DB-side latest TestRunResult selection (unbounded load fix)
    # -----------------------------------------------------------------------

    def test_latest_testrun_status_uses_single_window_query(
        self, calc, tenant_a, workspace_a
    ):
        """The top-1-per-TestCase selection happens in SQL, not Python.

        Pre-fix the method issued one query but loaded *every* run result into
        memory before keeping the first row per test case. The fixed query
        must carry ROW_NUMBER() (or DISTINCT ON) so the database returns only
        the latest row per partition.
        """
        from datetime import timedelta

        from django.db import connection
        from django.test.utils import CaptureQueriesContext
        from django.utils import timezone

        from persistence.models import TestRun, TestRunResult

        with active_tenant(tenant_a):
            tc_art, tc = make_test_case(tenant_a, workspace_a, "TC-window")
            run = TestRun.objects.create(
                tenant=tenant_a, workspace=workspace_a, name="run-window"
            )
            now = timezone.now()
            for offset, status in (
                (3, "failed"), (2, "passed"), (1, "blocked")
            ):
                TestRunResult.objects.create(
                    tenant=tenant_a, test_run=run, test_case=tc,
                    test_case_title="TC-window", status=status,
                    executed_at=now - timedelta(hours=offset),
                )

            tc_art_ids = {str(tc_art.id)}
            with CaptureQueriesContext(connection) as ctx:
                result = calc._latest_testrun_status(tc_art_ids)

        run_queries = [
            q["sql"] for q in ctx.captured_queries if "pl_test_run_result" in q["sql"]
        ]
        assert len(run_queries) == 1, (
            f"expected exactly one TestRunResult query, got {len(run_queries)}"
        )
        sql_upper = run_queries[0].upper()
        assert "ROW_NUMBER()" in sql_upper or "DISTINCT ON" in sql_upper, (
            "latest-run selection must be pushed into the query:\n" + run_queries[0]
        )
        assert result == {str(tc_art.id): "Blocked"}

    def test_latest_testrun_status_matches_reference_including_nulls_and_ties(
        self, calc, tenant_a, workspace_a
    ):
        """Functional equivalence with the old Python-side selection.

        Covers: NULL executed_at (ranks last), executed_at DESC ordering, and
        the ``-id`` UUID tie-break when executed_at values are equal.
        """
        from datetime import timedelta

        from django.db.models import F
        from django.utils import timezone

        from persistence.models import TestRun, TestRunResult

        with active_tenant(tenant_a):
            tc_art_a, tc_a = make_test_case(tenant_a, workspace_a, "TC-A")
            tc_art_b, tc_b = make_test_case(tenant_a, workspace_a, "TC-B")
            run = TestRun.objects.create(
                tenant=tenant_a, workspace=workspace_a, name="run-equivalence"
            )

            # TC-A: older passed, newer failed, plus a never-executed blocked.
            TestRunResult.objects.create(
                tenant=tenant_a, test_run=run, test_case=tc_a,
                test_case_title="TC-A", status="passed",
                executed_at=timezone.now() - timedelta(hours=2),
            )
            newer = TestRunResult.objects.create(
                tenant=tenant_a, test_run=run, test_case=tc_a,
                test_case_title="TC-A", status="failed",
                executed_at=timezone.now(),
            )
            TestRunResult.objects.create(
                tenant=tenant_a, test_run=run, test_case=tc_a,
                test_case_title="TC-A", status="blocked", executed_at=None,
            )

            # TC-B: two rows with identical executed_at -> higher UUID wins.
            low = TestRunResult(id=uuid.UUID(int=1), tenant=tenant_a, test_run=run,
                                test_case=tc_b, test_case_title="TC-B",
                                status="passed", executed_at=newer.executed_at)
            high = TestRunResult(id=uuid.UUID(int=2), tenant=tenant_a, test_run=run,
                                 test_case=tc_b, test_case_title="TC-B",
                                 status="failed", executed_at=newer.executed_at)
            low.save()
            high.save()

            tc_art_ids = {str(tc_art_a.id), str(tc_art_b.id)}

            # Independent oracle: the original Python-side algorithm.
            labels = dict(TestRunResult._meta.get_field("status").choices)
            reference: dict[str, str] = {}
            old_rows = (
                TestRunResult.objects.filter(test_case__artifact_id__in=tc_art_ids)
                .order_by("test_case__artifact_id", F("executed_at").desc(nulls_last=True), "-id")
                .values("test_case__artifact_id", "status")
            )
            for row in old_rows:
                key = str(row["test_case__artifact_id"])
                if key in reference:
                    continue
                reference[key] = labels.get(row["status"], "Not Run")

            actual = calc._latest_testrun_status(tc_art_ids)

        assert actual == reference
        assert actual[str(tc_art_a.id)] == "Failed"  # newest executed_at wins
        assert actual[str(tc_art_b.id)] == "Failed"  # higher UUID wins the tie

    def test_latest_testrun_status_empty_input(self, calc):
        """An empty id set returns an empty map without hitting the DB."""
        assert calc._latest_testrun_status(set()) == {}

    def test_get_coverage_data_excludes_outdated_requirements_when_requested(
        self, calc, tenant_a, workspace_a
    ):
        """``include_outdated=False`` (default) excludes outdated Requirements
        from ``entries``; ``include_outdated=True`` includes them again.

        Task 12: the `status` column is dropped -- "outdated" can now only
        be represented by a real WorkflowItemState row, seeded directly here
        (via workflow.services.outdate, the same real path
        RequirementService.delete_requirement uses) to avoid pulling in the
        full workflow-transition machinery for this test.
        """
        from workflow.services import create_default_workflow, outdate

        class _SystemCtx:
            user_id = "system:test-coverage-calculator"

        with active_tenant(tenant_a):
            _, kept_req = make_requirement(tenant_a, workspace_a, "Kept")
            _, outdated_req = make_requirement(tenant_a, workspace_a, "Outdated")
            create_default_workflow(
                workspace_id=workspace_a.id,
                preset="standard",
                item_type="Requirement",
                tenant_id=tenant_a.id,
            )
            outdate(
                item_id=outdated_req.id,
                item_type="Requirement",
                workspace_id=workspace_a.id,
                ctx=_SystemCtx(),
                reason="test: mark outdated",
            )

            data_default = calc.get_coverage_data(workspace_a.id)
            data_incl = calc.get_coverage_data(workspace_a.id, include_outdated=True)

        assert not any(
            e.requirement_id == str(outdated_req.id) for e in data_default.entries
        )
        assert any(e.requirement_id == str(kept_req.id) for e in data_default.entries)

        assert any(
            e.requirement_id == str(outdated_req.id) for e in data_incl.entries
        )
        assert any(e.requirement_id == str(kept_req.id) for e in data_incl.entries)

    def test_get_coverage_data_excludes_outdated_test_cases_from_entry(
        self, calc, tenant_a, workspace_a
    ):
        """A verifying TestCase that is outdated must not appear in
        ``entry.test_cases`` unless ``include_outdated=True`` is passed.

        Task 12: the `status` column is dropped -- "outdated" can now only
        be represented by a real WorkflowItemState row (via
        workflow.services.outdate).
        """
        from workflow.services import create_default_workflow, outdate

        class _SystemCtx:
            user_id = "system:test-coverage-calculator"

        with active_tenant(tenant_a):
            art_req, req = make_requirement(tenant_a, workspace_a, "R-1")
            active_tc_art, _ = make_test_case(tenant_a, workspace_a, "TC-Active")
            outdated_tc_art, outdated_tc = make_test_case(
                tenant_a, workspace_a, "TC-Outdated"
            )
            create_default_workflow(
                workspace_id=workspace_a.id,
                preset="testcase_default",
                item_type="TestCase",
                tenant_id=tenant_a.id,
            )
            outdate(
                item_id=outdated_tc.id,
                item_type="TestCase",
                workspace_id=workspace_a.id,
                ctx=_SystemCtx(),
                reason="test: mark outdated",
            )

            make_trace_link(active_tc_art, art_req, tenant_a, "verifies")
            make_trace_link(outdated_tc_art, art_req, tenant_a, "verifies")

            data_default = calc.get_coverage_data(workspace_a.id)
            data_incl = calc.get_coverage_data(workspace_a.id, include_outdated=True)

        entry_default = next(
            e for e in data_default.entries if e.requirement_id == str(req.id)
        )
        default_tc_ids = {tc["id"] for tc in entry_default.test_cases}
        assert str(active_tc_art.id) in default_tc_ids
        assert str(outdated_tc_art.id) not in default_tc_ids

        entry_incl = next(
            e for e in data_incl.entries if e.requirement_id == str(req.id)
        )
        incl_tc_ids = {tc["id"] for tc in entry_incl.test_cases}
        assert str(active_tc_art.id) in incl_tc_ids
        assert str(outdated_tc_art.id) in incl_tc_ids


# ---------------------------------------------------------------------------
# GH-397: baseline_id must not be silently ignored
# ---------------------------------------------------------------------------

class TestBaselineIdIsNotSilentlyIgnored:
    """Regression tests for GH-397.

    Before the fix, ``get_coverage_data(workspace_id, baseline_id=...)``
    accepted a ``baseline_id`` and silently discarded it, always computing
    coverage against live data — the API pretended a baseline-snapshot
    comparison had happened but always returned live data instead. The fix
    rejects the parameter explicitly instead of a partial implementation
    (see ``BaselineCoverageNotSupportedError`` docstring for the reasoning).
    """

    def test_baseline_id_is_rejected_explicitly(self, calc, tenant_a, workspace_a):
        """A non-None baseline_id must raise, never silently fall back to live data."""
        with active_tenant(tenant_a):
            with pytest.raises(BaselineCoverageNotSupportedError) as exc_info:
                calc.get_coverage_data(workspace_a.id, baseline_id=uuid.uuid4())

        assert "baseline" in str(exc_info.value).lower()

    def test_baseline_id_rejection_happens_before_any_live_computation(
        self, calc, tenant_a, workspace_a
    ):
        """The old bug: a baseline_id query silently returned live coverage data.

        This test reproduces the exact scenario that made GH-397 dangerous: a
        workspace with live, non-trivial coverage data. Pre-fix, calling
        ``get_coverage_data`` with a (nonexistent, never validated) baseline_id
        would happily return that live data as if it were a baseline snapshot.
        Post-fix it must raise instead of returning any CoverageData at all —
        proving the live-data path was never silently taken.
        """
        with active_tenant(tenant_a):
            art_req, req = make_requirement(tenant_a, workspace_a, "Req-1")
            tc_art, _ = make_test_case(tenant_a, workspace_a, "TC-1")
            make_trace_link(tc_art, art_req, tenant_a, "verifies")

            # Sanity check: live coverage is non-trivial (this is the data a
            # fail-open implementation would have silently returned).
            live_data = calc.get_coverage_data(workspace_a.id)
            assert len(live_data.entries) == 1
            assert live_data.entries[0].test_cases

            with pytest.raises(BaselineCoverageNotSupportedError):
                calc.get_coverage_data(workspace_a.id, baseline_id=uuid.uuid4())

    def test_baseline_id_none_is_unaffected(self, calc, tenant_a, workspace_a):
        """Explicit baseline_id=None must keep working exactly as before (live data)."""
        with active_tenant(tenant_a):
            make_requirement(tenant_a, workspace_a, "Req-1")

            data = calc.get_coverage_data(workspace_a.id, baseline_id=None)

        assert len(data.entries) == 1
