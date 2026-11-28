"""REST coverage: ChangeRequest change-impact markers in the workflow editors.

Spec §4.5 / AC-24. Exercises both editor surfaces end to end (auth + admin gate
+ facade + store):

  * ``/api/v1/workflows/definition/*`` — the per-workspace editor accepts and
    returns the three marker booleans and rejects an invalid configuration
    with ``400 VALIDATION_ERROR``.
  * ``/api/v1/workflow-defaults/*`` — the tenant-wide default editor does the
    same.
"""
from __future__ import annotations

import pytest
from django.test import override_settings
from rest_framework.test import APIClient

from application.workspace_service import WorkspaceService
from auth_tenancy.context import AuthContext, AuthMethod
from persistence.models import Tenant, User
from persistence.tenancy import TenantContext
from workflow.definition_store import PRESET_SCHEMAS
from workflow.models import GlobalWorkflowDefinition

_JWT = {
    "AUTH_JWT_SECRET": "test-secret-not-a-real-key",
    "AUTH_JWT_ISSUER": "reqflow",
    "AUTH_JWT_AUDIENCE": "reqflow-api",
    "AUTH_JWT_TTL_SECONDS": 3600,
}

pytestmark = pytest.mark.django_db


def _admin_ctx(tenant, user):
    return AuthContext(
        user_id=user.id,
        tenant_id=tenant.id,
        active_roles=("admin",),
        auth_method=AuthMethod.BEARER_TOKEN,
    )


@pytest.fixture
def admin_client(db):
    tenant = Tenant.objects.create(name="MarkerTenant")
    TenantContext.set_tenant(tenant.id)
    user = User.objects.create(
        tenant=tenant, username="markeradmin", email="m@x.io", is_active=True
    )
    user.set_password("markerpass123")
    user.save()
    ctx = _admin_ctx(tenant, user)
    ws = WorkspaceService().create_workspace(ctx, name="WS", preset="extended")

    client = APIClient()
    with override_settings(**_JWT):
        resp = client.post(
            "/api/v1/auth/login/",
            {"username": "markeradmin", "password": "markerpass123"},
            format="json",
        )
        assert resp.status_code == 200, resp.content
        token = resp.json()["token"]
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")
    TenantContext.clear_tenant()
    return client, tenant, ws


def _edges(graph: dict) -> dict[tuple[str, str], dict]:
    return {(t["from_state"], t["to_state"]): t for t in graph["transitions"]}


@override_settings(**_JWT)
def test_workspace_editor_returns_and_updates_the_markers(admin_client) -> None:
    client, _tenant, ws = admin_client
    scope = {"workspace_id": str(ws.id), "item_type": "ChangeRequest"}

    init = client.post("/api/v1/workflows/definition/initialize/", scope, format="json")
    assert init.status_code == 201, init.content
    edges = _edges(init.json())
    gate = edges[("draft", "submitted")]
    assert gate["change_impact_gate"] is True
    assert gate["change_set_freeze"] is True
    assert gate["change_impact_refresh"] is False
    assert edges[("under_review", "approved")]["change_impact_refresh"] is True
    assert edges[("approved", "implemented")]["change_impact_refresh"] is True

    patched = client.patch(
        "/api/v1/workflows/definition/transitions/draft__submitted/",
        {**scope, "change_impact_refresh": True},
        format="json",
    )
    assert patched.status_code == 200, patched.content
    assert _edges(patched.json())[("draft", "submitted")][
        "change_impact_refresh"
    ] is True


@override_settings(**_JWT)
def test_workspace_editor_rejects_an_invalid_marker_configuration(
    admin_client,
) -> None:
    client, _tenant, ws = admin_client
    scope = {"workspace_id": str(ws.id), "item_type": "ChangeRequest"}

    init = client.post("/api/v1/workflows/definition/initialize/", scope, format="json")
    assert init.status_code == 201, init.content

    # Clearing the only gate marker → 0 gates → invalid.
    zero_gate = client.patch(
        "/api/v1/workflows/definition/transitions/draft__submitted/",
        {**scope, "change_impact_gate": False},
        format="json",
    )
    assert zero_gate.status_code == 400, zero_gate.content
    assert zero_gate.json()["error"]["code"] == "VALIDATION_ERROR"
    assert "change_impact_gate" in zero_gate.json()["error"]["message"]

    # Creating a second gate edge → 2 gates → invalid.
    two_gates = client.post(
        "/api/v1/workflows/definition/transitions/",
        {
            **scope,
            "from_state": "approved",
            "to_state": "submitted",
            "change_impact_gate": True,
        },
        format="json",
    )
    assert two_gates.status_code == 400, two_gates.content
    assert two_gates.json()["error"]["code"] == "VALIDATION_ERROR"


@override_settings(**_JWT)
def test_global_editor_accepts_the_markers(admin_client) -> None:
    client, tenant, _ws = admin_client

    # Ensure the tenant-wide ChangeRequest/ccb_approval default exists.
    GlobalWorkflowDefinition.unscoped.get_or_create(
        tenant_id=tenant.id,
        item_type="ChangeRequest",
        preset="ccb_approval",
        defaults={"workflow_json": PRESET_SCHEMAS["ccb_approval"]},
    )
    base = "/api/v1/workflow-defaults/ChangeRequest/ccb_approval/transitions"

    patched = client.patch(
        f"{base}/draft__submitted/",
        {"change_impact_refresh": True},
        format="json",
    )
    assert patched.status_code == 200, patched.content
    edges = _edges(patched.json())
    assert edges[("draft", "submitted")]["change_impact_refresh"] is True
    assert edges[("draft", "submitted")]["change_impact_gate"] is True


@override_settings(**_JWT)
def test_global_editor_rejects_an_invalid_marker_configuration(admin_client) -> None:
    client, tenant, _ws = admin_client

    GlobalWorkflowDefinition.unscoped.get_or_create(
        tenant_id=tenant.id,
        item_type="ChangeRequest",
        preset="ccb_approval",
        defaults={"workflow_json": PRESET_SCHEMAS["ccb_approval"]},
    )
    base = "/api/v1/workflow-defaults/ChangeRequest/ccb_approval/transitions"

    zero_gate = client.patch(
        f"{base}/draft__submitted/",
        {"change_impact_gate": False},
        format="json",
    )
    assert zero_gate.status_code == 400, zero_gate.content
    assert zero_gate.json()["error"]["code"] == "VALIDATION_ERROR"

    two_freezes = client.patch(
        f"{base}/submitted__under_review/",
        {"change_set_freeze": True},
        format="json",
    )
    assert two_freezes.status_code == 400, two_freezes.content
    assert two_freezes.json()["error"]["code"] == "VALIDATION_ERROR"
