"""#1707 / REQ-L2-AS-049 AC-5 — manual-override reset transport.

The reaction engine already has ``reset_override``
(``application/reaction_rules/engine.py``) and ``Artifact.manual_overrides`` is
stored on every Risk (migration 0170), but the field was not serialized on
Risk payloads and no REST route exposed the reset — the Task-15 blocker. This
file pins the thin transport:

* ``manual_overrides`` is a read-only field on the Risk response;
* ``POST /api/v1/risks/{id}/reset-override/`` recomputes the value through its
  rule, clears the marker and returns the updated risk (200 for a writer,
  403 without write authority, 404 for an unknown risk);
* the reset writes the reaction-rule protocol audit entry;
* a direct PATCH cannot clear the marker (the field is response-only); the
  reset goes through the same item-level write gate and the same engine, so a
  ``block`` rule is not bypassed (it maps to 400 RULE_BLOCKED, as on PATCH).

Engine-level reset semantics are unit-tested in
``application/tests/test_risk_severity_rule.py`` and
``application/tests/test_reaction_engine.py``.
"""
from __future__ import annotations

import uuid

import pytest
from django.core.management import call_command
from rest_framework.test import APIClient

from application.reaction_rules.severity import seed_risk_severity_rule
from audit.models import AuditEntry
from auth_tenancy.models import ROLE_ADMIN, ROLE_VIEWER, UserRole
from persistence.middleware import clear_request_tenant, set_request_tenant
from persistence.models import Artifact, Risk, Tenant, User, Workspace

pytestmark = pytest.mark.django_db

_PASSWORD = "hunter2pass"


def _setup(preset: str = "extended"):
    """Fresh tenant/workspace with an admin AND a viewer, bootstrapped + seeded.

    Mirrors ``test_risk_severity_1707._admin_client``; the viewer is added in
    the same workspace so the write-permission test has a real read-only user.
    """
    suffix = uuid.uuid4().hex[:8]
    tenant = Tenant.objects.create(
        name=f"Rst-{suffix}", slug=f"rst-{suffix}", is_active=True
    )
    admin_name = f"rst-{suffix}"
    viewer_name = f"rstv-{suffix}"
    set_request_tenant(tenant.id)
    try:
        workspace = Workspace.objects.create(
            tenant=tenant, name="reset ws", preset={"name": preset}
        )
        admin = User.objects.create(
            username=admin_name, email=f"{admin_name}@t.test", tenant=tenant
        )
        admin.set_password(_PASSWORD)
        admin.save(update_fields=["password"])
        UserRole.objects.create(
            tenant=tenant, user=admin, workspace=workspace, role=ROLE_ADMIN
        )

        viewer = User.objects.create(
            username=viewer_name, email=f"{viewer_name}@t.test", tenant=tenant
        )
        viewer.set_password(_PASSWORD)
        viewer.save(update_fields=["password"])
        UserRole.objects.create(
            tenant=tenant, user=viewer, workspace=workspace, role=ROLE_VIEWER
        )
    finally:
        clear_request_tenant()

    call_command("bootstrap_attribute_definitions", tenant=str(tenant.id))
    # The shipped rule is the write policy of severity; a real deployment
    # always has it (same setup as test_risk_severity_1707).
    seed_risk_severity_rule(tenant.id)

    admin_client = APIClient()
    login = admin_client.post(
        "/api/v1/auth/login/",
        {"username": admin_name, "password": _PASSWORD},
        format="json",
    )
    assert login.status_code == 200, login.content
    admin_client.credentials(
        HTTP_AUTHORIZATION=f"Bearer {login.json()['token']}"
    )

    viewer_client = APIClient()
    vlogin = viewer_client.post(
        "/api/v1/auth/login/",
        {"username": viewer_name, "password": _PASSWORD},
        format="json",
    )
    assert vlogin.status_code == 200, vlogin.content
    viewer_client.credentials(
        HTTP_AUTHORIZATION=f"Bearer {vlogin.json()['token']}"
    )

    return admin_client, viewer_client, workspace, tenant


def _make_manual_risk(client: APIClient, workspace: Workspace) -> str:
    """High prob/impact with a divergent low severity -> manual override."""
    resp = client.post(
        "/api/v1/risks/",
        {
            "workspace_id": str(workspace.id),
            "title": "Override risk",
            "probability": "high",
            "impact": "high",
            "severity": "low",
        },
        format="json",
    )
    assert resp.status_code == 201, resp.content
    body = resp.json()
    assert body["severity"] == "low", "the divergent client value is kept"
    return body["id"]


# ---------------------------------------------------------------------------
# Serializer: manual_overrides is readable
# ---------------------------------------------------------------------------


def test_manual_overrides_is_serialized_on_the_risk_response() -> None:
    client, _, workspace, _ = _setup()
    risk_id = _make_manual_risk(client, workspace)

    detail = client.get(f"/api/v1/risks/{risk_id}/")

    assert detail.status_code == 200, detail.content
    body = detail.json()
    assert body["artifact_id"], "the Risk response still carries its artifact id"
    assert body["manual_overrides"] == ["severity"]


# ---------------------------------------------------------------------------
# Reset route: 200 + recompute + clear marker
# ---------------------------------------------------------------------------


def test_reset_override_recomputes_and_clears_the_marker() -> None:
    client, _, workspace, _ = _setup()
    risk_id = _make_manual_risk(client, workspace)

    resp = client.post(
        f"/api/v1/risks/{risk_id}/reset-override/",
        {"attribute": "severity"},
        format="json",
    )

    assert resp.status_code == 200, resp.content
    body = resp.json()
    # high probability x high impact -> matrix severity "high"; the divergent
    # manual "low" is discarded and control returns to the rule.
    assert body["severity"] == "high"
    assert body["manual_overrides"] == []

    artifact = Artifact.unscoped.get(id=body["artifact_id"])
    assert list(artifact.manual_overrides or []) == []
    risk = Risk.unscoped.get(id=risk_id)
    assert risk.severity == "high"


def test_reset_override_requires_the_attribute_field() -> None:
    client, _, workspace, _ = _setup()
    risk_id = _make_manual_risk(client, workspace)

    resp = client.post(
        f"/api/v1/risks/{risk_id}/reset-override/", {}, format="json"
    )

    assert resp.status_code == 400, resp.content
    # The marker must survive a rejected request.
    detail = client.get(f"/api/v1/risks/{risk_id}/").json()
    assert detail["manual_overrides"] == ["severity"]


# ---------------------------------------------------------------------------
# Permission / existence gates
# ---------------------------------------------------------------------------


def test_reset_override_requires_write_permission() -> None:
    admin_client, viewer_client, workspace, _ = _setup()
    risk_id = _make_manual_risk(admin_client, workspace)

    resp = viewer_client.post(
        f"/api/v1/risks/{risk_id}/reset-override/",
        {"attribute": "severity"},
        format="json",
    )

    assert resp.status_code == 403, resp.content
    # A denied reset must leave the marker in place.
    detail = admin_client.get(f"/api/v1/risks/{risk_id}/").json()
    assert detail["manual_overrides"] == ["severity"]


def test_reset_override_unknown_risk_is_404() -> None:
    client, _, _, _ = _setup()
    unknown = uuid.uuid4()

    resp = client.post(
        f"/api/v1/risks/{unknown}/reset-override/",
        {"attribute": "severity"},
        format="json",
    )

    assert resp.status_code == 404, resp.content


# ---------------------------------------------------------------------------
# Audit / protocol
# ---------------------------------------------------------------------------


def test_reset_override_writes_the_reaction_protocol_audit() -> None:
    client, _, workspace, tenant = _setup()
    risk_id = _make_manual_risk(client, workspace)

    resp = client.post(
        f"/api/v1/risks/{risk_id}/reset-override/",
        {"attribute": "severity"},
        format="json",
    )
    assert resp.status_code == 200, resp.content

    set_request_tenant(tenant.id)
    try:
        reports = AuditEntry.objects.filter(
            entity_id=risk_id, details__has_key="reaction_rules"
        )
        assert reports.exists(), "expected a reaction-rules protocol audit entry"
    finally:
        clear_request_tenant()


# ---------------------------------------------------------------------------
# No write bypass: the marker is response-only
# ---------------------------------------------------------------------------


def test_manual_overrides_is_read_only_on_the_write_surface() -> None:
    client, _, workspace, _ = _setup()
    risk_id = _make_manual_risk(client, workspace)
    artifact_id = client.get(f"/api/v1/risks/{risk_id}/").json()["artifact_id"]

    # A direct PATCH must not clear the marker. The field is read_only, so the
    # transport either ignores it (200) or rejects the unexpected input (400);
    # in both cases the stored marker survives -- the reset action is the only
    # supported write path and it runs through the engine + write gate.
    direct = client.patch(
        f"/api/v1/risks/{risk_id}/",
        {"manual_overrides": []},
        format="json",
    )
    assert direct.status_code in (200, 400), direct.content

    assert list(
        Artifact.unscoped.get(id=artifact_id).manual_overrides or []
    ) == ["severity"]

    # The dedicated action does what the direct write could not.
    reset = client.post(
        f"/api/v1/risks/{risk_id}/reset-override/",
        {"attribute": "severity"},
        format="json",
    )
    assert reset.status_code == 200, reset.content
    assert reset.json()["manual_overrides"] == []
