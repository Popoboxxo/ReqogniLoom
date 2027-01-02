"""S2.1/S2.2/S2.8 — ``ChangeRequestImpactContextService`` DTO contract.

Spec 2026-11-28 §4.7 / plan slice S2: the approver read must deliver the whole
picture in ONE call and must bound it (200 affected items, 25/100 findings
paging, 3 chains per finding). Before any analysis run exists the endpoint stays
usable with an explicit placeholder (plan S2.7) instead of an empty payload.

These tests use real rows (no mocked ORM): the projection, the caps and the
statistics are exactly what a reader gets.
"""
from __future__ import annotations

import uuid
from decimal import Decimal

import pytest
from django.utils import timezone

from application.change_impact_engine import ChangeImpactEngine
from application.change_request_impact_context_service import (
    CONTRACT_VERSION,
    DEFAULT_FINDINGS_PAGE_SIZE,
    MAX_AFFECTED_ITEMS,
    MAX_CHAINS_PER_FINDING,
    MAX_FINDINGS_PAGE_SIZE,
    WARNING_CODES,
    ChangeRequestImpactContextService,
)
from application.tests._change_impact_engine_helpers import (
    add_affected_item,
    engine_env,
    make_artifact,
    make_link,
)
from auth_tenancy.context import AuthContext, AuthMethod
from auth_tenancy.models import ROLE_VIEWER, UserRole
from persistence.models import (
    Artifact,
    ArtifactVersion,
    ChangeImpactChain,
    ChangeImpactFinding,
    ChangeImpactRun,
    ChangeRequest,
    ChangeRequestAffectedItem,
    Requirement,
    Tenant,
    User,
    Workspace,
)
from persistence.tenancy import TenantContext
from persistence.tests.factories import make_requirement

pytestmark = pytest.mark.django_db(transaction=True)


# ---------------------------------------------------------------------------
# Fixtures / helpers
# ---------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _clear_tenant():
    yield
    TenantContext.clear_tenant()


@pytest.fixture
def tenant() -> Tenant:
    return Tenant.objects.create(
        name="impact-ctx", slug=f"impact-ctx-{uuid.uuid4().hex[:8]}"
    )


@pytest.fixture
def workspace(tenant: Tenant) -> Workspace:
    TenantContext.set_tenant(tenant.id)
    try:
        return Workspace.objects.create(
            tenant=tenant, name="Impact WS", preset={"name": "standard"}
        )
    finally:
        TenantContext.clear_tenant()


@pytest.fixture
def user(tenant: Tenant) -> User:
    return User.objects.create(
        username=f"impact-{uuid.uuid4().hex[:8]}",
        email=f"impact-{uuid.uuid4().hex[:8]}@t.test",
        tenant=tenant,
    )


@pytest.fixture
def ctx(user: User, tenant: Tenant, workspace: Workspace) -> AuthContext:
    TenantContext.set_tenant(tenant.id)
    try:
        UserRole.objects.create(
            tenant=tenant, user=user, workspace=workspace, role=ROLE_VIEWER
        )
    finally:
        TenantContext.clear_tenant()
    return AuthContext(
        user_id=user.id,
        tenant_id=tenant.id,
        active_roles=(ROLE_VIEWER,),
        auth_method=AuthMethod.BEARER_TOKEN,
        workspace_id=workspace.id,
        scope="write",
    )


def _requirement(tenant: Tenant, workspace: Workspace, title: str, uid: str) -> Requirement:
    TenantContext.set_tenant(tenant.id)
    try:
        artifact = Artifact.objects.create(
            tenant=tenant, workspace=workspace, artifact_type="Requirement"
        )
        return Requirement.objects.create(
            tenant=tenant,
            artifact=artifact,
            workspace=workspace,
            title=title,
            uid=uid,
        )
    finally:
        TenantContext.clear_tenant()


def _change_request(tenant: Tenant, workspace: Workspace, title: str) -> ChangeRequest:
    TenantContext.set_tenant(tenant.id)
    try:
        return ChangeRequest.objects.create(
            tenant=tenant,
            workspace_id=workspace.id,
            title=title,
            change_reason="because",
        )
    finally:
        TenantContext.clear_tenant()


def _attach(
    tenant: Tenant,
    cr: ChangeRequest,
    requirement: Requirement,
    *,
    change_action: str = "modify",
):
    TenantContext.set_tenant(tenant.id)
    try:
        return ChangeRequestAffectedItem.objects.create(
            tenant=tenant,
            change_request=cr,
            item_id=str(requirement.artifact_id),
            change_action=change_action,
            version_before=1,
        )
    finally:
        TenantContext.clear_tenant()


def _run(tenant: Tenant, cr: ChangeRequest, workspace: Workspace, **kwargs) -> ChangeImpactRun:
    TenantContext.set_tenant(tenant.id)
    try:
        return ChangeImpactRun.objects.create(
            tenant=tenant,
            change_request=cr,
            workspace_id=workspace.id,
            status=kwargs.pop("status", "completed"),
            finished_at=kwargs.pop("finished_at", timezone.now()),
            node_count=kwargs.pop("node_count", 3),
            **kwargs,
        )
    finally:
        TenantContext.clear_tenant()


def _finding(
    tenant: Tenant,
    run: ChangeImpactRun,
    artifact_id,
    entity_type: str,
    *,
    weight: str = "0.9000",
    severity: str = "warning",
    hop: int = 1,
    disposition: str = "open",
) -> ChangeImpactFinding:
    TenantContext.set_tenant(tenant.id)
    try:
        return ChangeImpactFinding.objects.create(
            tenant=tenant,
            run=run,
            artifact_id=str(artifact_id),
            entity_type=entity_type,
            hop_distance=hop,
            weight=Decimal(weight),
            severity=severity,
            origin="deterministic",
            via_link_types=["verifies"],
            disposition=disposition,
        )
    finally:
        TenantContext.clear_tenant()


def _chain(
    tenant: Tenant,
    finding: ChangeImpactFinding,
    root_artifact_id,
    hops: list[dict],
    *,
    weight: str = "0.9000",
    disposition: str | None = None,
) -> ChangeImpactChain:
    TenantContext.set_tenant(tenant.id)
    try:
        return ChangeImpactChain.objects.create(
            tenant=tenant,
            finding=finding,
            root_artifact_id=str(root_artifact_id),
            path_hash=uuid.uuid4().hex,
            path=hops,
            hop_distance=len(hops),
            weight=Decimal(weight),
            origin="deterministic",
            via_link_types=["verifies"],
            disposition=disposition,
        )
    finally:
        TenantContext.clear_tenant()


def _hop(artifact_id, link_type: str = "verifies") -> dict:
    return {
        "artifact_id": str(artifact_id),
        "link_id": str(uuid.uuid4()),
        "link_type": link_type,
        "direction": "incoming",
        "suspect": False,
        "weight": 1.0,
    }


def _build(ctx: AuthContext, cr: ChangeRequest, **kwargs) -> dict:
    TenantContext.set_tenant(ctx.tenant_id)
    try:
        return ChangeRequestImpactContextService().build(cr.id, ctx, **kwargs)
    finally:
        TenantContext.clear_tenant()


# ---------------------------------------------------------------------------
# Contract shape
# ---------------------------------------------------------------------------


def test_contract_version_and_top_level_keys(tenant, workspace, ctx):
    cr = _change_request(tenant, workspace, "CR shape")
    payload = _build(ctx, cr)

    assert payload["contract_version"] == CONTRACT_VERSION == 1
    assert set(payload) == {
        "contract_version",
        "change_request",
        "affected_items",
        "policy",
        "latest_analysis",
        "findings",
        "findings_count",
        "findings_page",
        "findings_page_size",
        "findings_truncated",
        "graph_truncated",
        "impact_stats",
        "coverage",
        "test_evidence",
        "audit_findings",
        "baseline",
        "enrichment",
        "warnings",
    }
    assert payload["change_request"]["id"] == str(cr.id)
    assert payload["change_request"]["status"] == "draft"
    # The persisted impact_summary is NOT part of this DTO (only the CR detail).
    assert "impact_summary" not in payload["change_request"]


def test_affected_item_keeps_lock_version_and_revision_apart(tenant, workspace, ctx):
    cr = _change_request(tenant, workspace, "CR versions")
    requirement = _requirement(tenant, workspace, "REQ versioned", "REQ-L1-001")
    _attach(tenant, cr, requirement)

    TenantContext.set_tenant(tenant.id)
    try:
        Artifact.objects.filter(id=requirement.artifact_id).update(version=7)
        ArtifactVersion.objects.create(
            tenant=tenant,
            artifact_id=requirement.artifact_id,
            revision=3,
            payload={"title": "REQ versioned"},
        )
    finally:
        TenantContext.clear_tenant()

    payload = _build(ctx, cr)
    item = payload["affected_items"][0]

    assert item["artifact_id"] == str(requirement.artifact_id)
    assert item["entity_id"] == str(requirement.id)
    assert item["entity_type"] == "Requirement"
    assert item["uid"] == "REQ-L1-001"
    assert item["lock_version"] == 7  # Artifact.version — optimistic counter
    assert item["revision"] == 3  # latest ArtifactVersion, not the lock counter
    assert item["change_action"] == "modify"
    assert item["version_before"] == 1
    assert item["version_after"] is None


def test_revision_is_none_without_recorded_version(tenant, workspace, ctx):
    cr = _change_request(tenant, workspace, "CR no revisions")
    requirement = _requirement(tenant, workspace, "REQ plain", "REQ-L1-002")
    _attach(tenant, cr, requirement)

    item = _build(ctx, cr)["affected_items"][0]
    assert item["revision"] is None
    assert item["lock_version"] == 1


def test_affected_items_capped_at_200(tenant, workspace, ctx):
    TenantContext.set_tenant(tenant.id)
    try:
        cr = ChangeRequest.objects.create(
            tenant=tenant, workspace_id=workspace.id, title="CR 205"
        )
        total = 205
        artifacts = [
            Artifact(
                tenant=tenant,
                workspace=workspace,
                artifact_type="Requirement",
                id=uuid.uuid4(),
            )
            for _ in range(total)
        ]
        Artifact.objects.bulk_create(artifacts)
        ChangeRequestAffectedItem.objects.bulk_create(
            [
                ChangeRequestAffectedItem(
                    tenant=tenant,
                    change_request=cr,
                    item_id=str(artifact.id),
                )
                for artifact in artifacts
            ]
        )
    finally:
        TenantContext.clear_tenant()

    payload = _build(ctx, cr, findings_page_size=MAX_FINDINGS_PAGE_SIZE)
    assert len(payload["affected_items"]) == MAX_AFFECTED_ITEMS == 200


# ---------------------------------------------------------------------------
# Empty analysis placeholder (plan S2.7)
# ---------------------------------------------------------------------------


def test_no_run_yields_placeholder_and_warning(tenant, workspace, ctx):
    cr = _change_request(tenant, workspace, "CR no run")
    payload = _build(ctx, cr)

    assert payload["latest_analysis"] is None
    assert payload["findings"] == []
    assert payload["findings_count"] == 0
    assert payload["findings_truncated"] is False
    assert payload["graph_truncated"] is False
    assert {"code": "impact_analysis_not_available", "detail": None} in payload[
        "warnings"
    ]


def test_latest_analysis_reports_run_fields():
    with engine_env() as env:
        run, _requirement = _analyze(env)
        payload = ChangeRequestImpactContextService().build(env.cr.id, env.ctx)
        analysis = payload["latest_analysis"]

        assert analysis["id"] == str(run.id)
        assert analysis["status"] == "completed"
        assert analysis["algorithm_version"] == run.algorithm_version
        assert analysis["llm_used"] is False
        assert analysis["truncated"] is False
        assert analysis["stale"] is False
        assert analysis["finished_at"] is not None


# ---------------------------------------------------------------------------
# Staleness — the gate's fingerprint verdict, reused by the read
# ---------------------------------------------------------------------------


def _analyze(env) -> tuple[ChangeImpactRun, Requirement]:
    """Create a root + a non-root frontier node and run the engine.

    Mirrors ``workflow/tests/test_change_impact_gate_fingerprint.py``: the
    requirement is one ``derives-from`` hop away from the change-set root, so a
    content edit on it must invalidate the stored frontier without touching the
    root.
    """
    requirement = make_requirement(env.workspace, title="frontier")
    root = make_artifact(env, "root")
    make_link(env, requirement.artifact, root, "derives-from")
    add_affected_item(env, root)
    return env.engine.analyze(env.cr.id, env.ctx), requirement


def _failed_run(env) -> ChangeImpactRun:
    return ChangeImpactRun.objects.create(
        tenant=env.tenant,
        change_request=env.cr,
        workspace_id=env.workspace.id,
        status=ChangeImpactRun.Status.FAILED,
        finished_at=timezone.now(),
        error="boom",
    )


def _codes(payload: dict) -> list[str]:
    return [warning["code"] for warning in payload["warnings"]]


def test_fresh_completed_run_is_not_stale():
    with engine_env() as env:
        run, _requirement = _analyze(env)
        payload = ChangeRequestImpactContextService().build(env.cr.id, env.ctx)

        assert payload["latest_analysis"]["id"] == str(run.id)
        assert payload["latest_analysis"]["stale"] is False
        assert "impact_analysis_stale" not in _codes(payload)


def test_content_edit_on_non_root_frontier_node_is_stale():
    with engine_env() as env:
        run, requirement = _analyze(env)
        # Baseline: the stored fingerprint matches the untouched graph.
        assert ChangeImpactEngine().recheck_gate_fingerprint(run) is True

        requirement.title = "edited after the run"
        requirement.save(update_fields=["title"])

        payload = ChangeRequestImpactContextService().build(env.cr.id, env.ctx)

        assert payload["latest_analysis"]["stale"] is True
        assert _codes(payload).count("impact_analysis_stale") == 1


def test_missing_capture_is_stale():
    with engine_env() as env:
        _completed, requirement = _analyze(env)
        # The stored frontier names this artifact; deleting it makes the
        # re-check's capture incomplete, which must answer stale.
        Artifact.unscoped.filter(id=requirement.artifact_id).delete()

        payload = ChangeRequestImpactContextService().build(env.cr.id, env.ctx)

        assert payload["latest_analysis"]["stale"] is True
        assert "impact_analysis_stale" in _codes(payload)


def test_recheck_exception_is_stale(monkeypatch):
    with engine_env() as env:
        _analyze(env)

        def _boom(self, run):  # pragma: no cover - raises on purpose
            raise RuntimeError("recheck blew up")

        monkeypatch.setattr(
            ChangeImpactEngine, "recheck_gate_fingerprint", _boom
        )

        payload = ChangeRequestImpactContextService().build(env.cr.id, env.ctx)

        assert payload["latest_analysis"]["stale"] is True
        assert "impact_analysis_stale" in _codes(payload)


def test_no_completed_run_yields_placeholder_and_skips_recheck(monkeypatch):
    with engine_env() as env:
        _failed_run(env)

        def _must_not_run(self, run):  # pragma: no cover - must not be reached
            raise AssertionError("the re-check must not run without a completed run")

        monkeypatch.setattr(
            ChangeImpactEngine, "recheck_gate_fingerprint", _must_not_run
        )

        payload = ChangeRequestImpactContextService().build(env.cr.id, env.ctx)

        assert payload["latest_analysis"] is None
        assert {"code": "impact_analysis_not_available", "detail": None} in payload[
            "warnings"
        ]
        assert "impact_analysis_stale" not in _codes(payload)


def test_later_failed_run_does_not_invalidate_completed_run():
    with engine_env() as env:
        completed, _requirement = _analyze(env)
        _failed_run(env)  # newer attempt, no fingerprint

        payload = ChangeRequestImpactContextService().build(env.cr.id, env.ctx)
        analysis = payload["latest_analysis"]

        # The completed run stays the reported analysis and stays fresh.
        assert analysis["id"] == str(completed.id)
        assert analysis["status"] == "completed"
        assert analysis["stale"] is False
        assert "impact_analysis_stale" not in _codes(payload)


def test_findings_list_uses_the_same_completed_run():
    with engine_env() as env:
        _completed, _requirement = _analyze(env)
        _failed_run(env)  # newest attempt must not hide the completed findings

        service = ChangeRequestImpactContextService()
        page = service.list_findings(env.cr.id, env.ctx)
        context = service.build(env.cr.id, env.ctx)

        assert page["count"] >= 1
        assert page["count"] == context["findings_count"]


def test_truncated_run_raises_two_warnings(tenant, workspace, ctx):
    cr = _change_request(tenant, workspace, "CR truncated")
    _run(tenant, cr, workspace, truncated=True, truncated_reason="nodes")

    payload = _build(ctx, cr)
    codes = [w["code"] for w in payload["warnings"]]

    assert payload["graph_truncated"] is True
    assert "graph_truncated" in codes
    assert "truncated_scope" in codes


# ---------------------------------------------------------------------------
# Findings paging / caps
# ---------------------------------------------------------------------------


def _plain_requirement(
    tenant: Tenant, workspace: Workspace, title: str, uid: str
) -> Requirement:
    """Create a Requirement + Artifact with the tenant context armed locally."""
    TenantContext.set_tenant(tenant.id)
    try:
        artifact = Artifact.objects.create(
            tenant=tenant, workspace=workspace, artifact_type="Requirement"
        )
        return Requirement.objects.create(
            tenant=tenant,
            artifact=artifact,
            workspace=workspace,
            title=title,
            uid=uid,
        )
    finally:
        TenantContext.clear_tenant()


@pytest.fixture
def run_with_findings(tenant, workspace):
    cr = _change_request(tenant, workspace, "CR findings")
    requirement = _requirement(tenant, workspace, "Root REQ", "REQ-L1-100")
    _attach(tenant, cr, requirement)
    run = _run(tenant, cr, workspace)

    findings = []
    for index in range(30):
        requirement_row = _plain_requirement(
            tenant, workspace, f"F{index}", f"REQ-L1-2{index:02d}"
        )
        artifact = requirement_row.artifact
        finding = _finding(
            tenant,
            run,
            artifact.id,
            "Requirement",
            weight=f"0.{900 - index:03d}",
        )
        _chain(tenant, finding, requirement.artifact_id, [_hop(artifact.id)])
        findings.append((finding, requirement_row))
    return cr, run, requirement, findings


def test_findings_default_page_is_25(tenant, workspace, ctx, run_with_findings):
    cr, _run_row, _root, _findings = run_with_findings
    payload = _build(ctx, cr)

    assert payload["findings_page"] == 1
    assert payload["findings_page_size"] == DEFAULT_FINDINGS_PAGE_SIZE == 25
    assert len(payload["findings"]) == 25
    assert payload["findings_count"] == 30
    assert payload["findings_truncated"] is True
    assert "findings_truncated" in {w["code"] for w in payload["warnings"]}


def test_findings_page_size_is_clamped_to_100(tenant, workspace, ctx, run_with_findings):
    cr, _run_row, _root, _findings = run_with_findings
    payload = _build(ctx, cr, findings_page=1, findings_page_size=500)

    assert payload["findings_page_size"] == MAX_FINDINGS_PAGE_SIZE == 100
    assert payload["findings_truncated"] is False


def test_findings_page_two_returns_the_rest(tenant, workspace, ctx, run_with_findings):
    cr, _run_row, _root, _findings = run_with_findings
    payload = _build(ctx, cr, findings_page=2, findings_page_size=25)

    assert len(payload["findings"]) == 5
    assert payload["findings_truncated"] is False


def test_findings_carry_at_most_three_chains(tenant, workspace, ctx, run_with_findings):
    cr, _run_row, root, findings = run_with_findings
    first_finding, _ = findings[0]
    for _ in range(4):
        _chain(tenant, first_finding, root.artifact_id, [_hop(first_finding.artifact_id)])

    payload = _build(ctx, cr)
    target = next(
        f for f in payload["findings"] if f["artifact_id"] == str(first_finding.artifact_id)
    )
    assert len(target["chains"]) == MAX_CHAINS_PER_FINDING == 3
    chain = target["chains"][0]
    # S5.6: the read exposes the addressable row id and its optimistic-lock
    # counter (plus the recorded decision), so a client can PATCH the chain
    # through .../impact-chains/{id}/ with If-Match/expected_version.
    assert set(chain) == {
        "id",
        "path_hash",
        "weight",
        "path",
        "disposition",
        "effective_disposition",
        "note",
        "decided_by",
        "decided_at",
        "version",
        "inherited_from_run_id",
    }
    hop = chain["path"][0]
    assert set(hop) == {
        "artifact_id",
        "uid",
        "title",
        "link_type",
        "direction",
        "suspect",
        "weight",
    }


def test_finding_chain_effective_disposition_uses_finding_default(
    tenant, workspace, ctx, run_with_findings
):
    cr, _run_row, _root, findings = run_with_findings
    payload = _build(ctx, cr)
    target = next(
        f for f in payload["findings"] if f["artifact_id"] == str(findings[0][0].artifact_id)
    )

    assert target["disposition"] == "open"
    assert target["chains"][0]["disposition"] is None
    assert target["chains"][0]["effective_disposition"] == "open"
    assert target["gate_open"] is True


# ---------------------------------------------------------------------------
# impact_stats
# ---------------------------------------------------------------------------


def test_impact_stats_are_derived_from_visible_findings(
    tenant, workspace, ctx, run_with_findings
):
    cr, _run_row, root, findings = run_with_findings
    payload = _build(ctx, cr, findings_page_size=100)
    stats = payload["impact_stats"]

    assert stats["count_by_type"]["Requirement"] == 30
    assert stats["blocking_count"] == 0
    assert stats["max_weight"] == pytest.approx(0.9)
    # The root is reached by all 30 chains.
    assert stats["fan_out_max"] == 30
    # The root requirement carries no TraceLink of its own (the effect chains
    # are ChangeImpactChain rows), so the change set reports one unlinked item.
    assert stats["unlinked_change_set_items"] == 1
    assert len(findings) == 30
    assert root is not None


def test_impact_stats_reports_blocking_finding(tenant, workspace, ctx):
    cr = _change_request(tenant, workspace, "CR blocking")
    requirement = _requirement(tenant, workspace, "Blocking root", "REQ-L1-300")
    _attach(tenant, cr, requirement)
    run = _run(tenant, cr, workspace)

    blocking_row = _plain_requirement(tenant, workspace, "Blocked", "REQ-L1-301")
    blocking_artifact = blocking_row.artifact
    finding = _finding(
        tenant, run, blocking_artifact.id, "Requirement", severity="blocking"
    )
    _chain(tenant, finding, requirement.artifact_id, [_hop(blocking_artifact.id)])

    stats = _build(ctx, cr)["impact_stats"]
    assert stats["blocking_count"] == 1
    assert stats["count_by_type"] == {"Requirement": 1}


def test_unlinked_change_set_item_is_counted_and_warned(tenant, workspace, ctx):
    cr = _change_request(tenant, workspace, "CR unlinked")
    requirement = _requirement(tenant, workspace, "Lonely", "REQ-L1-400")
    _attach(tenant, cr, requirement)

    payload = _build(ctx, cr)
    assert payload["impact_stats"]["unlinked_change_set_items"] == 1
    codes = {w["code"] for w in payload["warnings"]}
    assert "change_set_item_without_trace" in codes


# ---------------------------------------------------------------------------
# Policy
# ---------------------------------------------------------------------------


def test_policy_has_effective_values_and_sources(tenant, workspace, ctx):
    cr = _change_request(tenant, workspace, "CR policy")
    policy = _build(ctx, cr)["policy"]

    assert set(policy) == {"effective", "source"}
    for key in (
        "change_impact.trigger",
        "change_impact.semantic_edges",
        "change_impact.max_depth",
        "change_impact.max_nodes",
        "change_impact.min_weight",
        "change_impact.llm_annotation",
    ):
        assert key in policy["effective"]
        assert policy["source"][key] == "default"
    # Numbers are typed, never the stored enum strings (spec §4.2.6).
    assert policy["effective"]["change_impact.max_nodes"] == 200
    assert policy["effective"]["change_impact.max_depth"] == 4
    assert policy["effective"]["change_impact.semantic_edges"] is False


# ---------------------------------------------------------------------------
# Coverage / test evidence
# ---------------------------------------------------------------------------


def test_coverage_is_limited_to_the_affected_requirements(tenant, workspace, ctx):
    from persistence.models import TestCase, TraceLink

    cr = _change_request(tenant, workspace, "CR coverage")
    covered = _requirement(tenant, workspace, "Covered REQ", "REQ-L1-500")
    uncovered = _requirement(tenant, workspace, "Uncovered REQ", "REQ-L1-501")
    _attach(tenant, cr, covered)
    _attach(tenant, cr, uncovered)

    TenantContext.set_tenant(tenant.id)
    try:
        tc_artifact = Artifact.objects.create(
            tenant=tenant, workspace=workspace, artifact_type="TestCase"
        )
        test_case = TestCase.objects.create(
            tenant=tenant,
            artifact=tc_artifact,
            workspace=workspace,
            title="TC covers REQ-L1-500",
            uid="TC-500",
        )
        TraceLink.objects.create(
            tenant=tenant,
            source=tc_artifact,
            target=covered.artifact,
            link_type="verifies",
        )
    finally:
        TenantContext.clear_tenant()

    payload = _build(ctx, cr)
    coverage = payload["coverage"]

    assert coverage["requirements_affected"] == 2
    assert coverage["covered"] == 1
    assert coverage["uncovered"] == 1
    assert coverage["uncovered_ids"] == [str(uncovered.id)]
    assert payload["test_evidence"]["linked_test_cases"] == 1
    assert payload["test_evidence"]["aggregation"] == "latest_completed_run"
    assert test_case is not None


def test_test_evidence_without_any_run_reports_none(tenant, workspace, ctx):
    cr = _change_request(tenant, workspace, "CR no test run")
    evidence = _build(ctx, cr)["test_evidence"]

    assert evidence["linked_test_cases"] == 0
    assert evidence["last_run_status"] is None
    assert evidence["aggregation"] == "latest_completed_run"


def test_test_evidence_ignores_runs_of_unlinked_tests(tenant, workspace, ctx):
    """H-153: a workspace-wide run is not evidence for this CR.

    The linked TestCase's run is older; a newer finished run executed only an
    unrelated TestCase. The reported status must be the linked run's one, not
    whichever run happens to be newest in the workspace.
    """
    from persistence.models import TestCase, TestRun, TestRunResult, TraceLink

    cr = _change_request(tenant, workspace, "CR test evidence")
    requirement = _requirement(tenant, workspace, "Covered REQ", "REQ-L1-510")
    _attach(tenant, cr, requirement)

    TenantContext.set_tenant(tenant.id)
    try:

        def _test_case(uid: str) -> TestCase:
            artifact = Artifact.objects.create(
                tenant=tenant, workspace=workspace, artifact_type="TestCase"
            )
            return TestCase.objects.create(
                tenant=tenant,
                artifact=artifact,
                workspace=workspace,
                title=uid,
                uid=uid,
            )

        linked = _test_case("TC-510")
        unrelated = _test_case("TC-511")
        TraceLink.objects.create(
            tenant=tenant,
            source=linked.artifact,
            target=requirement.artifact,
            link_type="verifies",
        )

        linked_run = TestRun.objects.create(
            tenant=tenant,
            workspace=workspace,
            name="run of the linked test",
            status="passed",
            finished_at=timezone.now(),
        )
        TestRunResult.objects.create(
            tenant=tenant, test_run=linked_run, test_case=linked, status="passed"
        )
        # Newer, finished and failed -- but it never executed the linked test.
        unrelated_run = TestRun.objects.create(
            tenant=tenant,
            workspace=workspace,
            name="run of an unrelated test",
            status="failed",
            finished_at=timezone.now(),
        )
        TestRunResult.objects.create(
            tenant=tenant,
            test_run=unrelated_run,
            test_case=unrelated,
            status="failed",
        )
    finally:
        TenantContext.clear_tenant()

    evidence = _build(ctx, cr)["test_evidence"]

    assert evidence["linked_test_cases"] == 1
    assert evidence["last_run_status"] == "passed"


# ---------------------------------------------------------------------------
# Warnings / baseline
# ---------------------------------------------------------------------------


def test_every_warning_is_an_enum_object(tenant, workspace, ctx):
    cr = _change_request(tenant, workspace, "CR warnings")
    _requirement(tenant, workspace, "R", "REQ-L1-600")

    payload = _build(ctx, cr)
    assert payload["warnings"], "a CR without run/baseline must warn"
    for warning in payload["warnings"]:
        assert set(warning) == {"code", "detail"}
        assert warning["code"] in WARNING_CODES


def test_no_baseline_warns_and_section_is_null(tenant, workspace, ctx):
    cr = _change_request(tenant, workspace, "CR no baseline")
    payload = _build(ctx, cr)

    assert payload["baseline"] is None
    assert "no_baseline" in {w["code"] for w in payload["warnings"]}


def test_baseline_section_reports_id_and_name(tenant, workspace, ctx):
    from baseline.models import BaselineSnapshot

    cr = _change_request(tenant, workspace, "CR baseline")
    requirement = _requirement(tenant, workspace, "Baselined", "REQ-L1-700")
    _attach(tenant, cr, requirement)

    TenantContext.set_tenant(tenant.id)
    try:
        snapshot = BaselineSnapshot.objects.create(
            tenant=tenant,
            workspace_id=workspace.id,
            name="BL-1",
            scope=BaselineSnapshot.SCOPE_PROJECT,
        )
        ChangeRequest.objects.filter(id=cr.id).update(baseline=snapshot)
    finally:
        TenantContext.clear_tenant()

    payload = _build(ctx, cr)
    assert payload["baseline"]["id"] == str(snapshot.id)
    assert payload["baseline"]["name"] == "BL-1"
    assert "no_baseline" not in {w["code"] for w in payload["warnings"]}
