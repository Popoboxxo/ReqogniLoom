"""#2456 -- ``capture_enabled`` is visible and changeable through the API.

The per-key capture right (ADR-032) is a privacy switch: before this change it
was settable only at creation and readable only via the database, so an
operator could neither audit it nor turn "Listening" on later.

Covered here:
* ``GET /api/v1/api-keys/`` and ``GET .../<pk>/`` expose the flag,
* ``PATCH .../<pk>/`` toggles it (persisted, effective immediately),
* a foreign key answers 404 (never 403 -- existence is not disclosed),
* a non-boolean value or an unknown field is a 400.
"""
from __future__ import annotations

import pytest
from rest_framework.test import APIClient

from auth_tenancy.models import ROLE_ADMIN, ApiKey, UserRole
from persistence.middleware import clear_request_tenant, set_request_tenant
from persistence.models import Tenant, User, Workspace

_URL = "/api/v1/api-keys/"


def _make_member(tenant: Tenant, *, name: str, role: str = ROLE_ADMIN) -> User:
    set_request_tenant(tenant.id)
    try:
        workspace = Workspace.objects.create(
            tenant=tenant, name=f"WS-{name}", preset={"name": "extended"}
        )
        user = User.objects.create(
            username=name, email=f"{name}@t.test", tenant=tenant
        )
        user.set_password("hunter2pass")
        user.save(update_fields=["password"])
        UserRole.objects.create(
            tenant=tenant, user=user, workspace=workspace, role=role
        )
        return user
    finally:
        clear_request_tenant()


def _client_for(user: User) -> APIClient:
    client = APIClient()
    login = client.post(
        "/api/v1/auth/login/",
        {"username": user.username, "password": "hunter2pass"},
        format="json",
    )
    assert login.status_code == 200, login.content
    return client


def _create_key(client: APIClient, name: str) -> dict:
    response = client.post(_URL, {"name": name}, format="json")
    assert response.status_code == 201, response.content
    return response.json()


@pytest.fixture
def tenant(db) -> Tenant:
    return Tenant.objects.create(
        name="AK-2456", slug="ak-capture-2456", is_active=True
    )


@pytest.mark.django_db
def test_list_and_retrieve_expose_capture_enabled(tenant):
    alice = _make_member(tenant, name="ak-2456-alice")
    client = _client_for(alice)
    created = _create_key(client, "capture-visible")

    listing = client.get(_URL)
    assert listing.status_code == 200
    row = next(k for k in listing.json()["results"] if k["id"] == created["id"])
    assert row["capture_enabled"] is False

    detail = client.get(f"{_URL}{created['id']}/")
    assert detail.status_code == 200
    assert detail.json()["capture_enabled"] is False


@pytest.mark.django_db
def test_patch_toggles_capture_enabled(tenant):
    alice = _make_member(tenant, name="ak-2456-bob")
    client = _client_for(alice)
    created = _create_key(client, "capture-toggle")

    patched = client.patch(
        f"{_URL}{created['id']}/", {"capture_enabled": True}, format="json"
    )
    assert patched.status_code == 200, patched.content
    assert patched.json()["capture_enabled"] is True
    assert ApiKey.unscoped.get(id=created["id"]).capture_enabled is True

    # Immediately effective: the list reads the stored row, no restart.
    row = next(
        k
        for k in client.get(_URL).json()["results"]
        if k["id"] == created["id"]
    )
    assert row["capture_enabled"] is True

    off = client.patch(
        f"{_URL}{created['id']}/", {"capture_enabled": False}, format="json"
    )
    assert off.status_code == 200
    assert off.json()["capture_enabled"] is False


@pytest.mark.django_db
def test_patch_on_a_foreign_key_is_404(tenant):
    alice = _make_member(tenant, name="ak-2456-carol")
    bob = _make_member(tenant, name="ak-2456-dave")
    created = _create_key(_client_for(alice), "capture-foreign")

    response = _client_for(bob).patch(
        f"{_URL}{created['id']}/", {"capture_enabled": True}, format="json"
    )

    assert response.status_code == 404, response.content
    assert ApiKey.unscoped.get(id=created["id"]).capture_enabled is False


@pytest.mark.django_db
@pytest.mark.parametrize(
    "body",
    [
        {"capture_enabled": "maybe"},
        {"capture_enabled": None},
        {"unknown_field": True},
        {},
    ],
)
def test_patch_rejects_an_invalid_body(tenant, body):
    alice = _make_member(tenant, name="ak-2456-erin")
    client = _client_for(alice)
    created = _create_key(client, "capture-invalid")

    response = client.patch(f"{_URL}{created['id']}/", body, format="json")

    assert response.status_code == 400, response.content
    assert response.json()["error"]["code"] == "VALIDATION_ERROR"
