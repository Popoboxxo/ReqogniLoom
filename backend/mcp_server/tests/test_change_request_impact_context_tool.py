"""S2.5 — MCP parity of the change-request impact reads.

Spec 2026-11-28 §4.6 / AC-13: ``change_request.impact_context``,
``change_request.impact_findings`` and ``change_request.impact_run`` must return
the same fields, the same warning codes and the same error codes as their REST
twins, be read-only, and require ``workspace_id`` in the published schema (so
the dispatch RBAC gate narrows the caller to that workspace).
"""
from __future__ import annotations

import uuid
from typing import Any

import pytest
from django.utils import timezone

from auth_tenancy.context import AuthContext, AuthMethod
from auth_tenancy.models import ROLE_ADMIN, ROLE_VIEWER, UserRole
from mcp_server.tools.change_request import ChangeRequestToolGroup
from persistence.models import (
    Artifact,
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

pytestmark = pytest.mark.django_db

_API_KEY = "reqlo_testkey_impact_ctx_s2"


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _clear_tenant():
    yield
    TenantContext.clear_tenant()


@pytest.fixture
def tenant() -> Tenant:
    return Tenant.objects.create(
        name="impact-mcp", slug=f"impact-mcp-{uuid.uuid4().hex[:8]}"
    )


@pytest.fixture
def workspace(tenant: Tenant) -> Workspace:
    TenantContext.set_tenant(tenant.id)
    try:
        return Workspace.objects.create(
            tenant=tenant, name="MCP WS", preset={"name": "extended"}
        )
    finally:
        TenantContext.clear_tenant()


@pytest.fixture
def user(tenant: Tenant) -> User:
    return User.objects.create(
        username=f"mcp-{uuid.uuid4().hex[:8]}",
        email=f"mcp-{uuid.uuid4().hex[:8]}@t.test",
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
        auth_method=AuthMethod.API_KEY,
        api_key_id=uuid.uuid4(),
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
            change_reason="mcp test",
        )
    finally:
        TenantContext.clear_tenant()


@pytest.fixture
def cr_fixture(tenant, workspace):
    TenantContext.set_tenant(tenant.id)
    try:
        cr = ChangeRequest.objects.create(
            tenant=tenant, workspace_id=workspace.id, title="MCP CR"
        )
    finally:
        TenantContext.clear_tenant()

    root = _requirement(tenant, workspace, "Root", "REQ-L1-800")
    TenantContext.set_tenant(tenant.id)
    try:
        ChangeRequestAffectedItem.objects.create(
            tenant=tenant, change_request=cr, item_id=str(root.artifact_id)
        )
        run = ChangeImpactRun.objects.create(
            tenant=tenant,
            change_request=cr,
            workspace_id=workspace.id,
            status="completed",
            finished_at=timezone.now(),
            node_count=2,
        )
    finally:
        TenantContext.clear_tenant()

    for index in range(3):
        target = _requirement(tenant, workspace, f"T{index}", f"REQ-L1-81{index}")
        TenantContext.set_tenant(tenant.id)
        try:
            ChangeImpactFinding.objects.create(
                tenant=tenant,
                run=run,
                artifact_id=str(target.artifact_id),
                entity_type="Requirement",
                hop_distance=1,
                weight="0.7000",
                severity="warning",
                origin="deterministic",
                via_link_types=["verifies"],
            )
        finally:
            TenantContext.clear_tenant()
    return cr, run, root


@pytest.fixture
def group() -> ChangeRequestToolGroup:
    return ChangeRequestToolGroup()


def _call(group, tool: str, params: dict[str, Any], ctx: AuthContext):
    TenantContext.set_tenant(ctx.tenant_id)
    try:
        return group.execute_tool(tool, params, ctx, _API_KEY)
    finally:
        TenantContext.clear_tenant()


def _schema(group, name: str) -> dict[str, Any]:
    for schema in group.get_tool_schemas():
        if schema["name"] == name:
            return schema
    raise AssertionError(f"{name} is not published")


# ---------------------------------------------------------------------------
# Schema / registration
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "tool",
    [
        "change_request.impact_context",
        "change_request.impact_findings",
        "change_request.impact_run",
    ],
)
def test_workspace_id_is_required(group, tool):
    schema = _schema(group, tool)
    assert "workspace_id" in (schema["inputSchema"].get("required") or [])
    assert "id" in (schema["inputSchema"]["properties"])


def test_the_three_reads_are_classified_read_only():
    from mcp_server.tool_registry import _READ_ONLY_TOOL_NAMES

    assert {
        "change_request.impact_context",
        "change_request.impact_findings",
        "change_request.impact_run",
    } <= _READ_ONLY_TOOL_NAMES


# ---------------------------------------------------------------------------
# impact_context
# ---------------------------------------------------------------------------


def test_impact_context_returns_the_dto(group, ctx, workspace, cr_fixture):
    cr, _run, root = cr_fixture
    result = _call(
        group,
        "change_request.impact_context",
        {"id": str(cr.id), "workspace_id": str(workspace.id)},
        ctx,
    )

    assert result.success is True, result.message
    assert result.data["contract_version"] == 1
    assert result.data["change_request"]["id"] == str(cr.id)
    assert result.data["findings_count"] == 3
    assert result.data["latest_analysis"]["status"] == "completed"
    assert result.data["affected_items"][0]["artifact_id"] == str(root.artifact_id)


def test_impact_context_accepts_findings_paging(group, ctx, workspace, cr_fixture):
    cr, _run, _root = cr_fixture
    result = _call(
        group,
        "change_request.impact_context",
        {
            "id": str(cr.id),
            "workspace_id": str(workspace.id),
            "findings_page": 2,
            "findings_page_size": 2,
        },
        ctx,
    )

    assert result.success is True, result.message
    assert result.data["findings_page"] == 2
    assert result.data["findings_page_size"] == 2
    assert len(result.data["findings"]) == 1
    assert result.data["findings_truncated"] is False


def test_impact_context_is_parity_with_the_service(group, ctx, workspace, cr_fixture):
    from application.change_request_impact_context_service import (
        ChangeRequestImpactContextService,
    )

    cr, _run, _root = cr_fixture
    result = _call(
        group,
        "change_request.impact_context",
        {"id": str(cr.id), "workspace_id": str(workspace.id)},
        ctx,
    )
    TenantContext.set_tenant(ctx.tenant_id)
    try:
        direct = ChangeRequestImpactContextService().build(cr.id, ctx)
    finally:
        TenantContext.clear_tenant()

    assert result.data == direct


def test_missing_workspace_id_is_a_validation_error(group, ctx, cr_fixture):
    cr, _run, _root = cr_fixture
    result = _call(
        group, "change_request.impact_context", {"id": str(cr.id)}, ctx
    )

    assert result.success is False
    assert result.error_code == "VALIDATION_ERROR"


def test_unknown_change_request_is_not_found(group, ctx, workspace):
    result = _call(
        group,
        "change_request.impact_context",
        {"id": str(uuid.uuid4()), "workspace_id": str(workspace.id)},
        ctx,
    )
    assert result.success is False
    assert result.error_code == "NOT_FOUND"


def test_undeclared_parameter_is_rejected(group, ctx, workspace, cr_fixture):
    cr, _run, _root = cr_fixture
    result = _call(
        group,
        "change_request.impact_context",
        {"id": str(cr.id), "workspace_id": str(workspace.id), "bogus": 1},
        ctx,
    )
    assert result.success is False
    assert result.error_code == "VALIDATION_ERROR"


# ---------------------------------------------------------------------------
# impact_findings
# ---------------------------------------------------------------------------


def test_impact_findings_envelope(group, ctx, workspace, cr_fixture):
    cr, _run, _root = cr_fixture
    result = _call(
        group,
        "change_request.impact_findings",
        {"id": str(cr.id), "workspace_id": str(workspace.id), "page_size": 2},
        ctx,
    )

    assert result.success is True, result.message
    body = result.data
    assert set(body) == {
        "count",
        "next",
        "previous",
        "page",
        "page_size",
        "max_page_size",
        "results",
    }
    assert body["count"] == 3
    assert len(body["results"]) == 2
    assert body["next"] == 2
    assert body["max_page_size"] == 100


def test_impact_findings_disposition_filter(group, ctx, workspace, cr_fixture):
    cr, _run, _root = cr_fixture
    result = _call(
        group,
        "change_request.impact_findings",
        {
            "id": str(cr.id),
            "workspace_id": str(workspace.id),
            "disposition": "accepted",
        },
        ctx,
    )
    assert result.success is True, result.message
    assert result.data["count"] == 0


def test_impact_findings_rejects_unknown_disposition(group, ctx, workspace, cr_fixture):
    cr, _run, _root = cr_fixture
    result = _call(
        group,
        "change_request.impact_findings",
        {
            "id": str(cr.id),
            "workspace_id": str(workspace.id),
            "disposition": "nope",
        },
        ctx,
    )
    assert result.success is False
    assert result.error_code == "VALIDATION_ERROR"


# ---------------------------------------------------------------------------
# impact_run
# ---------------------------------------------------------------------------


def test_impact_run_read(group, ctx, workspace, cr_fixture):
    cr, run, _root = cr_fixture
    result = _call(
        group,
        "change_request.impact_run",
        {
            "id": str(cr.id),
            "workspace_id": str(workspace.id),
            "run_id": str(run.id),
        },
        ctx,
    )

    assert result.success is True, result.message
    assert result.data["id"] == str(run.id)
    assert result.data["status"] == "completed"
    assert result.data["node_count"] == 2
    assert "policy" not in result.data


def test_impact_run_of_another_cr_is_not_found(group, ctx, workspace, cr_fixture):
    _cr, run, _root = cr_fixture
    other = _change_request(tenant=_cr.tenant, workspace=workspace, title="Other")
    result = _call(
        group,
        "change_request.impact_run",
        {
            "id": str(other.id),
            "workspace_id": str(workspace.id),
            "run_id": str(run.id),
        },
        ctx,
    )
    assert result.success is False
    assert result.error_code == "NOT_FOUND"


def test_impact_run_requires_run_id(group, ctx, workspace, cr_fixture):
    cr, _run, _root = cr_fixture
    result = _call(
        group,
        "change_request.impact_run",
        {"id": str(cr.id), "workspace_id": str(workspace.id)},
        ctx,
    )
    assert result.success is False
    assert result.error_code == "VALIDATION_ERROR"
