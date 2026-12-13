"""#2437 - a workspace-fenced API key must not reach other workspaces.

The reported regression: an agent key whose ``ApiKey.workspace_ids`` names
exactly one workspace behaved like a tenant-wide key over MCP - it could read
(``requirement.query``) and write (``requirement.create``) in a foreign
workspace of the same tenant, and ``tools/list`` reported no scope filtering.

This module pins the security boundary end-to-end: a real ``ApiKey`` row, real
authentication, the real fence/RBAC gates in ``ToolRegistry.dispatch_request``.
Every assertion about a foreign workspace is paired with the home-workspace
counterpart, so a test cannot pass by over-denying everything.
"""
from __future__ import annotations

import uuid
from datetime import timedelta
from typing import Any

import pytest
from django.utils import timezone

from auth_tenancy.models import ROLE_EDITOR, UserRole
from auth_tenancy.services.authentication import AuthenticationService
from mcp_server.tool_registry import ToolRegistry
from persistence.middleware import clear_request_tenant, set_request_tenant
from persistence.models import Artifact, Requirement, Tenant, User, Workspace

pytestmark = pytest.mark.django_db

SCOPE_MESSAGE_FRAGMENT = "restricted to specific workspaces"


def _make_workspace(tenant: Tenant, name: str) -> Workspace:
    set_request_tenant(tenant.id)
    try:
        return Workspace.objects.create(tenant=tenant, name=name, preset={})
    finally:
        clear_request_tenant()


def _make_requirement(workspace: Workspace, title: str) -> Requirement:
    set_request_tenant(workspace.tenant_id)
    try:
        artifact = Artifact.objects.create(
            tenant=workspace.tenant,
            workspace=workspace,
            artifact_type="Requirement",
        )
        return Requirement.objects.create(
            tenant=workspace.tenant,
            workspace=workspace,
            artifact=artifact,
            title=title,
            description="seeded by test_mcp_workspace_fence_2437",
        )
    finally:
        clear_request_tenant()


def _dispatch(tool_name: str, params: dict[str, Any], api_key: str):
    return ToolRegistry().dispatch_request(
        tool_name=tool_name, params=params, api_key=api_key
    )


@pytest.fixture
def env() -> dict[str, Any]:
    """Tenant with workspace A (fenced, Editor) and B (foreign, no role)."""
    slug = f"e2437-{uuid.uuid4().hex[:8]}"
    tenant = Tenant.objects.create(name=f"T-{slug}", slug=slug, is_active=True)
    user = User.objects.create(
        username=f"user-{slug}", email=f"{slug}@t.test", tenant=tenant
    )
    ws_a = _make_workspace(tenant, f"WS-A-{slug}")
    ws_b = _make_workspace(tenant, f"WS-B-{slug}")
    set_request_tenant(tenant.id)
    try:
        UserRole.objects.create(
            tenant=tenant, user=user, workspace=ws_a, role=ROLE_EDITOR
        )
    finally:
        clear_request_tenant()
    home_requirement = _make_requirement(ws_a, "FENCE home req in A")
    foreign_requirement = _make_requirement(ws_b, "FENCE secret req in B")
    key = (
        AuthenticationService()
        .create_api_key(
            user_id=user.id,
            tenant_id=tenant.id,
            name=f"e2437-fenced-{slug}",
            principal_type="agent",
            agent_label="e2437-agent",
            scope="write",
            workspace_ids=[str(ws_a.id)],
            expires_at=timezone.now() + timedelta(days=1),
        )
        .plaintext
    )
    return {
        "tenant": tenant,
        "user": user,
        "ws_a": ws_a,
        "ws_b": ws_b,
        "key": key,
        "home_requirement": home_requirement,
        "foreign_requirement": foreign_requirement,
    }


class TestFencedKeyCannotReadForeignWorkspace:
    def test_query_in_foreign_workspace_is_denied(self, env) -> None:
        result = _dispatch(
            "requirement.query", {"workspace_id": str(env["ws_b"].id)}, env["key"]
        )

        assert result.success is False, result.data
        assert result.error_code == "PERMISSION_DENIED"
        assert SCOPE_MESSAGE_FRAGMENT in (result.message or "")
        # Confidentiality: the foreign payload never reaches the caller.
        assert "FENCE secret req in B" not in str(result.data or "")

    def test_query_in_home_workspace_is_allowed(self, env) -> None:
        result = _dispatch(
            "requirement.query", {"workspace_id": str(env["ws_a"].id)}, env["key"]
        )

        assert result.success is True, result.message
        titles = {row["title"] for row in result.data["requirements"]}
        assert "FENCE home req in A" in titles

    def test_get_foreign_requirement_is_denied(self, env) -> None:
        result = _dispatch(
            "requirement.get",
            {"id": str(env["foreign_requirement"].id)},
            env["key"],
        )

        assert result.success is False, result.data
        assert result.error_code == "PERMISSION_DENIED"


class TestFencedKeyCannotWriteForeignWorkspace:
    def test_create_in_foreign_workspace_is_denied(self, env) -> None:
        before = Requirement.unscoped.filter(workspace=env["ws_b"]).count()

        result = _dispatch(
            "requirement.create",
            {"workspace_id": str(env["ws_b"].id), "title": "FENCE-TEST"},
            env["key"],
        )

        assert result.success is False, result.data
        assert result.error_code == "PERMISSION_DENIED"
        assert Requirement.unscoped.filter(workspace=env["ws_b"]).count() == before

    def test_create_in_home_workspace_is_allowed(self, env) -> None:
        result = _dispatch(
            "requirement.create",
            {"workspace_id": str(env["ws_a"].id), "title": "FENCE home create"},
            env["key"],
        )

        assert result.success is True, result.message


class TestToolsListReportsTheFence:
    def test_tools_list_is_fence_aware(self, env) -> None:
        page = ToolRegistry().list_tools_page(env["key"])

        # The key is fenced: the catalogue must say so instead of reporting a
        # tenant-wide surface. ``workspace_id`` stays None because tools/list
        # is workspace-less by contract; the fence shows up in the metadata
        # (the key gets no roles outside its fence, so write tools are hidden).
        assert page["workspace_id"] is None
        assert page["filtered"] is True
        assert page["hidden_by_scope"] > 0
        assert page["count"] < page["catalogue_total"]

    def test_workspace_list_only_returns_the_fenced_workspace(self, env) -> None:
        result = _dispatch("workspace.list", {}, env["key"])

        assert result.success is True, result.message
        names = {ws["name"] for ws in result.data["workspaces"]}
        assert env["ws_a"].name in names
        assert env["ws_b"].name not in names
