# backend/rest_api/tests/test_api_key_purge_revoked.py
"""`POST /api/v1/api-keys/purge-revoked/` — delete the caller's revoked keys.

``DELETE /api/v1/api-keys/<pk>/`` revokes (soft, audited). Rows therefore
accumulate forever: on a long-lived account the list is mostly revoked keys and
the active-key cap error names keys the caller cannot find. Purging closes that
gap without weakening the security step:

* only rows with ``revoked_at`` set are deleted — an active key survives,
* only the caller's own rows are in scope,
* the call is idempotent (second call → ``{"deleted": 0}``),
* each removal leaves one audit entry (append-only evidence),
* minting/purging is admin governance: POST requires the ``admin`` role.

Uses the real-login APIClient pattern from ``test_api_key_views_rbac.py`` so
the DRF permission pipeline runs end to end.
"""

from __future__ import annotations

import pytest
from rest_framework.test import APIClient

from audit.models import AuditEntry
from auth_tenancy.models import ROLE_ADMIN, ROLE_EDITOR, ROLE_VIEWER, ApiKey, UserRole
from persistence.middleware import clear_request_tenant, set_request_tenant
from persistence.models import Tenant, User, Workspace


@pytest.fixture
def tenant(db) -> Tenant:
    return Tenant.objects.create(name="AK-PURGE-T", slug="ak-purge-t", is_active=True)


@pytest.fixture
def workspace(tenant: Tenant) -> Workspace:
    set_request_tenant(tenant.id)
    try:
        return Workspace.objects.create(
            tenant=tenant, name="AK-PURGE-WS", preset={"name": "extended"}
        )
    finally:
        clear_request_tenant()


def _make_authed_client(
    tenant: Tenant,
    workspace: Workspace,
    *,
    role: str,
    suffix: str = "",
) -> tuple[APIClient, User]:
    """Create a user with ``role``, log them in, return (client, user)."""
    name = f"ak-purge-{role}{suffix}"
    set_request_tenant(tenant.id)
    try:
        user = User.objects.create(username=name, email=f"{name}@t.test", tenant=tenant)
        user.set_password("hunter2pass")
        user.save(update_fields=["password"])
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
    authed = APIClient()
    authed.credentials(HTTP_AUTHORIZATION=f"Bearer {login.json()['token']}")
    return authed, user


def _create_key(client: APIClient, name: str) -> str:
    resp = client.post("/api/v1/api-keys/", {"name": name, "scope": "read"}, format="json")
    assert resp.status_code == 201, resp.content
    return resp.json()["id"]


def _revoke(client: APIClient, key_id: str) -> None:
    resp = client.delete(f"/api/v1/api-keys/{key_id}/")
    assert resp.status_code == 204, resp.content


@pytest.mark.django_db
def test_purge_deletes_only_revoked_keys_and_reports_the_count(tenant, workspace):
    client, user = _make_authed_client(tenant, workspace, role=ROLE_ADMIN)
    live_id = _create_key(client, "still-live")
    dead_id = _create_key(client, "already-revoked")
    _revoke(client, dead_id)

    resp = client.post("/api/v1/api-keys/purge-revoked/", {}, format="json")

    assert resp.status_code == 200, resp.content
    assert resp.json() == {"deleted": 1}
    remaining = list(ApiKey.unscoped.filter(user_id=user.id).values_list("id", flat=True))
    assert [str(key_id) for key_id in remaining] == [live_id]


@pytest.mark.django_db
def test_purge_never_touches_an_active_key(tenant, workspace):
    client, user = _make_authed_client(tenant, workspace, role=ROLE_ADMIN)
    live_id = _create_key(client, "never-revoked")

    resp = client.post("/api/v1/api-keys/purge-revoked/", {}, format="json")

    assert resp.status_code == 200, resp.content
    assert resp.json() == {"deleted": 0}
    assert ApiKey.unscoped.filter(id=live_id, user_id=user.id).exists()


@pytest.mark.django_db
def test_purge_is_idempotent(tenant, workspace):
    client, user = _make_authed_client(tenant, workspace, role=ROLE_ADMIN)
    dead_id = _create_key(client, "revoked-once")
    _revoke(client, dead_id)

    first = client.post("/api/v1/api-keys/purge-revoked/", {}, format="json")
    second = client.post("/api/v1/api-keys/purge-revoked/", {}, format="json")

    assert first.json() == {"deleted": 1}
    assert second.status_code == 200
    assert second.json() == {"deleted": 0}
    assert not ApiKey.unscoped.filter(user_id=user.id).exists()


@pytest.mark.django_db
def test_purge_leaves_another_users_revoked_keys_alone(tenant, workspace):
    owner_client, owner = _make_authed_client(tenant, workspace, role=ROLE_ADMIN, suffix="-owner")
    other_client, other = _make_authed_client(tenant, workspace, role=ROLE_ADMIN, suffix="-other")
    owner_dead_id = _create_key(owner_client, "owner-revoked")
    _revoke(owner_client, owner_dead_id)

    resp = other_client.post("/api/v1/api-keys/purge-revoked/", {}, format="json")

    assert resp.status_code == 200, resp.content
    assert resp.json() == {"deleted": 0}
    assert ApiKey.unscoped.filter(id=owner_dead_id, user_id=owner.id).exists()
    assert not ApiKey.unscoped.filter(user_id=other.id).exists()


@pytest.mark.django_db
@pytest.mark.parametrize("role", [ROLE_VIEWER, ROLE_EDITOR])
def test_purge_is_admin_only(tenant, workspace, role):
    client, _ = _make_authed_client(tenant, workspace, role=role)

    resp = client.post("/api/v1/api-keys/purge-revoked/", {}, format="json")

    assert resp.status_code == 403, resp.content


@pytest.mark.django_db
def test_purge_writes_one_audit_entry_per_removed_key(tenant, workspace):
    client, user = _make_authed_client(tenant, workspace, role=ROLE_ADMIN)
    first_id = _create_key(client, "audit-one")
    second_id = _create_key(client, "audit-two")
    _revoke(client, first_id)
    _revoke(client, second_id)

    assert client.post("/api/v1/api-keys/purge-revoked/", {}, format="json").json() == {
        "deleted": 2
    }

    entries = list(
        AuditEntry.unscoped.filter(
            entity_type="ApiKey", entity_id__in=[first_id, second_id]
        ).order_by("entity_id")
    )
    assert len(entries) == 2
    assert {str(entry.entity_id) for entry in entries} == {first_id, second_id}
    assert {entry.op for entry in entries} == {AuditEntry.OP_DELETE}
    assert {entry.actor for entry in entries} == {str(user.id)}
    assert {entry.change_reason for entry in entries} == {"purge revoked API key"}
