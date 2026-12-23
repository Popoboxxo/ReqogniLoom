# backend/rest_api/tests/test_api_key_views_rbac.py
"""RBAC regression tests for ApiKeyViewSet (issues #716 and #2601).

Two rules coexist on ``/api/v1/api-keys/``:

* **Self-service** (#716/#723): every role holding READ may list, retrieve,
  update and revoke THEIR OWN keys. The ViewSet declares ``required_operation
  = READ`` for those actions because the service calls are ``user_id``-filtered.
* **Admin governance** (#2601): *minting* a key (POST) creates a new credential,
  so it requires the ``admin`` RBAC role (``Operation.ASSIGN_ROLE``). The QA role
  matrix showed editor/approver minting keys although the workspace permission
  definition reserves that capability for admins.

Uses the same real-login-via-APIClient pattern as
``rest_api/tests/test_user_management_views.py`` so the actual DRF
``RbacPermission`` permission-check pipeline is exercised end to end (unlike
the pre-existing unit tests in ``auth_tenancy/tests/test_api_key_rest.py``,
which call ``ApiKeyViewSet`` methods directly and therefore never go through
permission_classes at all).
"""
from __future__ import annotations

from typing import Any

import pytest
from rest_framework.test import APIClient

from auth_tenancy.models import (
    ROLE_ADMIN,
    ROLE_APPROVER,
    ROLE_EDITOR,
    ROLE_VIEWER,
    UserRole,
)
from persistence.middleware import clear_request_tenant, set_request_tenant
from persistence.models import Tenant, User, Workspace


@pytest.fixture
def tenant(db) -> Tenant:
    return Tenant.objects.create(name="AK-RBAC-T", slug="ak-rbac-t", is_active=True)


@pytest.fixture
def workspace(tenant: Tenant) -> Workspace:
    set_request_tenant(tenant.id)
    try:
        return Workspace.objects.create(
            tenant=tenant, name="AK-RBAC-WS", preset={"name": "extended"}
        )
    finally:
        clear_request_tenant()


def _make_authed_client(
    tenant: Tenant,
    workspace: Workspace | None,
    *,
    role: str | None,
    suffix: str = "",
) -> APIClient:
    """Create a user, log them in, and return an authed client.

    ``role=None`` creates a user with NO role assignment anywhere in the
    tenant (the "correctly still denied" control case). ``suffix`` keeps
    usernames unique when one test needs two actors of the same role.
    """
    name = f"ak-rbac-{role or 'none'}{suffix}"
    set_request_tenant(tenant.id)
    try:
        user = User.objects.create(
            username=name,
            email=f"{name}@t.test",
            tenant=tenant,
        )
        user.set_password("hunter2pass")
        user.save(update_fields=["password"])
        if role is not None:
            assert workspace is not None
            UserRole.objects.create(tenant=tenant, user=user, workspace=workspace, role=role)
    finally:
        clear_request_tenant()

    client = APIClient()
    login = client.post(
        "/api/v1/auth/login/",
        {"username": user.username, "password": "hunter2pass"},
        format="json",
    )
    assert login.status_code == 200, login.content
    token = login.json()["token"]
    authed = APIClient()
    authed.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")
    return authed


@pytest.mark.django_db
@pytest.mark.parametrize("role", [ROLE_VIEWER, ROLE_EDITOR, ROLE_APPROVER])
def test_create_api_key_is_admin_only(tenant, workspace, role):
    """Only an admin may mint a key (#2601).

    The credential is self-owned either way, but creating one is governance:
    the workspace permission definition reserves it for admins. A non-admin is
    refused with 403 before the view body runs.
    """
    client = _make_authed_client(tenant, workspace, role=role)

    resp = client.post(
        "/api/v1/api-keys/", {"name": f"{role}-key", "scope": "read"}, format="json"
    )

    assert resp.status_code == 403, resp.content
    assert resp.json()["error"]["code"] == "PERMISSION_DENIED"


@pytest.mark.django_db
def test_create_api_key_succeeds_for_admin(tenant, workspace):
    """The admin keeps the minting capability (201 with the one-time plaintext)."""
    client = _make_authed_client(tenant, workspace, role=ROLE_ADMIN)

    resp = client.post(
        "/api/v1/api-keys/", {"name": "my-admin-key", "scope": "read"}, format="json"
    )

    assert resp.status_code == 201, resp.content
    body = resp.json()
    assert body["name"] == "my-admin-key"
    assert body["plaintext"].startswith("reqlo_")
    assert body["scope"] == "read"


@pytest.mark.django_db
def test_create_api_key_denied_for_user_with_no_role_anywhere(tenant, workspace):
    """A user with NO role in any workspace remains denied (no loosening beyond #716)."""
    client = _make_authed_client(tenant, workspace, role=None)

    resp = client.post("/api/v1/api-keys/", {"name": "should-fail"}, format="json")

    assert resp.status_code == 403, resp.content


@pytest.mark.django_db
def test_viewer_can_revoke_their_own_api_key(tenant, workspace):
    """Revocation stays self-service: a Viewer may delete their own credential.

    Minting is admin-only (#2601), so the key is provisioned through the
    service here; the DELETE path under test is still the Viewer's own
    session, and it must stay possible for every role.
    """
    from auth_tenancy.services.authentication import AuthenticationService

    client = _make_authed_client(tenant, workspace, role=ROLE_VIEWER)
    set_request_tenant(tenant.id)
    try:
        viewer = User.objects.get(username="ak-rbac-viewer")
        key = AuthenticationService().create_api_key(
            user_id=viewer.id, tenant_id=tenant.id, name="revoke-me", scope="read"
        )
    finally:
        clear_request_tenant()

    destroy_resp = client.delete(f"/api/v1/api-keys/{key.api_key_id}/")
    assert destroy_resp.status_code == 204, destroy_resp.content


@pytest.mark.django_db
def test_viewer_can_list_their_own_api_keys(tenant, workspace):
    """GET already worked before the fix (READ was already the default);
    kept here as a regression guard that the fix did not narrow it."""
    client = _make_authed_client(tenant, workspace, role=ROLE_VIEWER)

    resp = client.get("/api/v1/api-keys/")

    assert resp.status_code == 200, resp.content


# ---------------------------------------------------------------------------
# #1608 (still the bound for admins) + #2601 (only admins reach creation)
# ---------------------------------------------------------------------------
#
# Minting a key requires the admin RBAC role (#2601), so a non-admin is now
# refused by the permission layer before the view body. For the admin who does
# reach it, ``scope`` may still not exceed their own effective rights (#1608):
# any scope above read-only requires effective ``write`` in at least one
# *addressed* workspace (the key's fence for agent keys; every workspace where
# the owner holds a role otherwise). The helper itself
# (``api_key_scope_creation_denial``) is exercised directly at the end of this
# file, because it is the documented seam for any future issuing surface.

_FUTURE_EXPIRY = "2999-01-01T00:00:00+00:00"


def _create(client: APIClient, payload: dict) -> Any:
    return client.post("/api/v1/api-keys/", payload, format="json")


def _assert_scope_denied(resp: Any) -> None:
    """A refused scope is a 403 PERMISSION_DENIED, never a 400 or a downgrade."""
    assert resp.status_code == 403, resp.content
    body = resp.json()
    assert body["error"]["code"] == "PERMISSION_DENIED", body
    assert body["error"]["message"], body


@pytest.mark.django_db
def test_viewer_cannot_create_write_scoped_key(tenant, workspace):
    """A viewer may not mint a key at all, so certainly not a write-scoped one."""
    client = _make_authed_client(tenant, workspace, role=ROLE_VIEWER)

    resp = _create(client, {"name": "escalation", "scope": "write"})

    _assert_scope_denied(resp)
    # Nothing was persisted: no orphan credential, not even a read-scoped one.
    listed = client.get("/api/v1/api-keys/").json()
    assert listed["results"] == []


@pytest.mark.django_db
def test_viewer_cannot_create_key_with_the_default_scope(tenant, workspace):
    """Omitting ``scope`` defaults to write — and a viewer may not mint at all."""
    client = _make_authed_client(tenant, workspace, role=ROLE_VIEWER)

    resp = _create(client, {"name": "implicit-write"})

    _assert_scope_denied(resp)


@pytest.mark.django_db
@pytest.mark.parametrize("role", [ROLE_VIEWER, ROLE_EDITOR, ROLE_APPROVER])
def test_non_admin_roles_cannot_create_read_scoped_key(tenant, workspace, role):
    """#2601: even the harmless read-only key needs admin to mint.

    The read *scope* stays available to every role for keys they already
    hold; creating a new credential is the governance step.
    """
    client = _make_authed_client(tenant, workspace, role=role)

    legacy = _create(client, {"name": "read-legacy", "scope": "read"})
    canonical = _create(client, {"name": "read-canonical", "scope": "read_only"})

    _assert_scope_denied(legacy)
    _assert_scope_denied(canonical)


@pytest.mark.django_db
def test_admin_can_create_write_scoped_key(tenant, workspace):
    """The admin holds WRITE in the addressed workspace, so 201."""
    client = _make_authed_client(tenant, workspace, role=ROLE_ADMIN)

    resp = _create(client, {"name": "admin-write", "scope": "write"})

    assert resp.status_code == 201, resp.content
    assert resp.json()["scope"] == "write"


@pytest.mark.django_db
def test_admin_can_create_author_scoped_key(tenant, workspace):
    """``author`` is a narrower write tier than ``write``; WRITE still covers it."""
    client = _make_authed_client(tenant, workspace, role=ROLE_ADMIN)

    resp = _create(client, {"name": "admin-author", "scope": "author"})

    assert resp.status_code == 201, resp.content
    assert resp.json()["scope"] == "author"


@pytest.mark.django_db
def test_viewer_agent_key_is_denied(tenant, workspace):
    """``principal_type=agent`` is no loophole around the admin-only mint."""
    client = _make_authed_client(tenant, workspace, role=ROLE_VIEWER)

    resp = _create(
        client,
        {
            "name": "viewer-agent",
            "principal_type": "agent",
            "agent_label": "probe",
            "scope": "author",
            "workspace_ids": [str(workspace.id)],
            "expires_at": _FUTURE_EXPIRY,
        },
    )

    _assert_scope_denied(resp)


@pytest.mark.django_db
def test_admin_agent_key_is_allowed_inside_the_fence(tenant, workspace):
    """An admin's agent key may carry a write tier for the fenced workspace."""
    client = _make_authed_client(tenant, workspace, role=ROLE_ADMIN)

    resp = _create(
        client,
        {
            "name": "admin-agent",
            "principal_type": "agent",
            "agent_label": "probe",
            "scope": "author",
            "workspace_ids": [str(workspace.id)],
            "expires_at": _FUTURE_EXPIRY,
        },
    )

    assert resp.status_code == 201, resp.content


@pytest.mark.django_db
def test_the_fence_is_the_addressed_workspace_not_every_membership(tenant, workspace):
    """Write rights elsewhere do not authorise a write tier for a foreign fence.

    The rule is "write in at least one *addressed* workspace": an admin who
    is fenced to a workspace they hold no role in addresses only that
    workspace, so the key may be read-scoped but not write-scoped.
    """
    set_request_tenant(tenant.id)
    try:
        other = Workspace.objects.create(
            tenant=tenant, name="AK-RBAC-OTHER", preset={"name": "extended"}
        )
    finally:
        clear_request_tenant()
    client = _make_authed_client(tenant, workspace, role=ROLE_ADMIN)

    resp = _create(
        client,
        {
            "name": "foreign-fence",
            "principal_type": "agent",
            "agent_label": "probe",
            "scope": "author",
            "workspace_ids": [str(other.id)],
            "expires_at": _FUTURE_EXPIRY,
        },
    )

    _assert_scope_denied(resp)


@pytest.mark.django_db
def test_scope_bound_helper_activates_the_tenant_it_judges(tenant, workspace):
    """The shared helper works for callers without an active tenant context.

    Routed traffic always arrives with the tenant activated by
    ``AuthTenancyAuthentication``, but the helper is the documented seam for any
    future issuing surface (an MCP tool, a management command). It therefore
    activates the tenant it was asked about for its tenant-scoped role lookups
    and restores the caller's state afterwards, instead of raising
    ``TenantContextNotSetError`` or silently reading another tenant.
    """
    from auth_tenancy.resource_scope import api_key_scope_creation_denial
    from persistence.tenancy import TenantContext

    _make_authed_client(tenant, workspace, role=ROLE_VIEWER)
    viewer = User.objects.get(username="ak-rbac-viewer")

    assert TenantContext.is_set() is False

    assert (
        api_key_scope_creation_denial(
            user_id=viewer.id, tenant_id=tenant.id, scope="write"
        )
        is not None
    )
    assert (
        api_key_scope_creation_denial(
            user_id=viewer.id, tenant_id=tenant.id, scope="read"
        )
        is None
    )
    # The caller's (empty) context is restored — the helper leaked nothing.
    assert TenantContext.is_set() is False

