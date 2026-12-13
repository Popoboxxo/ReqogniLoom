"""Item-level write rules must gate ``reactivate`` (REST side).

Security audit finding (MEDIUM): ``WorkflowFacade.reactivate`` only ran the
coarse workspace-RBAC gate (``_assert_write_permission``), never the item-level
one (``_assert_item_write_permission``, #1716). The delete path it undoes *does*
check (``RequirementService.delete_requirement`` → ``delete_*`` in every
sibling service), so the pair was asymmetric: a user holding an explicit
``read``-only (or ``none``) rule on one artifact could still restore it, i.e.
re-publish an artifact an admin had explicitly locked down.

The contract pinned here is exactly the delete path's, so the two cannot drift:

* ``read`` grant on a write path → ``403 PERMISSION_DENIED``,
* ``none`` grant → ``404 NOT_FOUND`` (never an existence oracle),
* no rule at all → RBAC alone decides, so the restore still works.

The MCP twin (``*.reactivate``) is pinned in
``mcp_server/tests/test_reactivate_item_permission_guard.py``.
"""
from __future__ import annotations

import uuid

import pytest
from rest_framework.test import APIClient

from auth_tenancy.models import (
    ITEM_PERMISSION_NONE,
    ITEM_PERMISSION_READ,
    ROLE_EDITOR,
    ItemPermission,
    UserRole,
)
from auth_tenancy.services.permission_cache import PermissionCache
from persistence.middleware import clear_request_tenant, set_request_tenant
from persistence.models import Requirement, Tenant, User, Workspace
from persistence.tenancy import TenantContext

pytestmark = pytest.mark.django_db


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _clear_permission_cache():
    """The item-level decision is cached per thread for 60 s (SA-28)."""
    PermissionCache.clear_thread()
    yield
    PermissionCache.clear_thread()


@pytest.fixture(autouse=True)
def _workflow_definition(tenant: Tenant, workspace: Workspace):
    """``outdate()``/``reactivate()`` resolve the workspace's definition."""
    from workflow.services import create_default_workflow

    set_request_tenant(tenant.id)
    try:
        create_default_workflow(
            workspace_id=workspace.id,
            preset="standard",
            item_type="Requirement",
            tenant_id=tenant.id,
        )
    finally:
        clear_request_tenant()


@pytest.fixture
def editor(tenant: Tenant, workspace: Workspace) -> User:
    """An editor of *workspace* — RBAC allows the write, the item rule decides."""
    user = User.objects.create(
        username=f"reactivate-editor-{uuid.uuid4().hex[:8]}",
        email=f"reactivate-editor-{uuid.uuid4().hex[:8]}@t.test",
        tenant=tenant,
    )
    user.set_password("hunter2pass")
    user.save(update_fields=["password"])
    set_request_tenant(tenant.id)
    try:
        UserRole.objects.create(
            tenant=tenant, user=user, workspace=workspace, role=ROLE_EDITOR
        )
    finally:
        clear_request_tenant()
    return user


@pytest.fixture
def editor_client(editor: User) -> APIClient:
    client = APIClient()
    login = client.post(
        "/api/v1/auth/login/",
        {"username": editor.username, "password": "hunter2pass"},
        format="json",
    )
    assert login.status_code == 200, login.content
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {login.json()['token']}")
    return client


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _outdated_requirement(client: APIClient, workspace: Workspace) -> tuple[str, uuid.UUID]:
    """Create a Requirement through the API, soft-delete it, return (id, artifact)."""
    created = client.post(
        "/api/v1/requirements/",
        {"workspace_id": str(workspace.id), "title": "Locked down", "category": "Functional"},
        format="json",
    )
    assert created.status_code == 201, created.content
    requirement_id = created.json()["id"]

    deleted = client.delete(
        f"/api/v1/requirements/{requirement_id}/",
        {"change_reason": "reactivate authz regression"},
        format="json",
    )
    assert deleted.status_code == 204, deleted.content

    TenantContext.set_tenant(workspace.tenant_id)
    try:
        artifact_id = (
            Requirement.objects.filter(id=requirement_id)
            .values_list("artifact_id", flat=True)
            .first()
        )
    finally:
        TenantContext.clear_tenant()
    assert artifact_id is not None
    return requirement_id, artifact_id


def _grant(
    tenant: Tenant,
    workspace: Workspace,
    user: User,
    artifact_id: uuid.UUID,
    level: str,
) -> None:
    ItemPermission.unscoped.create(
        tenant=tenant,
        user=user,
        workspace=workspace,
        artifact_id=artifact_id,
        permission_level=level,
    )
    PermissionCache.clear_thread()


def _reactivate(client: APIClient, requirement_id: str):
    return client.post(
        f"/api/v1/requirements/{requirement_id}/reactivate/", {}, format="json"
    )


# ---------------------------------------------------------------------------
# Cases
# ---------------------------------------------------------------------------


def test_reactivate_without_an_item_rule_still_works(
    editor_client: APIClient, workspace: Workspace
):
    """Regression guard: the RBAC-allowed restore must keep answering 200."""
    requirement_id, _artifact_id = _outdated_requirement(editor_client, workspace)

    response = _reactivate(editor_client, requirement_id)

    assert response.status_code == 200, response.content
    assert response.json()["previous_state"] == "outdated"


def test_reactivate_with_a_read_rule_is_forbidden(
    editor_client: APIClient, editor: User, tenant: Tenant, workspace: Workspace
):
    """A ``read`` grant is a read grant — restoring is a write → 403."""
    requirement_id, artifact_id = _outdated_requirement(editor_client, workspace)
    _grant(tenant, workspace, editor, artifact_id, ITEM_PERMISSION_READ)

    response = _reactivate(editor_client, requirement_id)

    assert response.status_code == 403, response.content
    assert response.json()["error"]["code"] == "PERMISSION_DENIED"

    # ...and nothing was restored.
    TenantContext.set_tenant(tenant.id)
    try:
        assert (
            Requirement.objects.filter(id=requirement_id)
            .values_list("artifact__lifecycle_status", flat=True)
            .first()
            == "outdated"
        )
    finally:
        TenantContext.clear_tenant()


def test_reactivate_with_a_none_rule_is_not_found(
    editor_client: APIClient, editor: User, tenant: Tenant, workspace: Workspace
):
    """An explicit ``none`` rule must not confirm the artifact exists → 404."""
    requirement_id, artifact_id = _outdated_requirement(editor_client, workspace)
    _grant(tenant, workspace, editor, artifact_id, ITEM_PERMISSION_NONE)

    response = _reactivate(editor_client, requirement_id)

    assert response.status_code == 404, response.content
    assert response.json()["error"]["code"] == "NOT_FOUND"
