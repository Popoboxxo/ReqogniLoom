"""MCP read-only ``reaction_rule.*`` tool group (SPEC-reaction-rules 6.7 / MC-022).

The group publishes exactly ``reaction_rule.list`` and ``reaction_rule.get``
(no write tool in v1) and enforces the same admin/editor read gate and API-key
workspace fence as the REST surface.
"""
from __future__ import annotations

import uuid
from datetime import timedelta

import pytest
from django.utils import timezone

from auth_tenancy.models import ROLE_ADMIN, ApiKey, TenantRole, UserRole
from auth_tenancy.services.authentication import (
    AuthenticationService,
    generate_api_key_plaintext,
    hash_api_key,
)
from mcp_server.tool_registry import ToolRegistry
from persistence.middleware import clear_request_tenant, set_request_tenant
from persistence.models import ReactionRule, Tenant, User, Workspace
from presets.models import WorkspacePresetConfig

pytestmark = pytest.mark.django_db


def _dispatch(tool: str, params: dict, api_key: str):
    return ToolRegistry().dispatch_request(tool_name=tool, params=params, api_key=api_key)


def _rule(workspace: Workspace | None, key: str, tenant: Tenant) -> ReactionRule:
    return ReactionRule.objects.create(
        tenant=tenant,
        workspace=workspace,
        key=key,
        name=key,
        item_type="Requirement",
        trigger={"kind": "attributes_changed", "fields": ["description"]},
        actions=[{"type": "warn", "text": "w"}],
    )


def test_group_publishes_only_the_two_read_tools() -> None:
    from mcp_server.tools.reaction_rule import ReactionRuleToolGroup

    group = ReactionRuleToolGroup()
    names = {schema["name"] for schema in group.get_tool_schemas()}
    assert names == {"reaction_rule.list", "reaction_rule.get"}
    assert set(group._TOOL_MAP) == names
    registry = ToolRegistry()
    registry._ensure_groups()
    assert registry._is_write_tool("reaction_rule.list") is False
    assert registry._is_write_tool("reaction_rule.get") is False


def test_editor_lists_and_gets_visible_rules(
    e2e_tenant: Tenant,
    e2e_workspace: Workspace,
    e2e_userrole_member: UserRole,
    e2e_api_key_member: str,
) -> None:
    set_request_tenant(e2e_tenant.id)
    try:
        own = _rule(e2e_workspace, "own", e2e_tenant)
        _rule(None, "shared", e2e_tenant)
    finally:
        clear_request_tenant()

    listed = _dispatch(
        "reaction_rule.list", {"workspace_id": str(e2e_workspace.id)}, e2e_api_key_member
    )
    assert listed.success, listed.message
    assert {row["key"] for row in listed.data["reaction_rules"]} == {"own", "shared"}

    fetched = _dispatch(
        "reaction_rule.get", {"rule_id": str(own.id)}, e2e_api_key_member
    )
    assert fetched.success, fetched.message
    assert fetched.data["reaction_rule"]["id"] == str(own.id)
    assert fetched.data["reaction_rule"]["workspace_id"] == str(e2e_workspace.id)

    missing = _dispatch(
        "reaction_rule.get", {"id": str(uuid.uuid4())}, e2e_api_key_member
    )
    assert not missing.success
    assert missing.error_code == "NOT_FOUND"


def test_viewer_is_denied_list_and_get(
    e2e_tenant: Tenant,
    e2e_workspace: Workspace,
    e2e_userrole_viewer: UserRole,
    e2e_api_key_viewer: str,
) -> None:
    set_request_tenant(e2e_tenant.id)
    try:
        rule = _rule(e2e_workspace, "viewer-target", e2e_tenant)
    finally:
        clear_request_tenant()

    listed = _dispatch(
        "reaction_rule.list", {"workspace_id": str(e2e_workspace.id)}, e2e_api_key_viewer
    )
    assert not listed.success
    assert listed.error_code == "PERMISSION_DENIED"
    fetched = _dispatch("reaction_rule.get", {"id": str(rule.id)}, e2e_api_key_viewer)
    assert not fetched.success
    assert fetched.error_code == "PERMISSION_DENIED"


def test_foreign_workspace_rule_is_hidden_and_foreign_get_denied(
    e2e_tenant: Tenant,
    e2e_workspace: Workspace,
    e2e_userrole_member: UserRole,
    e2e_api_key_member: str,
) -> None:
    suffix = uuid.uuid4().hex[:8]
    set_request_tenant(e2e_tenant.id)
    try:
        foreign = Workspace.objects.create(
            tenant=e2e_tenant, name=f"Foreign {suffix}", preset={"name": "standard"}
        )
        WorkspacePresetConfig.unscoped.create(
            tenant=e2e_tenant,
            workspace=foreign,
            active_tier="extended",
            terminology_profile="dev_mode",
            downgrade_policy="allow",
        )
        hidden = _rule(foreign, "hidden", e2e_tenant)
    finally:
        clear_request_tenant()

    listed = _dispatch("reaction_rule.list", {}, e2e_api_key_member)
    assert listed.success, listed.message
    assert "hidden" not in {row["key"] for row in listed.data["reaction_rules"]}

    by_foreign = _dispatch(
        "reaction_rule.list", {"workspace_id": str(foreign.id)}, e2e_api_key_member
    )
    assert not by_foreign.success
    assert by_foreign.error_code == "PERMISSION_DENIED"

    fetched = _dispatch(
        "reaction_rule.get", {"id": str(hidden.id)}, e2e_api_key_member
    )
    assert not fetched.success
    assert fetched.error_code == "PERMISSION_DENIED"


def test_fenced_key_only_sees_its_workspace(
    e2e_tenant: Tenant,
    e2e_workspace: Workspace,
    e2e_user_admin: User,
) -> None:
    suffix = uuid.uuid4().hex[:8]
    set_request_tenant(e2e_tenant.id)
    try:
        other = Workspace.objects.create(
            tenant=e2e_tenant, name=f"Other {suffix}", preset={"name": "standard"}
        )
        WorkspacePresetConfig.unscoped.create(
            tenant=e2e_tenant,
            workspace=other,
            active_tier="extended",
            terminology_profile="dev_mode",
            downgrade_policy="allow",
        )
        for ws in (e2e_workspace, other):
            UserRole.objects.create(
                tenant=e2e_tenant, user=e2e_user_admin, workspace=ws, role=ROLE_ADMIN
            )
        visible = _rule(e2e_workspace, "fenced-visible", e2e_tenant)
        hidden = _rule(other, "fenced-hidden", e2e_tenant)
    finally:
        clear_request_tenant()

    key = AuthenticationService().create_api_key(
        user_id=e2e_user_admin.id,
        tenant_id=e2e_tenant.id,
        name="rr-mcp-fenced",
        principal_type="agent",
        scope="author",
        workspace_ids=[str(e2e_workspace.id)],
        expires_at=timezone.now() + timedelta(days=1),
    )
    listed = _dispatch("reaction_rule.list", {}, key.plaintext)
    assert listed.success, listed.message
    keys = {row["key"] for row in listed.data["reaction_rules"]}
    assert "fenced-visible" in keys
    assert "fenced-hidden" not in keys

    foreign_get = _dispatch("reaction_rule.get", {"id": str(hidden.id)}, key.plaintext)
    assert not foreign_get.success
    assert foreign_get.error_code == "PERMISSION_DENIED"
    own_get = _dispatch("reaction_rule.get", {"id": str(visible.id)}, key.plaintext)
    assert own_get.success, own_get.message


def test_no_write_tool_exists_for_reaction_rules() -> None:
    from mcp_server.management.commands.export_tool_manifest import build_manifest

    names = {tool["name"] for tool in build_manifest()["tools"]}
    assert "reaction_rule.list" in names
    assert "reaction_rule.get" in names
    assert not any(
        name.startswith("reaction_rule.")
        and name
        not in ("reaction_rule.list", "reaction_rule.get")
        for name in names
    )


def _api_key_for(user: User, tenant: Tenant) -> str:
    plaintext = generate_api_key_plaintext()
    ApiKey.unscoped.create(
        tenant=tenant,
        user=user,
        name=f"rr-key-{uuid.uuid4().hex[:6]}",
        key_hash=hash_api_key(plaintext),
        revoked_at=None,
    )
    return plaintext


def _rule_with_type(
    workspace: Workspace | None,
    key: str,
    tenant: Tenant,
    *,
    item_type: str = "Requirement",
) -> ReactionRule:
    return ReactionRule.objects.create(
        tenant=tenant,
        workspace=workspace,
        key=key,
        name=key,
        item_type=item_type,
        trigger={"kind": "attributes_changed", "fields": ["description"]},
        actions=[{"type": "warn", "text": "w"}],
    )


def test_viewer_without_workspace_is_denied(
    e2e_tenant: Tenant,
    e2e_workspace: Workspace,
    e2e_userrole_viewer: UserRole,
    e2e_api_key_viewer: str,
) -> None:
    set_request_tenant(e2e_tenant.id)
    try:
        shared = _rule(None, "viewer-shared", e2e_tenant)
    finally:
        clear_request_tenant()

    listed = _dispatch("reaction_rule.list", {}, e2e_api_key_viewer)
    assert not listed.success
    assert listed.error_code == "PERMISSION_DENIED"
    fetched = _dispatch(
        "reaction_rule.get", {"rule_id": str(shared.id)}, e2e_api_key_viewer
    )
    assert not fetched.success
    assert fetched.error_code == "PERMISSION_DENIED"


def test_pure_tenant_admin_can_read_list_and_get(
    e2e_tenant: Tenant,
    e2e_workspace: Workspace,
) -> None:
    suffix = uuid.uuid4().hex[:8]
    set_request_tenant(e2e_tenant.id)
    try:
        admin = User.objects.create(
            username=f"rr-tenant-admin-{suffix}",
            email=f"rr-tenant-admin-{suffix}@t.test",
            tenant=e2e_tenant,
            is_active=True,
        )
        TenantRole.unscoped.create(
            tenant=e2e_tenant,
            user=admin,
            role=TenantRole.ROLE_ADMIN,
            suspended_at=None,
        )
        workspace_rule = _rule(e2e_workspace, "tenant-admin-ws", e2e_tenant)
        shared = _rule(None, "tenant-admin-shared", e2e_tenant)
    finally:
        clear_request_tenant()
    api_key = _api_key_for(admin, e2e_tenant)

    listed = _dispatch("reaction_rule.list", {}, api_key)
    assert listed.success, listed.message
    keys = {row["key"] for row in listed.data["reaction_rules"]}
    assert {"tenant-admin-ws", "tenant-admin-shared"} <= keys

    by_ws = _dispatch(
        "reaction_rule.list", {"workspace_id": str(e2e_workspace.id)}, api_key
    )
    assert by_ws.success, by_ws.message
    got_ws = _dispatch(
        "reaction_rule.get", {"rule_id": str(workspace_rule.id)}, api_key
    )
    assert got_ws.success, got_ws.message
    assert got_ws.data["reaction_rule"]["key"] == "tenant-admin-ws"
    got_shared = _dispatch(
        "reaction_rule.get", {"id": str(shared.id)}, api_key
    )
    assert got_shared.success, got_shared.message
    assert got_shared.data["reaction_rule"]["workspace_id"] is None


def test_tenant_wide_rule_get_and_item_type_filter(
    e2e_tenant: Tenant,
    e2e_workspace: Workspace,
    e2e_userrole_member: UserRole,
    e2e_api_key_member: str,
) -> None:
    set_request_tenant(e2e_tenant.id)
    try:
        shared = _rule(None, "wide-rule", e2e_tenant)
        req_rule = _rule_with_type(e2e_workspace, "req-rule", e2e_tenant)
        _rule_with_type(
            e2e_workspace, "risk-rule", e2e_tenant, item_type="Risk"
        )
    finally:
        clear_request_tenant()

    got = _dispatch(
        "reaction_rule.get", {"rule_id": str(shared.id)}, e2e_api_key_member
    )
    assert got.success, got.message
    assert got.data["reaction_rule"]["workspace_id"] is None

    req_list = _dispatch(
        "reaction_rule.list",
        {"item_type": "Requirement", "workspace_id": str(e2e_workspace.id)},
        e2e_api_key_member,
    )
    assert req_list.success, req_list.message
    req_keys = {row["key"] for row in req_list.data["reaction_rules"]}
    assert "req-rule" in req_keys
    assert "wide-rule" in req_keys
    assert "risk-rule" not in req_keys

    risk_list = _dispatch(
        "reaction_rule.list",
        {"item_type": "Risk", "workspace_id": str(e2e_workspace.id)},
        e2e_api_key_member,
    )
    assert risk_list.success, risk_list.message
    assert {row["key"] for row in risk_list.data["reaction_rules"]} == {
        "risk-rule"
    }
    assert req_rule.id is not None
