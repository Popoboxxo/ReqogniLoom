"""
Real-DB tests for CrossCuttingToolGroup.workspace.get_context (Phase 2 Task 1).

Covers the new ``depth``/``include_outdated``/``role`` params and the
``_entity_counts`` / ``_get_context_token_budget`` helpers.

leaf_id : COMP-MC-006
req_id  : REQ-L2-MC-004
"""
from __future__ import annotations

from datetime import UTC

import pytest
from django.test import override_settings

from auth_tenancy.context import AuthContext
from link_types.workspace_store import provision_workspace_link_types
from persistence.tenancy import TenantContext
from workflow.services import create_default_workflow

pytestmark = pytest.mark.django_db


def _make_tenant_workspace_ctx(name: str):
    """Create a Tenant + User + Workspace + AuthContext triple for *name*."""
    from auth_tenancy.models import UserRole
    from persistence.models import Tenant, User, Workspace

    tenant = Tenant.objects.create(name=name, slug=name)
    user = User.objects.create(
        username=f"{name}-user", email=f"{name}@example.com", tenant=tenant
    )
    TenantContext.set_tenant(tenant.id)
    try:
        workspace = Workspace.objects.create(tenant=tenant, name=f"{name}-ws")
        # #2341: the workspace list is narrowed to the caller's readable
        # workspaces, so the fixture user needs a role (matching active_roles).
        UserRole.objects.create(
            tenant=tenant, user=user, workspace=workspace, role="editor"
        )
        # Link validation is always-on: an unprovisioned workspace has an
        # empty link-type catalog and rejects every trace link.
        provision_workspace_link_types(
            workspace_id=workspace.id, tenant_id=tenant.id
        )
    finally:
        TenantContext.clear_tenant()
    ctx = AuthContext(
        user_id=user.id,
        tenant_id=tenant.id,
        active_roles=("editor",),
        auth_method="test",
        api_key_id=None,
        tenant_name=name,
    )
    return tenant, workspace, ctx


def _ensure_workflow(tenant, workspace, preset: str, item_type: str) -> None:
    TenantContext.set_tenant(tenant.id)
    try:
        create_default_workflow(
            workspace_id=workspace.id,
            preset=preset,
            item_type=item_type,
            tenant_id=tenant.id,
        )
    finally:
        TenantContext.clear_tenant()


@pytest.fixture
def tenant_workspace_ctx():
    return _make_tenant_workspace_ctx("cross-cutting-ctx")


@pytest.fixture
def auth_ctx(tenant_workspace_ctx):
    _, _, ctx = tenant_workspace_ctx
    return ctx


@pytest.fixture
def workspace_with_data(tenant_workspace_ctx):
    """A workspace with a provisioned Requirement workflow + one active Requirement."""
    from application.requirement_service import RequirementService

    tenant, workspace, ctx = tenant_workspace_ctx
    _ensure_workflow(tenant, workspace, "standard", "Requirement")

    svc = RequirementService()
    svc.create_requirement(workspace_id=workspace.id, title="Active Req", ctx=ctx)

    return workspace.id, tenant.id


@pytest.fixture
def workspace_with_outdated_requirement(tenant_workspace_ctx):
    """A workspace with one active + one outdate()'d Requirement."""
    from application.requirement_service import RequirementService
    from mcp_server.tools.requirements import RequirementsToolGroup

    tenant, workspace, ctx = tenant_workspace_ctx
    _ensure_workflow(tenant, workspace, "standard", "Requirement")

    svc = RequirementService()
    svc.create_requirement(workspace_id=workspace.id, title="Kept", ctx=ctx)
    outdated_req = svc.create_requirement(workspace_id=workspace.id, title="Outdated", ctx=ctx)

    group = RequirementsToolGroup(service=svc)
    result = group._handle_outdate(
        params={"id": str(outdated_req.id), "reason": "obsolete"},
        auth_context=ctx,
        api_key="x",
    )
    assert result.success is True

    return workspace.id, tenant.id, outdated_req.id


@pytest.mark.django_db
def test_get_context_summary_depth_returns_entity_counts(workspace_with_data, auth_ctx):
    from mcp_server.tools.cross_cutting import CrossCuttingToolGroup

    workspace_id, tenant_id = workspace_with_data
    group = CrossCuttingToolGroup()
    result = group.execute_tool(
        "workspace.get_context",
        params={"workspace_id": str(workspace_id), "depth": "summary"},
        auth_context=auth_ctx,
        api_key="",
    )

    assert result.success is True
    ctx = result.data["workspace_context"]
    assert ctx["requirements"]["total"] >= 1
    assert "architecture" in ctx
    assert "tests" in ctx
    assert "risks" in ctx


@pytest.mark.django_db
def test_get_context_normal_depth_returns_item_lists(workspace_with_data, auth_ctx):
    """REQ-L2-MC-004 (Phase 2, Task 2): depth=normal adds per-item lists."""
    from mcp_server.tools.cross_cutting import CrossCuttingToolGroup

    workspace_id, tenant_id = workspace_with_data
    group = CrossCuttingToolGroup()
    result = group.execute_tool(
        "workspace.get_context",
        params={"workspace_id": str(workspace_id), "depth": "normal"},
        auth_context=auth_ctx, api_key="",
    )
    assert result.success is True
    ctx = result.data["workspace_context"]
    assert isinstance(ctx["requirements_list"], list)
    assert ctx["requirements_list"][0].keys() >= {"id", "title", "status", "level"}
    assert isinstance(ctx["architecture_list"], list)
    assert isinstance(ctx["tests_list"], list)


@pytest.fixture
def workspace_with_outdated_architecture_element(tenant_workspace_ctx):
    """A workspace with one active + one outdate()'d ArchitectureElement."""
    from application.architecture_service import ArchitectureService
    from mcp_server.tools.architecture import ArchitectureToolGroup

    tenant, workspace, ctx = tenant_workspace_ctx
    _ensure_workflow(tenant, workspace, "standard", "ArchitectureElement")

    svc = ArchitectureService()
    kept = svc.create_architecture_element(workspace_id=workspace.id, title="Kept", ctx=ctx)
    outdated_el = svc.create_architecture_element(
        workspace_id=workspace.id, title="Outdated", ctx=ctx, parent_id=kept.id
    )

    group = ArchitectureToolGroup(service=svc)
    result = group._handle_outdate(
        params={"id": str(outdated_el.id), "reason": "obsolete"},
        auth_context=ctx,
        api_key="x",
    )
    assert result.success is True

    return workspace.id, tenant.id, kept.id, outdated_el.id


@pytest.mark.django_db
def test_get_context_normal_depth_marks_outdated_architecture_element_status(
    workspace_with_outdated_architecture_element, auth_ctx
):
    """REQ-006 fix: architecture_list ``status`` must reflect the real
    WorkflowItemState-based outdated flag, not the dead
    ``lifecycle_status`` mirror field (which is never written by outdate()).
    """
    from mcp_server.tools.cross_cutting import CrossCuttingToolGroup

    workspace_id, tenant_id, kept_id, outdated_id = workspace_with_outdated_architecture_element
    group = CrossCuttingToolGroup()

    result = group.execute_tool(
        "workspace.get_context",
        params={
            "workspace_id": str(workspace_id),
            "depth": "normal",
            "include_outdated": True,
        },
        auth_context=auth_ctx, api_key="",
    )
    assert result.success is True
    architecture_list = result.data["workspace_context"]["architecture_list"]
    by_id = {str(item["id"]): item for item in architecture_list}

    assert str(outdated_id) in by_id
    assert by_id[str(outdated_id)]["status"] == "outdated"
    assert str(kept_id) in by_id
    assert by_id[str(kept_id)]["status"] == "active"


@pytest.mark.django_db
def test_get_context_summary_depth_omits_item_lists(workspace_with_data, auth_ctx):
    """REQ-L2-MC-004 (Phase 2, Task 2): depth=summary must not compute item lists."""
    from mcp_server.tools.cross_cutting import CrossCuttingToolGroup

    workspace_id, tenant_id = workspace_with_data
    group = CrossCuttingToolGroup()
    result = group.execute_tool(
        "workspace.get_context",
        params={"workspace_id": str(workspace_id), "depth": "summary"},
        auth_context=auth_ctx, api_key="",
    )
    assert result.success is True
    ctx = result.data["workspace_context"]
    assert "requirements_list" not in ctx
    assert "architecture_list" not in ctx
    assert "tests_list" not in ctx


@pytest.fixture
def workspace_with_verified_test_case(tenant_workspace_ctx):
    """A workspace with a Requirement, a TestCase verifying it (via TraceLink
    link_type=verifies), and a second, unlinked TestCase.
    """
    from application.requirement_service import RequirementService
    from application.test_service import TestService
    from application.trace_link_service import TraceLinkService
    from traceability.types import LinkType

    tenant, workspace, ctx = tenant_workspace_ctx
    _ensure_workflow(tenant, workspace, "standard", "Requirement")
    _ensure_workflow(tenant, workspace, "standard", "TestCase")

    req_svc = RequirementService()
    requirement = req_svc.create_requirement(workspace_id=workspace.id, title="Req", ctx=ctx)

    test_svc = TestService()
    linked_test = test_svc.create_test_case(
        workspace_id=workspace.id, title="Linked Test", ctx=ctx
    )
    unlinked_test = test_svc.create_test_case(
        workspace_id=workspace.id, title="Unlinked Test", ctx=ctx
    )

    trace_svc = TraceLinkService()
    trace_svc.create_trace_link(
        source_id=linked_test.artifact_id,
        target_id=requirement.id,
        link_type=LinkType.VERIFIES.value,
        ctx=ctx,
    )

    return workspace.id, tenant.id, requirement.id, linked_test.id, unlinked_test.id


@pytest.mark.django_db
def test_get_context_normal_depth_resolves_linked_req_id_via_verifies_tracelink(
    workspace_with_verified_test_case, auth_ctx
):
    """Regression test: tests_list.linked_req_id must resolve the real
    Requirement ID via the correlated TraceLink(link_type=verifies) subquery
    — not just "is a list".
    """
    from mcp_server.tools.cross_cutting import CrossCuttingToolGroup

    workspace_id, tenant_id, requirement_id, linked_test_id, unlinked_test_id = (
        workspace_with_verified_test_case
    )
    group = CrossCuttingToolGroup()

    result = group.execute_tool(
        "workspace.get_context",
        params={"workspace_id": str(workspace_id), "depth": "normal"},
        auth_context=auth_ctx, api_key="",
    )
    assert result.success is True
    tests_list = result.data["workspace_context"]["tests_list"]
    by_id = {str(item["id"]): item for item in tests_list}

    assert str(linked_test_id) in by_id
    # Issue #441: linked_req_id must be a JSON-serializable str, not a raw UUID.
    assert by_id[str(linked_test_id)]["linked_req_id"] == str(requirement_id)

    assert str(unlinked_test_id) in by_id
    assert by_id[str(unlinked_test_id)]["linked_req_id"] is None


@pytest.mark.django_db
def test_get_context_excludes_outdated_by_default(workspace_with_outdated_requirement, auth_ctx):
    from mcp_server.tools.cross_cutting import CrossCuttingToolGroup

    workspace_id, tenant_id, outdated_req_id = workspace_with_outdated_requirement
    group = CrossCuttingToolGroup()

    result = group.execute_tool(
        "workspace.get_context",
        params={"workspace_id": str(workspace_id), "depth": "summary"},
        auth_context=auth_ctx, api_key="",
    )
    assert result.data["workspace_context"]["requirements"]["outdated"] == 1
    # active count must not include the outdated one
    active_only = result.data["workspace_context"]["requirements"]["active"]

    result_incl = group.execute_tool(
        "workspace.get_context",
        params={"workspace_id": str(workspace_id), "depth": "summary", "include_outdated": True},
        auth_context=auth_ctx, api_key="",
    )
    assert result_incl.data["workspace_context"]["requirements"]["total"] == active_only + 1


@pytest.mark.django_db
def test_get_context_role_is_label_only_does_not_filter_data(workspace_with_data, auth_ctx):
    from mcp_server.tools.cross_cutting import CrossCuttingToolGroup

    workspace_id, tenant_id = workspace_with_data
    group = CrossCuttingToolGroup()

    result_dev = group.execute_tool(
        "workspace.get_context",
        params={"workspace_id": str(workspace_id), "depth": "summary", "role": "developer"},
        auth_context=auth_ctx, api_key="",
    )
    result_tester = group.execute_tool(
        "workspace.get_context",
        params={"workspace_id": str(workspace_id), "depth": "summary", "role": "tester"},
        auth_context=auth_ctx, api_key="",
    )
    # role must not change which counts come back
    assert result_dev.data["workspace_context"]["requirements"] == result_tester.data["workspace_context"]["requirements"]
    # role is echoed back as a label
    assert result_dev.data["workspace_context"]["role"] == "developer"
    assert result_tester.data["workspace_context"]["role"] == "tester"


@pytest.mark.django_db
def test_get_context_invalid_depth_returns_validation_error(workspace_with_data, auth_ctx):
    from mcp_server.tools.cross_cutting import CrossCuttingToolGroup

    workspace_id, _ = workspace_with_data
    group = CrossCuttingToolGroup()

    result = group.execute_tool(
        "workspace.get_context",
        params={"workspace_id": str(workspace_id), "depth": "invalid"},
        auth_context=auth_ctx, api_key="",
    )
    assert result.success is False
    assert result.error_code == "VALIDATION_ERROR"


def test_get_context_token_budget_defaults():
    from mcp_server.tools.cross_cutting import _get_context_token_budget

    class _FakeWorkspace:
        ai_prompts = None

    ws = _FakeWorkspace()
    assert _get_context_token_budget(ws, "summary") == 300
    assert _get_context_token_budget(ws, "normal") == 2000
    assert _get_context_token_budget(ws, "full") is None


def test_get_context_token_budget_workspace_override():
    from mcp_server.tools.cross_cutting import _get_context_token_budget

    class _FakeWorkspace:
        ai_prompts = {"context_token_budgets": {"summary": 500}}

    ws = _FakeWorkspace()
    assert _get_context_token_budget(ws, "summary") == 500
    # non-overridden depth still falls back to the default
    assert _get_context_token_budget(ws, "normal") == 2000


@pytest.mark.django_db
def test_get_context_test_pass_count_ignores_null_executed_at_placeholder(tenant_workspace_ctx, auth_ctx):
    """Test that most-recent TestRunResult subquery correctly handles NULL executed_at.

    Regression test for bug where TestRunResult.executed_at NULL placeholder
    (status='not_run') was picked instead of real result with executed_at timestamp
    due to ORDER BY executed_at DESC placing NULLs first on PostgreSQL.

    Verifies fix using F("executed_at").desc(nulls_last=True).
    """
    from datetime import datetime

    from application.test_service import TestService
    from persistence.models import Artifact, TestCase, TestRun, TestRunResult, Workspace

    tenant, workspace, ctx = tenant_workspace_ctx
    _ensure_workflow(tenant, workspace, "standard", "TestCase")

    # Create a TestCase
    TenantContext.set_tenant(tenant.id)
    try:
        tc_service = TestService()
        test_case = tc_service.create_test_case(
            workspace_id=workspace.id,
            title="Test with Placeholder Result",
            ctx=ctx,
        )
        test_case_id = test_case.id

        # Create a TestRun
        test_run = TestRun.objects.create(
            workspace_id=workspace.id,
            name="Test Run 1",
            created_by_id=ctx.user_id,
        )

        # Create placeholder TestRunResult (status='not_run', executed_at=NULL)
        # This mimics what create_test_run does initially
        TestRunResult.objects.create(
            test_run=test_run,
            test_case_id=test_case_id,
            status="not_run",
            executed_at=None,
        )

        # Create real passed TestRunResult with timestamp (comes later)
        TestRunResult.objects.create(
            test_run=test_run,
            test_case_id=test_case_id,
            status="passed",
            executed_at=datetime.now(UTC),
        )

    finally:
        TenantContext.clear_tenant()

    # Call workspace.get_context with depth that includes test counts
    from mcp_server.tools.cross_cutting import CrossCuttingToolGroup

    group = CrossCuttingToolGroup()
    result = group.execute_tool(
        "workspace.get_context",
        params={"workspace_id": str(workspace.id), "depth": "summary"},
        auth_context=ctx,
        api_key="",
    )

    assert result.success is True
    ctx_data = result.data["workspace_context"]

    # Verify that the passed test is correctly counted
    # (should be 1 for "pass", not 0 — the NULL placeholder should be ignored)
    assert ctx_data["tests"]["pass"] == 1, (
        f"Expected pass count=1 (real result), got {ctx_data['tests']['pass']}. "
        "Subquery may have picked NULL placeholder instead of real result."
    )
    # The placeholder is not a "fail", so fail count should remain 0
    assert ctx_data["tests"]["fail"] == 0


@pytest.mark.django_db
def test_get_context_full_depth_includes_all_fields(
    workspace_with_outdated_requirement, auth_ctx
):
    """REQ-L2-MC-004 (Phase 2, Task 3): depth=full adds recent_changes on top
    of everything depth=normal already returns."""
    from mcp_server.tools.cross_cutting import CrossCuttingToolGroup

    workspace_id, tenant_id, outdated_req_id = workspace_with_outdated_requirement

    # Datenmodell-Konsolidierung Phase 4 (D-3): ``recent_changes`` is fed by
    # ``WorkflowHistoryEntry``, and a soft-delete is no longer a workflow
    # transition, so the fixture's outdate() alone produces no entry. A real
    # transition is performed here to give the feed something to report — the
    # subject of this test is that depth=full *carries* recent_changes, not how
    # a row gets into it.
    from dataclasses import replace

    from persistence.tenancy import TenantContext
    from workflow.services import transition

    # draft -> approved is gated to admin/approver in the standard preset.
    approver_ctx = replace(auth_ctx, active_roles=("admin",))

    TenantContext.set_tenant(tenant_id)
    try:
        transition(
            item_id=outdated_req_id,
            item_type="Requirement",
            workspace_id=workspace_id,
            target_state="approved",
            change_reason="depth=full recent_changes fixture",
            ctx=approver_ctx,
        )
    finally:
        TenantContext.clear_tenant()

    group = CrossCuttingToolGroup()
    result = group.execute_tool(
        "workspace.get_context",
        params={"workspace_id": str(workspace_id), "depth": "full"},
        auth_context=auth_ctx, api_key="",
    )

    assert result.success is True
    ctx = result.data["workspace_context"]
    assert isinstance(ctx["requirements_list"], list)
    assert isinstance(ctx["architecture_list"], list)
    assert isinstance(ctx["tests_list"], list)
    assert isinstance(ctx["recent_changes"], list)
    assert len(ctx["recent_changes"]) >= 1

    entry = ctx["recent_changes"][0]
    assert entry.keys() >= {"entity_type", "title", "timestamp"}
    req_entries = [e for e in ctx["recent_changes"] if e["entity_type"] == "Requirement"]
    assert any(e["title"] == "Outdated" for e in req_entries)


# ---------------------------------------------------------------------------
# context.test_coverage (Phase 2, Task 5)
# ---------------------------------------------------------------------------

@pytest.fixture
def requirement_with_tests(tenant_workspace_ctx):
    """A workspace with a Requirement verified by one TestCase (via TraceLink
    link_type=verifies) and a second, unverified Requirement (a coverage gap).
    """
    from application.requirement_service import RequirementService
    from application.test_service import TestService
    from application.trace_link_service import TraceLinkService
    from traceability.types import LinkType

    tenant, workspace, ctx = tenant_workspace_ctx
    _ensure_workflow(tenant, workspace, "standard", "Requirement")
    _ensure_workflow(tenant, workspace, "standard", "TestCase")

    req_svc = RequirementService()
    requirement = req_svc.create_requirement(workspace_id=workspace.id, title="Req", ctx=ctx)
    gap_requirement = req_svc.create_requirement(
        workspace_id=workspace.id, title="Uncovered Req", ctx=ctx
    )

    test_svc = TestService()
    test_case = test_svc.create_test_case(
        workspace_id=workspace.id, title="Verifying Test", ctx=ctx
    )

    trace_svc = TraceLinkService()
    trace_svc.create_trace_link(
        source_id=test_case.artifact_id,
        target_id=requirement.id,
        link_type=LinkType.VERIFIES.value,
        ctx=ctx,
    )

    return requirement.id, workspace.id, gap_requirement.id


@pytest.mark.django_db
def test_context_test_coverage_returns_test_cases_and_gaps(requirement_with_tests, auth_ctx):
    from mcp_server.tools.cross_cutting import CrossCuttingToolGroup

    req_id, workspace_id, gap_req_id = requirement_with_tests
    group = CrossCuttingToolGroup()
    result = group.execute_tool(
        "context.test_coverage",
        params={"requirement_id": str(req_id)},
        auth_context=auth_ctx, api_key="",
    )
    assert result.success is True
    assert "test_cases" in result.data
    assert "gaps" in result.data  # requirements without any linked test case, per the design spec's "Lücken" wording
    assert len(result.data["test_cases"]) == 1
    assert result.data["gaps"] == []


@pytest.mark.django_db
def test_context_test_coverage_reports_gap_for_uncovered_requirement(
    requirement_with_tests, auth_ctx
):
    from mcp_server.tools.cross_cutting import CrossCuttingToolGroup

    req_id, workspace_id, gap_req_id = requirement_with_tests
    group = CrossCuttingToolGroup()
    result = group.execute_tool(
        "context.test_coverage",
        params={"requirement_id": str(gap_req_id)},
        auth_context=auth_ctx, api_key="",
    )
    assert result.success is True
    assert result.data["test_cases"] == []
    assert result.data["gaps"] == [str(gap_req_id)]


@pytest.mark.django_db
def test_context_test_coverage_requires_requirement_id(auth_ctx):
    from mcp_server.tools.cross_cutting import CrossCuttingToolGroup

    group = CrossCuttingToolGroup()
    result = group.execute_tool(
        "context.test_coverage", params={}, auth_context=auth_ctx, api_key=""
    )
    assert result.success is False
    assert result.error_code == "VALIDATION_ERROR"


@pytest.mark.django_db
def test_context_test_coverage_not_found_for_unknown_requirement(auth_ctx):
    import uuid

    from mcp_server.tools.cross_cutting import CrossCuttingToolGroup

    group = CrossCuttingToolGroup()
    result = group.execute_tool(
        "context.test_coverage",
        params={"requirement_id": str(uuid.uuid4())},
        auth_context=auth_ctx, api_key="",
    )
    assert result.success is False
    assert result.error_code == "NOT_FOUND"


@pytest.mark.django_db
def test_context_test_coverage_excludes_outdated_test_case_by_default(
    workspace_with_outdated_requirement, auth_ctx
):
    """A verifying TestCase that is outdated must not appear in
    ``test_cases`` unless ``include_outdated=True`` is passed — mirrors the
    ``CoverageCalculator.get_coverage_data(include_outdated=...)`` contract.

    The Requirement being verified stays *active* here on purpose: since #272
    (spec §7.3) a new manual link may no longer target a soft-deleted
    (``lifecycle_status == "outdated"``) endpoint, so the ``verifies`` link is
    established while the artifact is live and only the TestCase is then
    outdated. Requirement-and-TestCase soft-delete exclusions are independent
    in ``get_coverage_data``, so an active target isolates the TestCase half.
    """
    from application.requirement_service import RequirementService
    from application.test_service import TestService
    from application.trace_link_service import TraceLinkService
    from mcp_server.tools.cross_cutting import CrossCuttingToolGroup
    from mcp_server.tools.tests import McpTestToolGroup
    from traceability.types import LinkType

    workspace_id, tenant_id, _outdated_req_id = workspace_with_outdated_requirement

    from persistence.models import Tenant, Workspace

    workspace = Workspace.objects.get(id=workspace_id)
    tenant = Tenant.objects.get(id=tenant_id)
    _ensure_workflow(tenant, workspace, "standard", "TestCase")

    requirement = RequirementService().create_requirement(
        workspace_id=workspace_id, title="Verified Req", ctx=auth_ctx
    )

    test_svc = TestService()
    test_case = test_svc.create_test_case(
        workspace_id=workspace_id, title="Outdated Test", ctx=auth_ctx
    )
    trace_svc = TraceLinkService()
    trace_svc.create_trace_link(
        source_id=test_case.artifact_id,
        target_id=requirement.id,
        link_type=LinkType.VERIFIES.value,
        ctx=auth_ctx,
    )

    tests_group = McpTestToolGroup(service=test_svc)
    outdate_result = tests_group.execute_tool(
        "test.outdate",
        params={"id": str(test_case.id), "reason": "obsolete"},
        auth_context=auth_ctx, api_key="",
    )
    assert outdate_result.success is True

    group = CrossCuttingToolGroup()
    result_default = group.execute_tool(
        "context.test_coverage",
        params={"requirement_id": str(requirement.id)},
        auth_context=auth_ctx, api_key="",
    )
    assert result_default.success is True
    assert result_default.data["test_cases"] == []
    assert result_default.data["gaps"] == [str(requirement.id)]

    result_incl = group.execute_tool(
        "context.test_coverage",
        params={"requirement_id": str(requirement.id), "include_outdated": True},
        auth_context=auth_ctx, api_key="",
    )
    assert result_incl.success is True
    assert len(result_incl.data["test_cases"]) == 1
    assert result_incl.data["gaps"] == []


# ---------------------------------------------------------------------------
# traceability.coverage (issue #410) — workspace-wide V&V status
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_traceability_coverage_reports_workspace_summary(requirement_with_tests, auth_ctx):
    from mcp_server.tools.cross_cutting import CrossCuttingToolGroup

    _req_id, workspace_id, gap_req_id = requirement_with_tests
    group = CrossCuttingToolGroup()
    result = group.execute_tool(
        "traceability.coverage",
        params={"workspace_id": str(workspace_id)},
        auth_context=auth_ctx,
        api_key="",
    )

    assert result.success is True
    assert result.data["total"] == 2
    assert result.data["covered"] == 1
    assert result.data["percentage"] == 50.0
    assert str(gap_req_id) in result.data["uncovered"]
    # #2331: the MCP payload carries the same target/verdict as the REST report.
    assert result.data["target_ratio"] == 0.8
    assert result.data["status_light"] == "warn"


@pytest.mark.django_db
def test_traceability_coverage_requires_workspace_id(auth_ctx):
    from mcp_server.tools.cross_cutting import CrossCuttingToolGroup

    group = CrossCuttingToolGroup()
    result = group.execute_tool(
        "traceability.coverage", params={}, auth_context=auth_ctx, api_key=""
    )
    assert result.success is False
    assert result.error_code == "VALIDATION_ERROR"


@pytest.mark.django_db
def test_traceability_coverage_rejects_an_unknown_artifact_type(
    requirement_with_tests, auth_ctx
):
    from mcp_server.tools.cross_cutting import CrossCuttingToolGroup

    _req_id, workspace_id, _gap = requirement_with_tests
    group = CrossCuttingToolGroup()
    result = group.execute_tool(
        "traceability.coverage",
        params={"workspace_id": str(workspace_id), "artifact_type": "Nonsense"},
        auth_context=auth_ctx,
        api_key="",
    )
    assert result.success is False
    assert result.error_code == "VALIDATION_ERROR"


# ---------------------------------------------------------------------------
# traceability.vcrm (issue #410) — VCRM export
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_traceability_vcrm_json_and_csv(
    requirement_with_tests, auth_ctx, tenant_workspace_ctx
):
    from application.requirement_service import RequirementService
    from mcp_server.tools.cross_cutting import CrossCuttingToolGroup
    from mcp_server.tools.requirements import RequirementsToolGroup

    _req_id, workspace_id, _gap = requirement_with_tests
    _tenant, _workspace, ctx = tenant_workspace_ctx
    group = CrossCuttingToolGroup()

    # #1977: add an outdated Requirement to the same workspace. The default
    # VCRM must hide it; the explicit audit/compliance mode must restore it.
    svc = RequirementService()
    outdated = svc.create_requirement(
        workspace_id=workspace_id, title="Outdated", ctx=ctx
    )
    outdate_res = RequirementsToolGroup(service=svc)._handle_outdate(
        params={"id": str(outdated.id), "reason": "obsolete"},
        auth_context=ctx,
        api_key="x",
    )
    assert outdate_res.success is True

    json_res = group.execute_tool(
        "traceability.vcrm",
        params={"workspace_id": str(workspace_id)},
        auth_context=auth_ctx,
        api_key="",
    )
    assert json_res.success is True
    assert "rows" in json_res.data
    assert "row_count" in json_res.data
    # #878: additive key on every JSON row.
    assert json_res.data["rows"], "fixture must yield at least one VCRM row"
    assert "verification_method" in json_res.data["rows"][0]
    default_req_ids = {r["requirement_id"] for r in json_res.data["rows"]}
    assert str(outdated.id) not in default_req_ids

    audit_res = group.execute_tool(
        "traceability.vcrm",
        params={"workspace_id": str(workspace_id), "include_outdated": True},
        auth_context=auth_ctx,
        api_key="",
    )
    assert audit_res.success is True
    audit_req_ids = {r["requirement_id"] for r in audit_res.data["rows"]}
    assert str(outdated.id) in audit_req_ids
    assert audit_res.data["row_count"] > json_res.data["row_count"]

    csv_res = group.execute_tool(
        "traceability.vcrm",
        params={"workspace_id": str(workspace_id), "format": "csv"},
        auth_context=auth_ctx,
        api_key="",
    )
    assert csv_res.success is True
    assert csv_res.data["format"] == "csv"
    # #878: verification_method is appended last; the prefix is unchanged.
    assert csv_res.data["csv"].startswith(
        "requirement_id,component_id,test_case_id,test_result,verification_method"
    )

    # #1977: the CSV export path honours the same flag (row counts).
    csv_audit_res = group.execute_tool(
        "traceability.vcrm",
        params={
            "workspace_id": str(workspace_id),
            "format": "csv",
            "include_outdated": True,
        },
        auth_context=auth_ctx,
        api_key="",
    )
    assert csv_audit_res.success is True
    assert csv_audit_res.data["row_count"] > csv_res.data["row_count"]


@pytest.mark.django_db
def test_traceability_vcrm_include_outdated_defaults_false(
    requirement_with_tests, auth_ctx
):
    """#1977: the tool defaults to coverage parity and documents the flag."""
    from mcp_server.tools.cross_cutting import CrossCuttingToolGroup

    schema = next(
        s
        for s in CrossCuttingToolGroup._TOOL_SCHEMAS
        if s["name"] == "traceability.vcrm"
    )
    prop = schema["inputSchema"]["properties"]["include_outdated"]
    assert prop["type"] == "boolean"
    assert schema["inputSchema"]["required"] == ["workspace_id"]
    assert "outdated" in schema["description"].lower()
    assert "audit" in schema["description"].lower()

    _req_id, workspace_id, _gap = requirement_with_tests
    group = CrossCuttingToolGroup()
    default = group.execute_tool(
        "traceability.vcrm",
        params={"workspace_id": str(workspace_id)},
        auth_context=auth_ctx,
        api_key="",
    )
    explicit = group.execute_tool(
        "traceability.vcrm",
        params={"workspace_id": str(workspace_id), "include_outdated": False},
        auth_context=auth_ctx,
        api_key="",
    )
    assert default.success is True
    assert explicit.success is True
    assert default.data["row_count"] == explicit.data["row_count"]


@pytest.mark.django_db
def test_traceability_vcrm_rejects_an_unknown_format(auth_ctx):
    import uuid

    from mcp_server.tools.cross_cutting import CrossCuttingToolGroup

    group = CrossCuttingToolGroup()
    result = group.execute_tool(
        "traceability.vcrm",
        params={"workspace_id": str(uuid.uuid4()), "format": "pdf"},
        auth_context=auth_ctx,
        api_key="",
    )
    assert result.success is False
    assert result.error_code == "VALIDATION_ERROR"


@pytest.fixture
def workspace_with_many_requirements(tenant_workspace_ctx):
    """A workspace with enough Requirements that a naive summary payload
    would exceed the default ``summary`` token budget (300 tokens)."""
    from application.requirement_service import RequirementService

    tenant, workspace, ctx = tenant_workspace_ctx
    _ensure_workflow(tenant, workspace, "standard", "Requirement")

    svc = RequirementService()
    for i in range(50):
        svc.create_requirement(
            workspace_id=workspace.id,
            title=f"Requirement number {i} with a fairly long descriptive title",
            ctx=ctx,
        )

    return workspace.id, tenant.id


@pytest.mark.django_db
def test_get_context_summary_depth_is_truncated_under_budget(
    workspace_with_many_requirements, auth_ctx
):
    """REQ-L2-MC-004 (Phase 2, Task 3): depth=summary must stay under the
    configured token budget even if the naive payload would exceed it."""
    import json

    from mcp_server.tools.cross_cutting import (
        DEFAULT_CONTEXT_TOKEN_BUDGETS,
        CrossCuttingToolGroup,
    )

    workspace_id, tenant_id = workspace_with_many_requirements
    group = CrossCuttingToolGroup()
    result = group.execute_tool(
        "workspace.get_context",
        params={"workspace_id": str(workspace_id), "depth": "summary"},
        auth_context=auth_ctx, api_key="",
    )

    assert result.success is True
    ctx = result.data["workspace_context"]
    estimated_tokens = len(json.dumps(ctx, default=str)) // 4
    assert estimated_tokens <= DEFAULT_CONTEXT_TOKEN_BUDGETS["summary"]
    # depth=summary never had list keys to begin with — the budget should
    # never raise, just leave the (already small) payload as-is.
    assert ctx["requirements"]["total"] >= 50


@pytest.mark.django_db
def test_workspace_can_override_token_budget(workspace_with_data, auth_ctx):
    """REQ-L2-MC-004 (Phase 2, Task 3): a workspace-level
    ``ai_prompts["context_token_budgets"]`` override must be honoured."""
    import json

    from mcp_server.tools.cross_cutting import CrossCuttingToolGroup
    from persistence.models import Workspace
    from persistence.tenancy import TenantContext

    workspace_id, tenant_id = workspace_with_data

    TenantContext.set_tenant(tenant_id)
    try:
        workspace = Workspace.objects.get(id=workspace_id)
        workspace.ai_prompts = {"context_token_budgets": {"normal": 1}}
        workspace.save()
    finally:
        TenantContext.clear_tenant()

    group = CrossCuttingToolGroup()
    result = group.execute_tool(
        "workspace.get_context",
        params={"workspace_id": str(workspace_id), "depth": "normal"},
        auth_context=auth_ctx, api_key="",
    )

    assert result.success is True
    ctx = result.data["workspace_context"]
    # Budget of 1 token forces every list key to be dropped.
    assert "requirements_list" not in ctx
    assert "architecture_list" not in ctx
    assert "tests_list" not in ctx


@pytest.mark.django_db
def test_llm_system_prompt_includes_requirements_and_architecture(workspace_with_data, auth_ctx):
    """REQ-L2-MC-004 (Phase 2, Task 4): ``workspace.llm_system_prompt`` renders
    a natural-language system prompt from the same entity data as
    ``workspace.get_context``."""
    from mcp_server.tools.cross_cutting import CrossCuttingToolGroup

    workspace_id, tenant_id = workspace_with_data
    group = CrossCuttingToolGroup()
    result = group.execute_tool(
        "workspace.llm_system_prompt",
        params={"workspace_id": str(workspace_id), "role": "developer"},
        auth_context=auth_ctx, api_key="",
    )

    assert result.success is True
    prompt = result.data["system_prompt"]
    assert isinstance(prompt, str)
    assert "Requirements" in prompt or "requirement" in prompt.lower()


@pytest.mark.django_db
def test_llm_system_prompt_missing_workspace_id_returns_validation_error(auth_ctx):
    """workspace_id is required for workspace.llm_system_prompt."""
    from mcp_server.tools.cross_cutting import CrossCuttingToolGroup

    group = CrossCuttingToolGroup()
    result = group.execute_tool(
        "workspace.llm_system_prompt",
        params={},
        auth_context=auth_ctx, api_key="",
    )

    assert result.success is False
    assert result.error_code == "VALIDATION_ERROR"


@pytest.mark.django_db
def test_llm_system_prompt_unknown_workspace_returns_not_found(auth_ctx):
    """Unknown workspace_id returns NOT_FOUND, not a raw exception."""
    import uuid

    from mcp_server.tools.cross_cutting import CrossCuttingToolGroup

    group = CrossCuttingToolGroup()
    result = group.execute_tool(
        "workspace.llm_system_prompt",
        params={"workspace_id": str(uuid.uuid4())},
        auth_context=auth_ctx, api_key="",
    )

    assert result.success is False
    assert result.error_code == "NOT_FOUND"


@pytest.mark.django_db
def test_llm_system_prompt_role_is_label_only_does_not_filter_data(workspace_with_data, auth_ctx):
    """REQ-L2-MC-004 (Phase 2, Task 4): ``role`` in workspace.llm_system_prompt
    is echoed as a text label only ("Du bist als {role} unterwegs") and never
    filters the underlying data. The requirements and architecture sections
    must be identical regardless of role."""
    from mcp_server.tools.cross_cutting import CrossCuttingToolGroup

    workspace_id, tenant_id = workspace_with_data
    group = CrossCuttingToolGroup()

    result_dev = group.execute_tool(
        "workspace.llm_system_prompt",
        params={"workspace_id": str(workspace_id), "role": "developer"},
        auth_context=auth_ctx, api_key="",
    )
    result_tester = group.execute_tool(
        "workspace.llm_system_prompt",
        params={"workspace_id": str(workspace_id), "role": "tester"},
        auth_context=auth_ctx, api_key="",
    )

    assert result_dev.success is True
    assert result_tester.success is True

    prompt_dev = result_dev.data["system_prompt"]
    prompt_tester = result_tester.data["system_prompt"]

    # Compare the substantive data lines only: section headings are localised
    # (issue #1997), so splitting on one fixed German heading is not stable.
    def _data_lines(prompt: str) -> list[str]:
        return [line for line in prompt.splitlines() if line.startswith("- [")]

    assert _data_lines(prompt_dev) == _data_lines(prompt_tester), (
        "Requirements and architecture data must be identical regardless of role"
    )
    assert _data_lines(prompt_dev), "the fixture has at least one active requirement"

    # The role is echoed as a label only, in the workspace's resolved language.
    from application.ai_language import system_prompt_text

    assert system_prompt_text(workspace_id)["role"].format(role="developer") in prompt_dev
    assert system_prompt_text(workspace_id)["role"].format(role="tester") in prompt_tester


@pytest.mark.django_db
def test_llm_system_prompt_follows_resolved_ai_language(tenant_workspace_ctx):
    """#1997/#2030: the system prompt text follows the S7 language seam
    (explicit ``ai_language`` -> ``Workspace.language`` -> English) instead of
    being hardcoded German."""
    from application.ai_language import system_prompt_text
    from mcp_server.tools.cross_cutting import CrossCuttingToolGroup
    from persistence.models import AiLanguage, Workspace

    tenant, workspace, ctx = tenant_workspace_ctx
    group = CrossCuttingToolGroup()

    def _prompt() -> str:
        result = group.execute_tool(
            "workspace.llm_system_prompt",
            params={"workspace_id": str(workspace.id)},
            auth_context=ctx,
            api_key="",
        )
        assert result.success is True
        return result.data["system_prompt"]

    # Default workspace: ai_language=auto, content language=en -> English.
    prompt_en = _prompt()
    en = system_prompt_text(workspace.id)
    assert en["working_on"].format(project=workspace.name) in prompt_en
    assert en["active_requirements"] in prompt_en
    assert "Du arbeitest am Projekt" not in prompt_en

    # An explicit German override wins over the English content language.
    TenantContext.set_tenant(tenant.id)
    try:
        Workspace.objects.filter(id=workspace.id).update(
            ai_language=AiLanguage.DE
        )
    finally:
        TenantContext.clear_tenant()
    prompt_de = _prompt()
    de = system_prompt_text(workspace.id)
    assert de["working_on"].format(project=workspace.name) in prompt_de
    assert de["active_requirements"] in prompt_de
    assert "You are working on project" not in prompt_de


# ---------------------------------------------------------------------------
# context.change_impact (Phase 2, Task 6)
# ---------------------------------------------------------------------------


@pytest.fixture
def entity_with_traces(tenant_workspace_ctx):
    """A Requirement anchor with one verifying TestCase (VERIFIES TraceLink),
    for ``context.change_impact`` tests. Returns (entity_id, entity_type,
    workspace_id)."""
    from application.requirement_service import RequirementService
    from application.test_service import TestService
    from application.trace_link_service import TraceLinkService
    from traceability.types import LinkType

    tenant, workspace, ctx = tenant_workspace_ctx
    _ensure_workflow(tenant, workspace, "standard", "Requirement")
    _ensure_workflow(tenant, workspace, "standard", "TestCase")

    req_svc = RequirementService()
    requirement = req_svc.create_requirement(
        workspace_id=workspace.id, title="Anchor Requirement", ctx=ctx
    )

    test_svc = TestService()
    test_case = test_svc.create_test_case(
        workspace_id=workspace.id, title="Verifying Test", ctx=ctx
    )

    trace_svc = TraceLinkService()
    trace_svc.create_trace_link(
        source_id=test_case.artifact_id,
        target_id=requirement.artifact_id,
        link_type=LinkType.VERIFIES.value,
        ctx=ctx,
    )

    return requirement.id, "Requirement", workspace.id


@pytest.mark.django_db
def test_change_impact_returns_affected_entities(entity_with_traces, auth_ctx):
    from mcp_server.tools.cross_cutting import CrossCuttingToolGroup

    entity_id, entity_type, workspace_id = entity_with_traces
    group = CrossCuttingToolGroup()

    result = group.execute_tool(
        "context.change_impact",
        params={
            "entity_id": str(entity_id),
            "entity_type": entity_type,
            "change_description": "Renaming this field to improve clarity",
        },
        auth_context=auth_ctx, api_key="",
    )

    assert result.success is True
    assert "affected_entities" in result.data
    assert isinstance(result.data["affected_entities"], list)
    assert result.data["change_description"] == "Renaming this field to improve clarity"

    affected = result.data["affected_entities"]
    assert len(affected) == 1
    entry = affected[0]
    assert entry["entity_type"] == "TestCase"
    assert entry["title"] == "Verifying Test"
    assert entry["link_type"] == "verifies"
    assert entry["relation"] == "upstream"
    assert "likely_affected" in entry
    assert "rationale" in entry


def test_change_impact_prompt_explains_trace_direction():
    """#2037: the ranking prompt must teach the LLM that 'upstream' is a trace
    direction, not a hierarchy level -- otherwise a 'refines' child (upstream of
    its parent) gets mislabeled 'higher-level'. The wire field 'relation' stays
    the raw direction ('upstream'); only the prompt wording changes."""
    from unittest.mock import patch

    from mcp_server.tools import cross_cutting

    candidates = [
        {
            "id": "child-1",
            "entity_type": "ArchitectureElement",
            "title": "Detailed child",
            "link_type": "refines",
            "relation": "upstream",
        }
    ]
    with patch.object(
        cross_cutting, "_complete_change_impact", return_value="[]"
    ) as complete:
        result = cross_cutting.CrossCuttingToolGroup()._rank_change_impact_candidates(
            candidates, "change"
        )

    prompt = complete.call_args.args[0]
    assert "trace direction, NOT hierarchy level" in prompt
    assert "neighbour points at the anchor" in prompt
    assert "anchor points at the neighbour" in prompt
    assert "'refines' links point from the more detailed child" in prompt
    assert "does NOT mean 'higher-level'" in prompt
    # Wire contract unchanged: relation is still the raw trace direction.
    assert result[0]["relation"] == "upstream"


def test_change_impact_provider_call_carries_the_resolved_timeout(settings):
    """Issue #2333: the free-form call hands the provider the T2 budget.

    Without it the provider fell back to its 30 s config default, so a
    context-graph annotation over a large graph was cut off long before the
    application budget was spent.
    """
    from unittest.mock import MagicMock, patch

    from mcp_server.tools import cross_cutting

    settings.LLM_SYNC_TIMEOUT_SECONDS = 60
    settings.LLM_LONG_RUNNING_TIMEOUT_SECONDS = 180
    provider = MagicMock()
    provider.complete.return_value = "[]"

    with patch("llm_adapter.providers.get_provider", return_value=provider):
        assert (
            cross_cutting._complete_change_impact("prompt", context={"k": "v"})
            == "[]"
        )

    assert provider.complete.call_args.kwargs["timeout"] == 60.0


@pytest.mark.django_db
def test_change_impact_requires_entity_id_and_type(auth_ctx):
    from mcp_server.tools.cross_cutting import CrossCuttingToolGroup

    group = CrossCuttingToolGroup()
    result = group.execute_tool(
        "context.change_impact", params={}, auth_context=auth_ctx, api_key=""
    )
    assert result.success is False
    assert result.error_code == "VALIDATION_ERROR"


@pytest.mark.django_db
def test_change_impact_rejects_unknown_entity_type(auth_ctx):
    import uuid

    from mcp_server.tools.cross_cutting import CrossCuttingToolGroup

    group = CrossCuttingToolGroup()
    result = group.execute_tool(
        "context.change_impact",
        params={"entity_id": str(uuid.uuid4()), "entity_type": "Diagram"},
        auth_context=auth_ctx, api_key="",
    )
    assert result.success is False
    assert result.error_code == "VALIDATION_ERROR"


@pytest.mark.django_db
def test_change_impact_not_found_for_unknown_entity(auth_ctx):
    import uuid

    from mcp_server.tools.cross_cutting import CrossCuttingToolGroup

    group = CrossCuttingToolGroup()
    result = group.execute_tool(
        "context.change_impact",
        params={"entity_id": str(uuid.uuid4()), "entity_type": "Requirement"},
        auth_context=auth_ctx, api_key="",
    )
    assert result.success is False
    assert result.error_code == "NOT_FOUND"


@pytest.mark.django_db
def test_change_impact_excludes_outdated_neighbour_by_default(entity_with_traces, auth_ctx):
    """The verifying TestCase must not appear once outdate()'d, unless
    ``include_outdated=True`` is passed — mirrors
    ``context.test_coverage``'s ``include_outdated`` contract."""
    from mcp_server.tools.cross_cutting import CrossCuttingToolGroup
    from mcp_server.tools.tests import McpTestToolGroup

    entity_id, entity_type, workspace_id = entity_with_traces

    group = CrossCuttingToolGroup()
    baseline = group.execute_tool(
        "context.change_impact",
        params={"entity_id": str(entity_id), "entity_type": entity_type},
        auth_context=auth_ctx, api_key="",
    )
    assert len(baseline.data["affected_entities"]) == 1
    test_case_id = baseline.data["affected_entities"][0]["id"]

    tests_group = McpTestToolGroup()
    outdate_result = tests_group.execute_tool(
        "test.outdate",
        params={"id": test_case_id, "reason": "obsolete"},
        auth_context=auth_ctx, api_key="",
    )
    assert outdate_result.success is True

    result_default = group.execute_tool(
        "context.change_impact",
        params={"entity_id": str(entity_id), "entity_type": entity_type},
        auth_context=auth_ctx, api_key="",
    )
    assert result_default.success is True
    assert result_default.data["affected_entities"] == []

    result_incl = group.execute_tool(
        "context.change_impact",
        params={
            "entity_id": str(entity_id),
            "entity_type": entity_type,
            "include_outdated": True,
        },
        auth_context=auth_ctx, api_key="",
    )
    assert result_incl.success is True
    assert len(result_incl.data["affected_entities"]) == 1


def test_change_impact_is_not_a_write_tool():
    """Read-only tool (REQ-L2-MC-012: read operations produce no audit entry
    and must not require write-RBAC)."""
    from mcp_server.tool_registry import _WRITE_TOOL_PREFIXES

    assert "context.change_impact" not in _WRITE_TOOL_PREFIXES


@pytest.fixture
def architecture_parent_with_child(tenant_workspace_ctx):
    """A parent ArchitectureElement with one direct decomposition child
    (plain FK ``parent``/``children`` tree, NOT a TraceLink) for
    ``context.change_impact``'s ArchitectureElement children-walk tests.
    Returns (parent_id, child_id, workspace_id)."""
    from application.architecture_service import ArchitectureService

    tenant, workspace, ctx = tenant_workspace_ctx
    _ensure_workflow(tenant, workspace, "standard", "ArchitectureElement")

    svc = ArchitectureService()
    parent = svc.create_architecture_element(
        workspace_id=workspace.id, title="Parent Element", ctx=ctx
    )
    child = svc.create_architecture_element(
        workspace_id=workspace.id, title="Child Element", ctx=ctx, parent_id=parent.id
    )

    return parent.id, child.id, workspace.id


@pytest.mark.django_db
def test_change_impact_includes_architecture_element_child_via_fk_tree(
    architecture_parent_with_child, auth_ctx
):
    """The ArchitectureElement decomposition tree is a plain FK
    ``parent``/``children`` relation (no TraceLink) — ``context.change_impact``
    must walk it separately from the TraceLink graph (see docstring of
    ``_handle_change_impact``)."""
    from mcp_server.tools.cross_cutting import CrossCuttingToolGroup

    parent_id, child_id, workspace_id = architecture_parent_with_child
    group = CrossCuttingToolGroup()

    result = group.execute_tool(
        "context.change_impact",
        params={"entity_id": str(parent_id), "entity_type": "ArchitectureElement"},
        auth_context=auth_ctx, api_key="",
    )

    assert result.success is True
    affected = result.data["affected_entities"]
    assert len(affected) == 1
    entry = affected[0]
    assert entry["id"] == str(child_id)
    assert entry["entity_type"] == "ArchitectureElement"
    assert entry["title"] == "Child Element"
    assert entry["link_type"] == "decomposes"
    assert entry["relation"] == "child"


@pytest.mark.django_db
def test_change_impact_excludes_outdated_architecture_element_child_by_default(
    architecture_parent_with_child, auth_ctx
):
    """An outdate()'d ArchitectureElement child must not appear in
    ``affected_entities`` by default, but must appear with
    ``include_outdated=True`` — mirrors ``test_change_impact_excludes_
    outdated_neighbour_by_default``, but exercises the FK children-walk's
    own ``outdated_item_ids()``-based filter (the mechanism that caused
    Critical findings in Phase 0/Phase 1)."""
    from application.architecture_service import ArchitectureService
    from mcp_server.tools.architecture import ArchitectureToolGroup
    from mcp_server.tools.cross_cutting import CrossCuttingToolGroup

    parent_id, child_id, workspace_id = architecture_parent_with_child

    arch_group = ArchitectureToolGroup(service=ArchitectureService())
    outdate_result = arch_group._handle_outdate(
        params={"id": str(child_id), "reason": "obsolete"},
        auth_context=auth_ctx, api_key="",
    )
    assert outdate_result.success is True

    group = CrossCuttingToolGroup()

    result_default = group.execute_tool(
        "context.change_impact",
        params={"entity_id": str(parent_id), "entity_type": "ArchitectureElement"},
        auth_context=auth_ctx, api_key="",
    )
    assert result_default.success is True
    assert result_default.data["affected_entities"] == []

    result_incl = group.execute_tool(
        "context.change_impact",
        params={
            "entity_id": str(parent_id),
            "entity_type": "ArchitectureElement",
            "include_outdated": True,
        },
        auth_context=auth_ctx, api_key="",
    )
    assert result_incl.success is True
    affected = result_incl.data["affected_entities"]
    assert len(affected) == 1
    assert affected[0]["id"] == str(child_id)


# ---------------------------------------------------------------------------
# traceability.create_link (fix #121) — generic TraceLink MCP write tool.
# ---------------------------------------------------------------------------


@pytest.fixture
def two_requirements(workspace_with_data, auth_ctx):
    """Two Requirements in the same workspace, ready to be linked."""
    from application.requirement_service import RequirementService

    workspace_id, _tenant_id = workspace_with_data
    svc = RequirementService()
    source = svc.create_requirement(
        workspace_id=workspace_id, title="Source Req", ctx=auth_ctx
    )
    target = svc.create_requirement(
        workspace_id=workspace_id, title="Target Req", ctx=auth_ctx
    )
    return source, target


def test_create_link_creates_trace_link(two_requirements, auth_ctx):
    from mcp_server.tools.cross_cutting import CrossCuttingToolGroup
    from traceability.types import LinkType

    source, target = two_requirements
    group = CrossCuttingToolGroup()

    result = group.execute_tool(
        "traceability.create_link",
        params={
            "source_id": str(source.id),
            "target_id": str(target.id),
            "link_type": LinkType.DERIVES_FROM.value,
        },
        auth_context=auth_ctx,
        api_key="x",
    )

    assert result.success is True
    assert result.data["trace_link"]["source_id"] == str(source.id)
    assert result.data["trace_link"]["target_id"] == str(target.id)
    assert result.data["trace_link"]["link_type"] == LinkType.DERIVES_FROM.value


def test_create_link_accepts_suggest_links_compatible_aliases(two_requirements, auth_ctx):
    """source_artifact_id/artifact_id must be accepted as source_id/target_id
    aliases so a traceability.suggest_links suggestion can be fed straight
    into traceability.create_link (fix #121)."""
    from mcp_server.tools.cross_cutting import CrossCuttingToolGroup
    from traceability.types import LinkType

    source, target = two_requirements
    group = CrossCuttingToolGroup()

    result = group.execute_tool(
        "traceability.create_link",
        params={
            # Field names as produced by suggest_links' LinkSuggestion /
            # LinkCandidate DTOs, not source_id/target_id.
            "source_artifact_id": str(source.id),
            "artifact_id": str(target.id),
            "link_type": LinkType.DERIVES_FROM.value,
        },
        auth_context=auth_ctx,
        api_key="x",
    )

    assert result.success is True
    assert result.data["trace_link"]["source_id"] == str(source.id)
    assert result.data["trace_link"]["target_id"] == str(target.id)


def test_create_link_rejects_invalid_link_type(two_requirements, auth_ctx):
    from mcp_server.tools.cross_cutting import CrossCuttingToolGroup

    source, target = two_requirements
    group = CrossCuttingToolGroup()

    result = group.execute_tool(
        "traceability.create_link",
        params={
            "source_id": str(source.id),
            "target_id": str(target.id),
            "link_type": "not-a-real-type",
        },
        auth_context=auth_ctx,
        api_key="x",
    )

    assert result.success is False
    assert result.error_code == "VALIDATION_ERROR"


def test_create_link_requires_source_and_target(auth_ctx):
    from mcp_server.tools.cross_cutting import CrossCuttingToolGroup
    from traceability.types import LinkType

    group = CrossCuttingToolGroup()

    result = group.execute_tool(
        "traceability.create_link",
        params={"link_type": LinkType.DERIVES_FROM.value},
        auth_context=auth_ctx,
        api_key="x",
    )

    assert result.success is False
    assert result.error_code == "VALIDATION_ERROR"


def test_create_link_is_a_write_tool():
    """RBAC (#99 fail-closed default) must gate this tool like architecture.link."""
    from mcp_server.tool_registry import _READ_ONLY_TOOL_NAMES, _WRITE_TOOL_PREFIXES

    assert "traceability.create_link" in _WRITE_TOOL_PREFIXES


# ---------------------------------------------------------------------------
# workspace.list (Issue #362)
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_workspace_list_returns_id_name_description(tenant_workspace_ctx):
    """workspace.list returns {id, name, description} for the caller's tenant."""
    from mcp_server.tools.cross_cutting import CrossCuttingToolGroup
    from persistence.models import Workspace

    tenant, workspace, ctx = tenant_workspace_ctx
    TenantContext.set_tenant(tenant.id)
    try:
        workspace.description = "First workspace"
        workspace.save(update_fields=["description"])
    finally:
        TenantContext.clear_tenant()

    group = CrossCuttingToolGroup()
    result = group.execute_tool(
        "workspace.list", params={}, auth_context=ctx, api_key=""
    )

    assert result.success is True
    assert result.data["count"] == 1
    entry = result.data["workspaces"][0]
    assert entry == {
        "id": str(workspace.id),
        "name": workspace.name,
        "description": "First workspace",
    }


@pytest.mark.django_db
def test_workspace_list_is_tenant_isolated(tenant_workspace_ctx):
    """A caller from tenant A must not see tenant B's workspaces."""
    from mcp_server.tools.cross_cutting import CrossCuttingToolGroup

    tenant_a, workspace_a, ctx_a = tenant_workspace_ctx
    _, workspace_b, _ = _make_tenant_workspace_ctx("cross-cutting-ctx-b")

    group = CrossCuttingToolGroup()
    result = group.execute_tool(
        "workspace.list", params={}, auth_context=ctx_a, api_key=""
    )

    assert result.success is True
    ids = {entry["id"] for entry in result.data["workspaces"]}
    assert str(workspace_a.id) in ids
    assert str(workspace_b.id) not in ids


@pytest.mark.django_db
def test_workspace_list_excludes_inactive_by_default(tenant_workspace_ctx):
    """Closed (is_active=False) workspaces are hidden unless include_inactive=true."""
    from mcp_server.tools.cross_cutting import CrossCuttingToolGroup
    from persistence.models import Workspace

    tenant, workspace, ctx = tenant_workspace_ctx
    TenantContext.set_tenant(tenant.id)
    try:
        closed = Workspace.objects.create(
            tenant=tenant, name="closed-ws", is_active=False
        )
        # #2341: visibility is readability first; a closed workspace is only
        # listable (with include_inactive) when the caller may read it.
        from auth_tenancy.models import UserRole

        UserRole.objects.create(
            tenant=tenant, user_id=ctx.user_id, workspace=closed, role="editor"
        )
    finally:
        TenantContext.clear_tenant()

    group = CrossCuttingToolGroup()

    result = group.execute_tool(
        "workspace.list", params={}, auth_context=ctx, api_key=""
    )
    ids = {entry["id"] for entry in result.data["workspaces"]}
    assert str(closed.id) not in ids
    assert str(workspace.id) in ids

    result_incl = group.execute_tool(
        "workspace.list",
        params={"include_inactive": True},
        auth_context=ctx,
        api_key="",
    )
    ids_incl = {entry["id"] for entry in result_incl.data["workspaces"]}
    assert str(closed.id) in ids_incl
    assert str(workspace.id) in ids_incl


@pytest.mark.django_db
def test_workspace_list_is_readable_set_and_tenant_admin_sees_all(tenant_workspace_ctx):
    """#2341: same readable set as REST; tenant-admin needs no UserRole.

    A second workspace of the SAME tenant without a role for the caller is
    hidden; a ``TenantRole(admin)`` elevates the caller to the whole tenant.
    """
    from auth_tenancy.models import TenantRole
    from mcp_server.tools.cross_cutting import CrossCuttingToolGroup
    from persistence.models import Workspace

    tenant, workspace, ctx = tenant_workspace_ctx
    TenantContext.set_tenant(tenant.id)
    try:
        other = Workspace.objects.create(tenant=tenant, name="other-ws")
    finally:
        TenantContext.clear_tenant()

    group = CrossCuttingToolGroup()
    result = group.execute_tool(
        "workspace.list", params={}, auth_context=ctx, api_key=""
    )
    assert {entry["id"] for entry in result.data["workspaces"]} == {str(workspace.id)}

    TenantContext.set_tenant(tenant.id)
    try:
        TenantRole.objects.create(
            tenant=tenant, user_id=ctx.user_id, role=TenantRole.ROLE_ADMIN
        )
    finally:
        TenantContext.clear_tenant()

    result_admin = group.execute_tool(
        "workspace.list", params={}, auth_context=ctx, api_key=""
    )
    assert {entry["id"] for entry in result_admin.data["workspaces"]} == {
        str(workspace.id),
        str(other.id),
    }


@pytest.mark.django_db
def test_workspace_list_excludes_a_suspended_role(tenant_workspace_ctx):
    """#2341: suspension removes read authority from the list."""
    from django.utils import timezone

    from auth_tenancy.models import UserRole
    from mcp_server.tools.cross_cutting import CrossCuttingToolGroup

    tenant, _workspace, ctx = tenant_workspace_ctx
    TenantContext.set_tenant(tenant.id)
    try:
        UserRole.objects.filter(user_id=ctx.user_id).update(
            suspended_at=timezone.now()
        )
    finally:
        TenantContext.clear_tenant()

    result = CrossCuttingToolGroup().execute_tool(
        "workspace.list", params={}, auth_context=ctx, api_key=""
    )

    assert result.success is True
    assert result.data["workspaces"] == []


def test_workspace_list_is_read_only():
    """workspace.list must be exempt from the fail-closed WRITE default (#99)."""
    from mcp_server.tool_registry import _READ_ONLY_TOOL_NAMES, _WRITE_TOOL_PREFIXES

    assert "workspace.list" in _READ_ONLY_TOOL_NAMES
    assert "workspace.list" not in _WRITE_TOOL_PREFIXES


# ---------------------------------------------------------------------------
# I1 (Codeberg #353 final review): 'diagram-ref' must never be manually
# createable via traceability.create_link — it is reconciler-owned
# (diagram.traceability_connector.sync_node_links) and would be silently
# deleted on the diagram's next node_graph save.
# ---------------------------------------------------------------------------

def test_traceability_create_link_schema_excludes_diagram_ref():
    """Task 21: the published schema no longer offers an enum at all -- the
    discoverability half of I1 moved to ``link_type.list`` (spec section
    4.1: a per-tenant enum would make the ``tools/list`` manifest
    tenant-specific). 'diagram-ref' exclusion is now enforced purely
    server-side via the catalog's ``manual_creatable`` flag -- see
    ``test_traceability_create_link_rejects_diagram_ref`` below for the
    enforcement half, which is unchanged."""
    from mcp_server.tools.cross_cutting import CrossCuttingToolGroup

    schema = next(
        s
        for s in CrossCuttingToolGroup._TOOL_SCHEMAS
        if s["name"] == "traceability.create_link"
    )
    link_type_prop = schema["inputSchema"]["properties"]["link_type"]
    assert link_type_prop["type"] == "string"
    assert "enum" not in link_type_prop


@pytest.mark.django_db
def test_traceability_create_link_rejects_diagram_ref(tenant_workspace_ctx):
    """Enforcement half of I1: even if a caller passes 'diagram-ref' directly
    (bypassing the schema enum), the tool must reject it with a clear
    VALIDATION_ERROR rather than creating a link the reconciler will later
    delete without explanation."""
    from application.requirement_service import RequirementService
    from mcp_server.tools.cross_cutting import CrossCuttingToolGroup

    tenant, workspace, ctx = tenant_workspace_ctx
    _ensure_workflow(tenant, workspace, "standard", "Requirement")

    req_svc = RequirementService()
    req_a = req_svc.create_requirement(workspace_id=workspace.id, title="A", ctx=ctx)
    req_b = req_svc.create_requirement(workspace_id=workspace.id, title="B", ctx=ctx)

    group = CrossCuttingToolGroup()
    result = group.execute_tool(
        "traceability.create_link",
        params={
            "source_id": str(req_a.id),
            "target_id": str(req_b.id),
            "link_type": "diagram-ref",
        },
        auth_context=ctx,
        api_key="",
    )

    assert result.success is False
    assert result.error_code == "VALIDATION_ERROR"

    from persistence.models import TraceLink
    from traceability.types import LinkType

    assert not TraceLink.objects.filter(
        source_id=req_a.artifact_id,
        target_id=req_b.artifact_id,
        link_type=LinkType.DIAGRAM_REF,
    ).exists()


# ---------------------------------------------------------------------------
# R2S-003 — context.change_impact flag on/off equivalence (real DB)
# ---------------------------------------------------------------------------


def _impact_snapshot(result) -> str:
    """Deterministic JSON snapshot of a change-impact ``ToolResult``."""
    import json

    return json.dumps(
        {
            "success": result.success,
            "data": result.data,
            "error_code": result.error_code,
            "message": result.message,
        },
        sort_keys=True,
        default=str,
    )


@pytest.mark.django_db
def test_change_impact_flag_equivalence_trace_neighbours(
    entity_with_traces, auth_ctx
):
    """Both flag paths return an identical payload for a TraceLink anchor."""
    from mcp_server.tools.cross_cutting import CrossCuttingToolGroup

    entity_id, entity_type, _workspace_id = entity_with_traces
    group = CrossCuttingToolGroup()
    params = {
        "entity_id": str(entity_id),
        "entity_type": entity_type,
        "change_description": "Renaming this field to improve clarity",
    }

    with override_settings(MCP_SERVICE_BACKED_QUERIES=False):
        legacy = _impact_snapshot(
            group.execute_tool(
                "context.change_impact",
                params=params,
                auth_context=auth_ctx,
                api_key="",
            )
        )
    with override_settings(MCP_SERVICE_BACKED_QUERIES=True):
        backed = _impact_snapshot(
            group.execute_tool(
                "context.change_impact",
                params=params,
                auth_context=auth_ctx,
                api_key="",
            )
        )
    assert legacy == backed
    assert "Verifying Test" in legacy


@pytest.mark.django_db
def test_change_impact_flag_equivalence_architecture_children(
    architecture_parent_with_child, auth_ctx
):
    """Both flag paths return an identical payload for the FK child walk."""
    from mcp_server.tools.cross_cutting import CrossCuttingToolGroup

    parent_id, _child_id, _workspace_id = architecture_parent_with_child
    group = CrossCuttingToolGroup()
    params = {
        "entity_id": str(parent_id),
        "entity_type": "ArchitectureElement",
    }

    with override_settings(MCP_SERVICE_BACKED_QUERIES=False):
        legacy = _impact_snapshot(
            group.execute_tool(
                "context.change_impact",
                params=params,
                auth_context=auth_ctx,
                api_key="",
            )
        )
    with override_settings(MCP_SERVICE_BACKED_QUERIES=True):
        backed = _impact_snapshot(
            group.execute_tool(
                "context.change_impact",
                params=params,
                auth_context=auth_ctx,
                api_key="",
            )
        )
    assert legacy == backed
    assert "Child Element" in legacy
