"""REST parity for the S5.5 free-text addendum rule.

Spec 2026-11-28 §4.4/§4.5 + plan slice S5.5: the rule lives in
``ChangeRequestService.update_change_request``, and this suite proves the REST
transport surfaces *exactly* its verdict — a 400 with the service message for a
missing override reason, a persisted ``impact_source="hybrid"`` round-trip for a
complete write, and no behaviour change on ``standard``.

Drives the real middleware stack (JWT login, RBAC, service layer, database) —
no mocked service, because the point is the parity with MCP.
"""
from __future__ import annotations

import uuid

import pytest
from rest_framework.test import APIClient

from auth_tenancy.models import ROLE_ADMIN, UserRole
from persistence.middleware import clear_request_tenant, set_request_tenant
from persistence.models import Tenant, User, Workspace

pytestmark = pytest.mark.django_db

_PASSWORD = "hunter2pass"


def _scenario(tier: str = "extended") -> tuple[Tenant, User, Workspace]:
    suffix = uuid.uuid4().hex[:8]
    tenant = Tenant.objects.create(
        name=f"T-{suffix}", slug=f"ft-{suffix}", is_active=True
    )
    user = User.objects.create(
        username=f"ft-{suffix}", email=f"ft-{suffix}@t.test", tenant=tenant
    )
    user.set_password(_PASSWORD)
    user.save(update_fields=["password"])

    set_request_tenant(tenant.id)
    try:
        workspace = Workspace.objects.create(
            tenant=tenant, name=f"FT WS {suffix}", preset={"name": tier}
        )
        UserRole.objects.create(
            tenant=tenant, user=user, workspace=workspace, role=ROLE_ADMIN
        )
    finally:
        clear_request_tenant()
    return tenant, user, workspace


def _client(user: User) -> APIClient:
    client = APIClient()
    login = client.post(
        "/api/v1/auth/login/",
        {"username": user.username, "password": _PASSWORD},
        format="json",
    )
    assert login.status_code == 200, login.content
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {login.json()['token']}")
    return client


def _create_cr(client: APIClient, workspace: Workspace) -> str:
    created = client.post(
        "/api/v1/change-requests/",
        {
            "workspace_id": str(workspace.id),
            "title": "Rework the interface",
            "description": "we need to change X",
        },
        format="json",
    )
    assert created.status_code == 201, created.content
    return created.json()["id"]


def test_patch_assessment_without_reason_returns_400() -> None:
    _tenant, user, workspace = _scenario("extended")
    client = _client(user)
    cr_id = _create_cr(client, workspace)

    resp = client.patch(
        f"/api/v1/change-requests/{cr_id}/",
        {"impact_assessment": "touches two subsystems"},
        format="json",
    )

    assert resp.status_code == 400, resp.content
    assert "impact_override_reason" in resp.json()["error"]["message"]

    detail = client.get(f"/api/v1/change-requests/{cr_id}/")
    assert detail.json()["impact_assessment"] == ""
    assert detail.json()["impact_source"] == "none"


def test_patch_assessment_with_reason_sets_hybrid_and_round_trips() -> None:
    _tenant, user, workspace = _scenario("extended")
    client = _client(user)
    cr_id = _create_cr(client, workspace)

    resp = client.patch(
        f"/api/v1/change-requests/{cr_id}/",
        {
            "impact_assessment": "touches two subsystems",
            "impact_override_reason": "CCB agreed on the addendum",
        },
        format="json",
    )

    assert resp.status_code == 200, resp.content
    body = resp.json()
    assert body["impact_override_reason"] == "CCB agreed on the addendum"

    detail = client.get(f"/api/v1/change-requests/{cr_id}/").json()
    assert detail["impact_assessment"] == "touches two subsystems"
    assert detail["impact_override_reason"] == "CCB agreed on the addendum"
    assert detail["impact_source"] == "hybrid"


def test_patch_reason_only_does_not_flip_the_source() -> None:
    _tenant, user, workspace = _scenario("extended")
    client = _client(user)
    cr_id = _create_cr(client, workspace)

    resp = client.patch(
        f"/api/v1/change-requests/{cr_id}/",
        {"impact_override_reason": "planned justification"},
        format="json",
    )

    assert resp.status_code == 200, resp.content
    detail = client.get(f"/api/v1/change-requests/{cr_id}/").json()
    assert detail["impact_override_reason"] == "planned justification"
    assert detail["impact_source"] == "none"


def test_patch_assessment_over_cap_returns_400() -> None:
    _tenant, user, workspace = _scenario("extended")
    client = _client(user)
    cr_id = _create_cr(client, workspace)

    resp = client.patch(
        f"/api/v1/change-requests/{cr_id}/",
        {
            "impact_assessment": "x" * 10_001,
            "impact_override_reason": "why",
        },
        format="json",
    )

    assert resp.status_code == 400, resp.content


def test_standard_tier_still_accepts_the_addendum_without_a_reason() -> None:
    _tenant, user, workspace = _scenario("standard")
    client = _client(user)
    cr_id = _create_cr(client, workspace)

    resp = client.patch(
        f"/api/v1/change-requests/{cr_id}/",
        {"impact_assessment": "free text, no reason needed"},
        format="json",
    )

    assert resp.status_code == 200, resp.content
    detail = client.get(f"/api/v1/change-requests/{cr_id}/").json()
    assert detail["impact_assessment"] == "free text, no reason needed"
    assert detail["impact_override_reason"] == ""
    assert detail["impact_source"] == "none"
