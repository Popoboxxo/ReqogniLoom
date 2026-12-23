"""#1707 / SPEC-reaction-rules 7.4 — ``Risk.severity`` on the REST surface.

The value is writable as an enum, its write policy belongs to the shipped
``risk_severity`` reaction rule: an omitted value is computed, a matrix-
conforming client value counts as computed and a deviating one is accepted,
kept and marked as a manual override (the deliberate #1707 contract break).
The former ``editable="automation"`` write lock no longer exists for severity.

The definition shape (one carrier, ``enum`` type, per-preset visibility) is
covered in ``attribute_definitions/tests/test_risk_severity_1707.py``; the rule
itself in ``application/tests/test_risk_severity_rule.py``.
"""
from __future__ import annotations

import importlib
import uuid
from types import SimpleNamespace

import pytest
from django.apps import apps as django_apps
from django.core.management import call_command
from django.db import connection
from rest_framework.test import APIClient

from application.cache_invalidation import invalidate_workspace_caches
from application.reaction_rules.severity import seed_risk_severity_rule
from attribute_definitions.models import (
    GlobalAttributeDefinition,
    WorkspaceAttributeDefinition,
)
from auth_tenancy.models import ROLE_ADMIN, UserRole
from persistence.middleware import clear_request_tenant, set_request_tenant
from persistence.models import Artifact, Risk, Tenant, User, Workspace

pytestmark = pytest.mark.django_db

_PASSWORD = "hunter2pass"


def _admin_client(preset: str = "extended") -> tuple[APIClient, Workspace]:
    """Fresh tenant/workspace/admin on *preset*, bootstrapped and logged in."""
    suffix = uuid.uuid4().hex[:8]
    tenant = Tenant.objects.create(
        name=f"Sev-{suffix}", slug=f"sev-{suffix}", is_active=True
    )
    set_request_tenant(tenant.id)
    try:
        workspace = Workspace.objects.create(
            tenant=tenant, name="severity ws", preset={"name": preset}
        )
        user = User.objects.create(
            username=f"sev-{suffix}", email=f"sev-{suffix}@t.test", tenant=tenant
        )
        user.set_password(_PASSWORD)
        user.save(update_fields=["password"])
        UserRole.objects.create(
            tenant=tenant, user=user, workspace=workspace, role=ROLE_ADMIN
        )
    finally:
        clear_request_tenant()

    call_command("bootstrap_attribute_definitions", tenant=str(tenant.id))
    # The shipped rule is the write policy of severity
    # (SPEC-reaction-rules 7.4); a real deployment always has it.
    seed_risk_severity_rule(tenant.id)

    client = APIClient()
    login = client.post(
        "/api/v1/auth/login/",
        {"username": user.username, "password": _PASSWORD},
        format="json",
    )
    assert login.status_code == 200, login.content
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {login.json()['token']}")
    return client, workspace


def _create(client: APIClient, workspace: Workspace, **extra) -> object:
    body = {"workspace_id": str(workspace.id), "title": "Severity risk", **extra}
    return client.post("/api/v1/risks/", body, format="json")


# ---------------------------------------------------------------------------
# Writable enum
# ---------------------------------------------------------------------------


def test_create_with_severity_is_persisted_and_read_back() -> None:
    client, workspace = _admin_client()
    created = _create(client, workspace, severity="high", probability="low", impact="low")

    assert created.status_code == 201, created.content
    body = created.json()
    assert body["severity"] == "high", "the client value wins over the score"
    assert body["risk_score"] == 1, "low x low"

    detail = client.get(f"/api/v1/risks/{body['id']}/")
    assert detail.status_code == 200, detail.content
    assert detail.json()["severity"] == "high"


def test_patch_with_severity_is_writable() -> None:
    client, workspace = _admin_client()
    risk_id = _create(client, workspace, severity="low").json()["id"]

    patched = client.patch(
        f"/api/v1/risks/{risk_id}/", {"severity": "high"}, format="json"
    )

    assert patched.status_code == 200, patched.content
    assert patched.json()["severity"] == "high"


def test_numeric_severity_is_rejected_with_the_enum_message() -> None:
    client, workspace = _admin_client()
    resp = _create(client, workspace, severity=7)

    assert resp.status_code == 400, resp.content
    details = {detail["field"]: detail["errors"] for detail in resp.json()["error"]["details"]}
    assert "severity" in details
    assert any("valid choice" in message for message in details["severity"]), details


def test_omitted_severity_is_computed_by_the_shipped_rule() -> None:
    client, workspace = _admin_client()
    created = _create(client, workspace, probability="high", impact="high")

    assert created.status_code == 201, created.content
    body = created.json()
    assert body["risk_score"] == 9
    assert body["severity"] == "high", "9 >= 9 -> high"


def test_patch_without_severity_does_not_touch_it() -> None:
    client, workspace = _admin_client()
    risk_id = _create(client, workspace, severity="high").json()["id"]

    patched = client.patch(
        f"/api/v1/risks/{risk_id}/",
        {"probability": "low", "impact": "low"},
        format="json",
    )

    assert patched.status_code == 200, patched.content
    body = patched.json()
    assert body["risk_score"] == 1, "the score is still recomputed"
    assert body["severity"] == "high", "a manual severity survives a score change"


# ---------------------------------------------------------------------------
# #1707 contract break (SPEC-reaction-rules 7.4 / section 13 decision 4)
# ---------------------------------------------------------------------------


def _manual_overrides(client: APIClient, risk_id: str) -> list[str]:
    detail = client.get(f"/api/v1/risks/{risk_id}/")
    assert detail.status_code == 200, detail.content
    artifact = Artifact.unscoped.get(id=detail.json()["artifact_id"])
    return list(artifact.manual_overrides or [])


def test_divergent_client_value_is_accepted_kept_and_marked_manual() -> None:
    """It used to be a 400 under ``editable="automation"``; now it is manual."""
    client, workspace = _admin_client()
    created = _create(
        client, workspace, severity="low", probability="high", impact="high"
    )

    assert created.status_code == 201, created.content
    body = created.json()
    assert body["severity"] == "low", "the client value is kept"
    assert _manual_overrides(client, body["id"]) == ["severity"]


def test_conforming_client_value_is_computed_not_manual() -> None:
    client, workspace = _admin_client()
    created = _create(
        client, workspace, severity="high", probability="high", impact="high"
    )

    assert created.status_code == 201, created.content
    assert created.json()["severity"] == "high"
    assert _manual_overrides(client, created.json()["id"]) == []


def test_divergent_patch_is_accepted_and_marked_manual() -> None:
    client, workspace = _admin_client()
    risk_id = _create(client, workspace, probability="high", impact="high").json()["id"]

    patched = client.patch(
        f"/api/v1/risks/{risk_id}/", {"severity": "medium"}, format="json"
    )

    assert patched.status_code == 200, patched.content
    assert patched.json()["severity"] == "medium"
    assert _manual_overrides(client, risk_id) == ["severity"]


def test_unassessed_severity_is_served_as_null() -> None:
    """"Nicht bewertet" is a real read value: null, not an invented "low"."""
    client, workspace = _admin_client()
    artifact = Artifact.unscoped.create(
        tenant_id=workspace.tenant_id,
        workspace=workspace,
        artifact_type="Risk",
    )
    risk = Risk.unscoped.create(
        tenant_id=workspace.tenant_id,
        workspace_id=workspace.id,
        artifact=artifact,
        title="Unassessed",
        probability="high",
        impact="high",
        severity=None,
        risk_score=9,
    )

    detail = client.get(f"/api/v1/risks/{risk.id}/")

    assert detail.status_code == 200, detail.content
    assert detail.json()["severity"] is None


@pytest.mark.parametrize("preset", ["minimal", "standard", "extended"])
def test_severity_is_writable_in_every_rigor_preset(preset: str) -> None:
    """The manual default must not depend on the workspace's rigor stage."""
    client, workspace = _admin_client(preset=preset)

    created = _create(client, workspace, severity="medium")

    assert created.status_code == 201, created.content
    assert created.json()["severity"] == "medium"


# ---------------------------------------------------------------------------
# Upgrade of a definition stored before 7.4
# ---------------------------------------------------------------------------

_SEVERITY_WRITABLE_MIGRATION = importlib.import_module(
    "attribute_definitions.migrations.0015_risk_severity_writable"
)


def _severity(definition: WorkspaceAttributeDefinition | GlobalAttributeDefinition) -> dict:
    return next(
        attribute
        for attribute in definition.definition_json["attributes"]
        if attribute["name"] == "severity"
    )


def _store_automation_severity(
    definition: WorkspaceAttributeDefinition | GlobalAttributeDefinition,
) -> None:
    """Simulate a definition stored before 7.4: the old automation write lock."""
    _severity(definition)["editable"] = "automation"
    definition.save(update_fields=["definition_json"])
    workspace = getattr(definition, "workspace_id", None)
    if workspace is not None:
        invalidate_workspace_caches(workspace)


def test_the_upgrade_migration_unlocks_a_stored_automation_severity() -> None:
    """A stored ``editable="automation"`` is migrated, not just freshly seeded.

    The generic attribute gate rejects every client value for an ``automation``
    attribute -- including a PATCH that only resends the stored severity -- and
    the bootstrap deliberately leaves existing rows alone. Without the upgrade
    migration the #1707 contract break never reaches such a workspace.
    """
    client, workspace = _admin_client()
    created = _create(
        client, workspace, severity="low", probability="high", impact="high"
    )
    assert created.status_code == 201, created.content
    risk_id = created.json()["id"]

    # Both storage levels: the materialized workspace copy and a global default.
    workspace_definition = WorkspaceAttributeDefinition.unscoped.get(
        workspace_id=workspace.id, item_type="Risk"
    )
    global_definition = GlobalAttributeDefinition.unscoped.get(
        tenant_id=workspace.tenant_id, item_type="Risk", preset="extended"
    )
    _store_automation_severity(workspace_definition)
    _store_automation_severity(global_definition)

    rejected = client.patch(
        f"/api/v1/risks/{risk_id}/", {"severity": "low"}, format="json"
    )
    assert rejected.status_code == 400, rejected.content
    assert "derived automatically" in rejected.content.decode()

    # A second run is the documented no-op (idempotent data migration).
    for _ in range(2):
        _SEVERITY_WRITABLE_MIGRATION.forwards(
            django_apps, SimpleNamespace(connection=connection)
        )

    for definition in (
        WorkspaceAttributeDefinition.unscoped.get(pk=workspace_definition.pk),
        GlobalAttributeDefinition.unscoped.get(pk=global_definition.pk),
    ):
        assert _severity(definition)["editable"] is True

    patched = client.patch(
        f"/api/v1/risks/{risk_id}/", {"severity": "low"}, format="json"
    )
    assert patched.status_code == 200, patched.content
    assert patched.json()["severity"] == "low"
