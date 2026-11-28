"""MCP parity of the manual change-impact analysis trigger (S4.9 / S5.8).

Spec 2026-11-28 §4.6 / AC-13/AC-25: ``change_request.analyze_impact`` must be
the MCP twin of ``POST /api/v1/change-requests/{id}/analyze-impact/`` — same
parameters, same response fields, same error **codes** (the dedicated
``CHANGE_IMPACT_*`` family and ``CONFLICT``, never a collapsed
``VALIDATION_ERROR``) and the same role behaviour. It is a write tool whose
published schema requires ``workspace_id``, so the dispatcher narrows the caller
to that workspace.
"""
from __future__ import annotations

import uuid
from typing import Any

import pytest
from django.conf import settings
from django.core.cache import cache
from django.test import override_settings

from audit.models import AuditEntry
from auth_tenancy.context import AuthContext, AuthMethod
from auth_tenancy.models import (
    ROLE_ADMIN,
    ROLE_APPROVER,
    ROLE_EDITOR,
    ROLE_VIEWER,
    UserRole,
)
from mcp_server.tools.change_request import ChangeRequestToolGroup
from persistence.models import (
    ChangeImpactRun,
    ChangeRequest,
    ChangeRequestAffectedItem,
    Tenant,
    TraceLink,
    User,
    Workspace,
)
from persistence.tenancy import TenantContext
from persistence.tests.factories import make_requirement, make_workspace

pytestmark = pytest.mark.django_db

_API_KEY = "reqlo_testkey_analyze_impact_s49"
_ANALYZE_SCOPE = "change_impact_analyze"


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _clear_state():
    yield
    TenantContext.clear_tenant()
    cache.clear()


@pytest.fixture
def tenant() -> Tenant:
    return Tenant.objects.create(
        name=f"analyze-mcp-{uuid.uuid4().hex[:8]}",
        slug=f"analyze-mcp-{uuid.uuid4().hex[:8]}",
    )


@pytest.fixture
def workspace(tenant: Tenant) -> Workspace:
    TenantContext.set_tenant(tenant.id)
    try:
        return make_workspace(tenant, name="Analyze MCP WS")
    finally:
        TenantContext.clear_tenant()


@pytest.fixture
def group() -> ChangeRequestToolGroup:
    return ChangeRequestToolGroup()


def _ctx(tenant: Tenant, workspace: Workspace, role: str) -> AuthContext:
    """An API-key context with exactly *role* in *workspace*."""
    TenantContext.set_tenant(tenant.id)
    try:
        user = User.objects.create(
            username=f"mcp-analyze-{role}-{uuid.uuid4().hex[:8]}",
            email=f"mcp-analyze-{role}-{uuid.uuid4().hex[:8]}@t.test",
            tenant=tenant,
        )
        UserRole.objects.create(
            tenant=tenant, user=user, workspace=workspace, role=role
        )
    finally:
        TenantContext.clear_tenant()
    return AuthContext(
        user_id=user.id,
        tenant_id=tenant.id,
        active_roles=(role,),
        auth_method=AuthMethod.API_KEY,
        api_key_id=uuid.uuid4(),
        workspace_id=workspace.id,
        scope="write",
    )


@pytest.fixture
def editor_ctx(tenant, workspace) -> AuthContext:
    return _ctx(tenant, workspace, ROLE_EDITOR)


@pytest.fixture
def viewer_ctx(tenant, workspace) -> AuthContext:
    return _ctx(tenant, workspace, ROLE_VIEWER)


@pytest.fixture
def approver_ctx(tenant, workspace) -> AuthContext:
    return _ctx(tenant, workspace, ROLE_APPROVER)


@pytest.fixture
def cr_fixture(tenant: Tenant, workspace: Workspace):
    TenantContext.set_tenant(tenant.id)
    try:
        root = make_requirement(workspace, title="MCP change-set root")
        child = make_requirement(workspace, title="MCP derived child")
        TraceLink.objects.create(
            tenant=tenant,
            source=child.artifact,
            target=root.artifact,
            link_type="derives-from",
        )
        cr = ChangeRequest.objects.create(
            tenant=tenant,
            workspace_id=workspace.id,
            title="MCP analyze CR",
            change_reason="mcp analyze test",
        )
        ChangeRequestAffectedItem.objects.create(
            tenant=tenant,
            change_request=cr,
            item_id=str(root.artifact_id),
        )
    finally:
        TenantContext.clear_tenant()
    return cr, root, child


def _call(group: ChangeRequestToolGroup, params: dict[str, Any], ctx: AuthContext):
    TenantContext.set_tenant(ctx.tenant_id)
    try:
        return group.execute_tool(
            "change_request.analyze_impact", params, ctx, _API_KEY
        )
    finally:
        TenantContext.clear_tenant()


def _schema(group: ChangeRequestToolGroup, name: str) -> dict[str, Any]:
    for schema in group.get_tool_schemas():
        if schema["name"] == name:
            return schema
    raise AssertionError(f"{name} is not published")


def _rate_limited_framework(rate: str) -> dict[str, Any]:
    """``REST_FRAMEWORK`` with the analysis scope pinned to *rate*."""
    rates = dict(settings.REST_FRAMEWORK["DEFAULT_THROTTLE_RATES"])
    rates[_ANALYZE_SCOPE] = rate
    framework = dict(settings.REST_FRAMEWORK)
    framework["DEFAULT_THROTTLE_RATES"] = rates
    return framework


# ---------------------------------------------------------------------------
# Registration / classification
# ---------------------------------------------------------------------------


class TestRegistration:
    def test_workspace_id_and_id_are_required(self, group):
        schema = _schema(group, "change_request.analyze_impact")
        required = schema["inputSchema"]["required"]
        assert set(required) == {"id", "workspace_id"}

    def test_published_parameters_match_the_rest_body(self, group):
        schema = _schema(group, "change_request.analyze_impact")
        assert set(schema["inputSchema"]["properties"]) == {
            "id",
            "workspace_id",
            "root_item_ids",
            "max_depth",
            "max_nodes",
            "include_semantic",
            "include_llm",
            "force",
            "expected_change_set_version",
        }

    def test_it_is_classified_as_a_write_tool(self):
        from mcp_server.tool_registry import ToolRegistry, _READ_ONLY_TOOL_NAMES

        assert "change_request.analyze_impact" not in _READ_ONLY_TOOL_NAMES
        assert (
            ToolRegistry()._is_write_tool("change_request.analyze_impact") is True
        )


# ---------------------------------------------------------------------------
# Success contract (REST parity)
# ---------------------------------------------------------------------------


class TestSuccess:
    def test_editor_gets_the_same_contract_as_rest(
        self, group, editor_ctx, workspace, cr_fixture
    ):
        cr, root, child = cr_fixture

        result = _call(
            group,
            {"id": str(cr.id), "workspace_id": str(workspace.id)},
            editor_ctx,
        )

        assert result.success is True, result.message
        body = result.data
        assert set(body) == {
            "run",
            "findings",
            "policy",
            "warnings",
            "summary",
            "contract_version",
        }
        assert body["contract_version"] == 1
        assert body["run"]["status"] == "completed"
        assert body["run"]["trigger"] == "manual"
        assert body["run"]["root_item_ids"] == [str(root.artifact_id)]
        assert [f["artifact_id"] for f in body["findings"]] == [
            str(child.artifact_id)
        ]
        assert set(body["findings"][0]) == {
            "artifact_id",
            "entity_type",
            "hop_distance",
            "weight",
            "severity",
            "origin",
            "via_link_types",
            "disposition",
            "gate_open",
        }
        assert body["policy"]["clamped"] == []
        assert body["warnings"] == []
        # Spec §4.5 check 6 / AC-7: the completed run generated the summary.
        assert body["summary"]["present"] is True
        assert body["summary"]["summary_run_id"] == body["run"]["id"]
        TenantContext.set_tenant(editor_ctx.tenant_id)
        try:
            cr.refresh_from_db(fields=["impact_summary", "summary_run_id"])
        finally:
            TenantContext.clear_tenant()
        assert cr.impact_summary.strip()
        assert str(cr.summary_run_id) == body["run"]["id"]

    def test_policy_ceiling_is_reported(self, group, editor_ctx, workspace, cr_fixture):
        cr, _root, _child = cr_fixture

        result = _call(
            group,
            {
                "id": str(cr.id),
                "workspace_id": str(workspace.id),
                "max_depth": 6,
                "include_llm": True,
            },
            editor_ctx,
        )

        assert result.success is True, result.message
        assert result.data["policy"]["clamped"] == ["include_llm", "max_depth"]
        assert [w["code"] for w in result.data["warnings"]] == ["policy_clamped"]

    def test_it_writes_the_impact_analyze_audit_entry(
        self, group, editor_ctx, tenant, workspace, cr_fixture
    ):
        cr, _root, _child = cr_fixture

        result = _call(
            group,
            {"id": str(cr.id), "workspace_id": str(workspace.id)},
            editor_ctx,
        )

        assert result.success is True, result.message
        entry = (
            AuditEntry.unscoped.filter(entity_id=cr.id, op="impact.analyze")
            .latest("timestamp")
        )
        assert entry.details["run_id"] == result.data["run"]["id"]
        # The MCP entry is enriched with its tool name instead of a second row.
        assert entry.client_name == "change_request.analyze_impact"
        assert (
            AuditEntry.unscoped.filter(
                entity_id=cr.id, op="impact.analyze"
            ).count()
            == 1
        )


# ---------------------------------------------------------------------------
# Error codes (dedicated, never VALIDATION_ERROR)
# ---------------------------------------------------------------------------


class TestErrorCodes:
    def test_viewer_is_denied(self, group, viewer_ctx, workspace, cr_fixture):
        cr, _root, _child = cr_fixture

        result = _call(
            group,
            {"id": str(cr.id), "workspace_id": str(workspace.id)},
            viewer_ctx,
        )

        assert result.success is False
        assert result.error_code == "PERMISSION_DENIED"
        assert not ChangeImpactRun.unscoped.filter(change_request=cr).exists()

    def test_mismatching_workspace_is_not_found(
        self, group, editor_ctx, tenant, workspace, cr_fixture
    ):
        """A CR of another workspace is indistinguishable from a missing one."""
        cr, _root, _child = cr_fixture
        TenantContext.set_tenant(tenant.id)
        try:
            other = make_workspace(tenant, name="MCP other WS")
        finally:
            TenantContext.clear_tenant()

        result = _call(
            group,
            {"id": str(cr.id), "workspace_id": str(other.id)},
            editor_ctx,
        )

        assert result.success is False
        assert result.error_code == "NOT_FOUND"

    def test_unknown_parameter_is_rejected(self, group, editor_ctx, workspace, cr_fixture):
        cr, _root, _child = cr_fixture

        result = _call(
            group,
            {
                "id": str(cr.id),
                "workspace_id": str(workspace.id),
                "root_item_id": str(uuid.uuid4()),
            },
            editor_ctx,
        )

        assert result.success is False
        assert result.error_code == "VALIDATION_ERROR"

    def test_editor_may_not_force(self, group, editor_ctx, workspace, cr_fixture):
        cr, _root, _child = cr_fixture

        result = _call(
            group,
            {
                "id": str(cr.id),
                "workspace_id": str(workspace.id),
                "force": True,
            },
            editor_ctx,
        )

        assert result.success is False
        assert result.error_code == "PERMISSION_DENIED"
        assert not ChangeImpactRun.unscoped.filter(change_request=cr).exists()

    def test_admin_may_force(self, group, tenant, workspace, cr_fixture):
        cr, _root, _child = cr_fixture
        ctx = _ctx(tenant, workspace, ROLE_ADMIN)

        result = _call(
            group,
            {
                "id": str(cr.id),
                "workspace_id": str(workspace.id),
                "force": True,
            },
            ctx,
        )

        assert result.success is True, result.message
        assert result.data["run"]["forced"] is True

    def test_force_twice_in_an_hour_is_rate_limited(
        self, group, approver_ctx, workspace, cr_fixture
    ):
        cr, _root, _child = cr_fixture
        params = {
            "id": str(cr.id),
            "workspace_id": str(workspace.id),
            "force": True,
        }

        assert _call(group, params, approver_ctx).success is True
        result = _call(group, params, approver_ctx)

        assert result.success is False
        assert result.error_code == "CHANGE_IMPACT_RATE_LIMITED"
        assert result.details["dimension"] == "force"

    def test_workspace_budget_is_enforced_for_mcp(
        self, group, tenant, workspace, cr_fixture
    ):
        """The workspace cap is the same counter REST charges (no MCP drift)."""
        cr, _root, _child = cr_fixture

        with override_settings(
            REST_FRAMEWORK=_rate_limited_framework("1/day")
        ):
            first = _call(
                group,
                {"id": str(cr.id), "workspace_id": str(workspace.id)},
                _ctx(tenant, workspace, ROLE_EDITOR),
            )
            second = _call(
                group,
                {"id": str(cr.id), "workspace_id": str(workspace.id)},
                _ctx(tenant, workspace, ROLE_EDITOR),
            )

        assert first.success is True, first.message
        assert second.success is False
        assert second.error_code == "CHANGE_IMPACT_RATE_LIMITED"
        assert second.details["dimension"] == "workspace"

    def test_stale_expected_version_is_a_conflict(
        self, group, editor_ctx, workspace, cr_fixture
    ):
        cr, _root, _child = cr_fixture

        result = _call(
            group,
            {
                "id": str(cr.id),
                "workspace_id": str(workspace.id),
                "expected_change_set_version": cr.version + 1,
            },
            editor_ctx,
        )

        assert result.success is False
        assert result.error_code == "CONFLICT"
        assert not ChangeImpactRun.unscoped.filter(change_request=cr).exists()

    def test_matching_expected_version_starts_the_run(
        self, group, editor_ctx, workspace, cr_fixture
    ):
        cr, _root, _child = cr_fixture

        result = _call(
            group,
            {
                "id": str(cr.id),
                "workspace_id": str(workspace.id),
                "expected_change_set_version": cr.version,
            },
            editor_ctx,
        )

        assert result.success is True, result.message
        assert result.data["run"]["status"] == "completed"


class TestSummaryGeneration:
    def test_it_writes_the_summary_the_gate_requires(
        self, group, editor_ctx, workspace, cr_fixture
    ):
        """Spec §4.5 check 6 / AC-7: MCP generates it exactly like REST."""
        cr, _root, _child = cr_fixture

        result = _call(
            group,
            {"id": str(cr.id), "workspace_id": str(workspace.id)},
            editor_ctx,
        )

        assert result.success is True, result.message
        assert result.data["summary"]["present"] is True
        assert result.data["summary"]["summary_run_id"] == result.data["run"]["id"]
        TenantContext.set_tenant(editor_ctx.tenant_id)
        try:
            cr.refresh_from_db(fields=["impact_summary", "summary_run_id"])
        finally:
            TenantContext.clear_tenant()
        assert cr.impact_summary.strip()
        assert str(cr.summary_run_id) == result.data["run"]["id"]

    def test_failed_run_does_not_write_a_summary(
        self, group, editor_ctx, workspace, cr_fixture, monkeypatch
    ):
        cr, _root, _child = cr_fixture
        monkeypatch.setattr(
            "application.change_impact_engine.capture_states",
            lambda *_args, **_kwargs: {},
        )

        result = _call(
            group,
            {"id": str(cr.id), "workspace_id": str(workspace.id)},
            editor_ctx,
        )

        assert result.success is True, result.message
        assert result.data["run"]["status"] == "failed"
        assert result.data["summary"] == {
            "present": False,
            "summary_run_id": None,
        }
        TenantContext.set_tenant(editor_ctx.tenant_id)
        try:
            cr.refresh_from_db(fields=["impact_summary", "summary_run_id"])
        finally:
            TenantContext.clear_tenant()
        assert cr.impact_summary == ""
        assert cr.summary_run_id is None
