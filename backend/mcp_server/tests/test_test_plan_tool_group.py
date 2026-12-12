"""Issue #2329 -- the ``test_plan.*`` MCP tool group.

Drives the real ``ToolRegistry.dispatch_request`` stack (API-key auth -> RBAC ->
workspace gate -> tool group -> ``TestPlanService``) against a real database:

* create/read/query round-trip incl. the strategy fields and the resolved
  ``status``;
* update persists changes;
* soft delete hides from ``query`` until reactivated;
* viewer may read but not write (RBAC parity);
* the dispatcher resolves the workspace fence from the test plan id.
"""
from __future__ import annotations

from typing import Any

import pytest

from mcp_server.tool_registry import ToolRegistry
from mcp_server.workspace_scope import resolve_target_workspace_id
from persistence.middleware import clear_request_tenant, set_request_tenant
from workflow.services import create_default_workflow

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _roles(e2e_userrole_admin, e2e_userrole_member, e2e_userrole_viewer):
    """Materialise the role rows the API keys resolve against."""
    return None


@pytest.fixture(autouse=True)
def _test_plan_workflow(e2e_tenant, e2e_workspace):
    """Provision the ``test_plan_default`` workflow the lifecycle needs."""
    set_request_tenant(e2e_tenant.id)
    try:
        create_default_workflow(
            workspace_id=e2e_workspace.id,
            preset="test_plan_default",
            item_type="TestPlan",
            tenant_id=e2e_tenant.id,
        )
    finally:
        clear_request_tenant()


def _dispatch(tool_name: str, params: dict[str, Any], api_key: str):
    """Run one dispatch through a fully real (unmocked) ToolRegistry."""
    return ToolRegistry().dispatch_request(
        tool_name=tool_name, params=params, api_key=api_key
    )


def _create(api_key: str, workspace_id: str, **overrides: Any):
    params: dict[str, Any] = {
        "workspace_id": workspace_id,
        "title": "System test strategy",
        "test_levels": ["system", "acceptance"],
        "entry_criteria": "Build is green",
        "exit_criteria": "No open blocker",
        "risk_class": "high",
        "environments": ["staging"],
    }
    params.update(overrides)
    return _dispatch("test_plan.create", params, api_key)


# ---------------------------------------------------------------------------
# CRUD
# ---------------------------------------------------------------------------


def test_create_read_and_query_round_trip(e2e_workspace, e2e_api_key_member) -> None:
    workspace_id = str(e2e_workspace.id)
    created = _create(e2e_api_key_member, workspace_id)
    assert created.success is True, created.message
    plan = created.data["data"]
    assert plan["uid"].startswith("TP-")
    assert plan["workspace_id"] == workspace_id
    assert plan["status"] == "Entwurf"
    assert plan["test_levels"] == ["system", "acceptance"]
    assert plan["risk_class"] == "high"
    assert plan["environments"] == ["staging"]
    assert plan["artifact_id"]

    read = _dispatch("test_plan.read", {"id": plan["id"]}, e2e_api_key_member)
    assert read.success is True, read.message
    assert read.data["data"]["title"] == "System test strategy"
    assert read.data["data"]["status"] == "Entwurf"

    listed = _dispatch(
        "test_plan.query", {"workspace_id": workspace_id}, e2e_api_key_member
    )
    assert listed.success is True, listed.message
    assert plan["id"] in {row["id"] for row in listed.data["items"]}
    assert listed.data["count"] == len(listed.data["items"])

    searched = _dispatch(
        "test_plan.query",
        {"workspace_id": workspace_id, "search": "System test"},
        e2e_api_key_member,
    )
    assert searched.success is True, searched.message
    assert [row["id"] for row in searched.data["items"]] == [plan["id"]]


def test_update_persists_changes(e2e_workspace, e2e_api_key_member) -> None:
    created = _create(e2e_api_key_member, str(e2e_workspace.id))
    plan = created.data["data"]

    updated = _dispatch(
        "test_plan.update",
        {"id": plan["id"], "title": "Revised strategy", "risk_class": "low"},
        e2e_api_key_member,
    )
    assert updated.success is True, updated.message
    assert updated.data["data"]["title"] == "Revised strategy"
    assert updated.data["data"]["risk_class"] == "low"


def test_soft_delete_hides_until_reactivated(
    e2e_workspace, e2e_api_key_member
) -> None:
    workspace_id = str(e2e_workspace.id)
    created = _create(e2e_api_key_member, workspace_id)
    plan_id = created.data["data"]["id"]

    deleted = _dispatch(
        "test_plan.outdate",
        {"id": plan_id, "change_reason": "retired"},
        e2e_api_key_member,
    )
    assert deleted.success is True, deleted.message
    assert deleted.data["status"] == "outdated"

    hidden = _dispatch(
        "test_plan.query", {"workspace_id": workspace_id}, e2e_api_key_member
    )
    assert plan_id not in {row["id"] for row in hidden.data["items"]}

    shown = _dispatch(
        "test_plan.query",
        {"workspace_id": workspace_id, "include_outdated": True},
        e2e_api_key_member,
    )
    assert plan_id in {row["id"] for row in shown.data["items"]}

    restored = _dispatch(
        "test_plan.reactivate", {"id": plan_id}, e2e_api_key_member
    )
    assert restored.success is True, restored.message


# ---------------------------------------------------------------------------
# RBAC + workspace fence
# ---------------------------------------------------------------------------


def test_viewer_can_read_but_not_write(
    e2e_workspace, e2e_api_key_member, e2e_api_key_viewer
) -> None:
    created = _create(e2e_api_key_member, str(e2e_workspace.id))
    plan_id = created.data["data"]["id"]

    read = _dispatch("test_plan.read", {"id": plan_id}, e2e_api_key_viewer)
    assert read.success is True, read.message

    denied = _dispatch(
        "test_plan.update",
        {"id": plan_id, "title": "viewer write"},
        e2e_api_key_viewer,
    )
    assert denied.success is False
    assert denied.error_code == "PERMISSION_DENIED"


def test_read_and_write_tools_resolve_the_owning_workspace(
    e2e_workspace, e2e_api_key_member
) -> None:
    created = _create(e2e_api_key_member, str(e2e_workspace.id))
    plan_id = created.data["data"]["id"]

    # The lookup is tenant-scoped; the dispatcher arms the context before it.
    set_request_tenant(e2e_workspace.tenant_id)
    try:
        for tool in (
            "test_plan.read",
            "test_plan.update",
            "test_plan.outdate",
            "test_plan.delete",
            "test_plan.reactivate",
        ):
            assert resolve_target_workspace_id(tool, {"id": plan_id}) == str(
                e2e_workspace.id
            )
    finally:
        clear_request_tenant()
