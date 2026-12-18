"""REST surface for attribute definitions (spec section 5)."""
from __future__ import annotations

import uuid

import pytest

from attribute_definitions.global_definition_store import GlobalAttributeDefinitionStore

TITLE = {"name": "title", "kind": "core", "type": "text"}


@pytest.fixture
def seeded(tenant_fixture):
    store = GlobalAttributeDefinitionStore()
    for preset in ("minimal", "standard", "extended"):
        store.initialize(tenant_fixture.id, "Risk", preset, [TITLE])
    return store


@pytest.mark.django_db
def test_get_global_returns_an_uninitialized_stub_instead_of_404(admin_client) -> None:
    response = admin_client.get("/api/v1/attribute-defaults/Icd/minimal/")
    assert response.status_code == 200
    assert response.json()["initialized"] is False
    assert response.json()["attributes"] == []


@pytest.mark.django_db
def test_get_global_requires_admin(editor_client, seeded) -> None:
    response = editor_client.get("/api/v1/attribute-defaults/Risk/standard/")
    assert response.status_code == 403


@pytest.mark.django_db
def test_list_globals(admin_client, seeded) -> None:
    response = admin_client.get("/api/v1/attribute-defaults/?item_type=Risk")
    assert response.status_code == 200
    assert len(response.json()["definitions"]) == 3


@pytest.mark.django_db
def test_put_global_updates_and_reports_the_propagated_count(admin_client, seeded) -> None:
    response = admin_client.put(
        "/api/v1/attribute-defaults/Risk/standard/",
        {"attributes": [dict(TITLE, required=True)]},
        format="json",
    )
    assert response.status_code == 200
    body = response.json()
    assert body["attributes"][0]["required"] is True
    assert body["propagated_workspace_count"] == 0
    assert body["version"] == 2


@pytest.mark.django_db
def test_put_global_persists_a_given_sections_list(admin_client, seeded) -> None:
    response = admin_client.put(
        "/api/v1/attribute-defaults/Risk/standard/",
        {"attributes": [TITLE], "sections": [{"name": "general", "visible": False}]},
        format="json",
    )
    assert response.status_code == 200
    assert response.json()["sections"] == [
        {"name": "general", "order": 0, "visible": False, "layout": "full"}
    ]


@pytest.mark.django_db
def test_put_global_rejects_a_non_list_sections_with_400(admin_client, seeded) -> None:
    response = admin_client.put(
        "/api/v1/attribute-defaults/Risk/standard/",
        {"attributes": [TITLE], "sections": "nope"},
        format="json",
    )
    assert response.status_code == 400


@pytest.mark.django_db
def test_put_global_rejects_a_core_rename_with_400(admin_client, seeded) -> None:
    response = admin_client.put(
        "/api/v1/attribute-defaults/Risk/standard/",
        {"attributes": [{"name": "headline", "kind": "core", "type": "text"}]},
        format="json",
    )
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "VALIDATION_ERROR"


@pytest.mark.django_db
def test_put_global_of_an_uninitialized_row_is_404(admin_client) -> None:
    response = admin_client.put(
        "/api/v1/attribute-defaults/Icd/minimal/",
        {"attributes": [TITLE]},
        format="json",
    )
    assert response.status_code == 404


@pytest.mark.django_db
def test_put_global_without_an_attributes_key_is_400(admin_client, seeded) -> None:
    response = admin_client.put(
        "/api/v1/attribute-defaults/Risk/standard/", {}, format="json"
    )
    assert response.status_code == 400


@pytest.mark.django_db
def test_post_global_creates_an_extended_attribute(admin_client, seeded) -> None:
    response = admin_client.post(
        "/api/v1/attribute-defaults/Risk/standard/",
        {"name": "risk_comment", "kind": "extended", "type": "text"},
        format="json",
    )
    assert response.status_code == 201
    assert "risk_comment" in [a["name"] for a in response.json()["attributes"]]


@pytest.mark.django_db
def test_post_global_rejects_a_colliding_name_with_400(admin_client, seeded) -> None:
    response = admin_client.post(
        "/api/v1/attribute-defaults/Risk/standard/",
        {"name": "title", "kind": "extended", "type": "text"},
        format="json",
    )
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "VALIDATION_ERROR"


@pytest.mark.django_db
def test_post_global_requires_admin(editor_client, seeded) -> None:
    response = editor_client.post(
        "/api/v1/attribute-defaults/Risk/standard/",
        {"name": "risk_comment", "kind": "extended", "type": "text"},
        format="json",
    )
    assert response.status_code == 403


@pytest.mark.django_db
def test_delete_global_removes_an_extended_attribute(admin_client, tenant_fixture) -> None:
    GlobalAttributeDefinitionStore().initialize(
        tenant_fixture.id, "Risk", "standard",
        [TITLE, {"name": "note", "kind": "extended", "type": "text"}],
    )
    response = admin_client.delete(
        "/api/v1/attribute-defaults/Risk/standard/?name=note"
    )
    assert response.status_code == 200
    assert "note" not in [a["name"] for a in response.json()["attributes"]]


@pytest.mark.django_db
def test_delete_global_rejects_a_core_attribute_with_400(admin_client, seeded) -> None:
    response = admin_client.delete(
        "/api/v1/attribute-defaults/Risk/standard/?name=title"
    )
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "VALIDATION_ERROR"


@pytest.mark.django_db
def test_get_conflicted_workspace_definition_returns_409(
    editor_client, tenant_fixture, workspace_fixture, seeded
) -> None:
    from attribute_definitions.workspace_definition_store import (
        WorkspaceAttributeDefinitionStore,
    )

    attributes = [TITLE, {"name": "legacy_note", "kind": "extended", "type": "text"}]
    seeded.update(tenant_fixture.id, "Risk", "extended", attributes)
    store = WorkspaceAttributeDefinitionStore()
    store.resolve(tenant_fixture.id, workspace_fixture.id, "Risk", "extended")
    store.update(tenant_fixture.id, workspace_fixture.id, "Risk", attributes)

    response = editor_client.get(
        f"/api/v1/workspaces/{workspace_fixture.id}/attribute-definitions/Risk/"
    )

    assert response.status_code == 409
    assert response.json() == {
        "error": {
            "code": "CONFLICT",
            "message": (
                "Customized definition 'Risk' uses preset 'extended', but workspace "
                "requests 'standard'; target preset lacks: legacy_note. "
                "Reconcile the customization or explicitly reset it."
            ),
            "details": [],
            # R2A-001: the error envelope mirrors the X-Request-ID header.
            "request_id": response.headers["X-Request-ID"],
        }
    }
    row = store.get(tenant_fixture.id, workspace_fixture.id, "Risk")
    assert row.preset == "extended"
    assert row.is_customized is True


@pytest.mark.django_db
def test_get_workspace_definition_is_open_to_a_non_admin(
    editor_client, workspace_fixture, seeded
) -> None:
    response = editor_client.get(
        f"/api/v1/workspaces/{workspace_fixture.id}/attribute-definitions/Risk/"
    )
    assert response.status_code == 200
    assert response.json()["is_customized"] is False


@pytest.mark.django_db
def test_put_workspace_definition_requires_admin(
    editor_client, workspace_fixture, seeded
) -> None:
    response = editor_client.put(
        f"/api/v1/workspaces/{workspace_fixture.id}/attribute-definitions/Risk/",
        {"attributes": [TITLE]},
        format="json",
    )
    assert response.status_code == 403


@pytest.mark.django_db
def test_put_then_reset_workspace_definition(
    admin_client, workspace_fixture, seeded
) -> None:
    base = f"/api/v1/workspaces/{workspace_fixture.id}/attribute-definitions/Risk/"
    admin_client.get(base)
    put = admin_client.put(
        base,
        {"attributes": [TITLE, {"name": "note", "kind": "extended", "type": "text"}]},
        format="json",
    )
    assert put.status_code == 200
    assert put.json()["is_customized"] is True

    reset = admin_client.post(f"{base}reset/", {}, format="json")
    assert reset.status_code == 200
    assert reset.json()["is_customized"] is False
    assert [a["name"] for a in reset.json()["attributes"]] == ["title"]


@pytest.mark.django_db
def test_post_workspace_creates_a_workspace_only_attribute(
    admin_client, workspace_fixture, seeded
) -> None:
    response = admin_client.post(
        f"/api/v1/workspaces/{workspace_fixture.id}/attribute-definitions/Risk/",
        {"name": "risk_comment", "kind": "extended", "type": "text"},
        format="json",
    )
    assert response.status_code == 201
    body = response.json()
    assert body["is_customized"] is True
    assert "risk_comment" in [a["name"] for a in body["attributes"]]


@pytest.mark.django_db
def test_post_workspace_requires_admin(editor_client, workspace_fixture, seeded) -> None:
    response = editor_client.post(
        f"/api/v1/workspaces/{workspace_fixture.id}/attribute-definitions/Risk/",
        {"name": "risk_comment", "kind": "extended", "type": "text"},
        format="json",
    )
    assert response.status_code == 403


@pytest.mark.django_db
def test_delete_workspace_rejects_a_core_attribute_with_400(
    admin_client, workspace_fixture, seeded
) -> None:
    response = admin_client.delete(
        f"/api/v1/workspaces/{workspace_fixture.id}/attribute-definitions/Risk/?name=title"
    )
    assert response.status_code == 400  # 'title' is kind="core"


@pytest.mark.django_db
def test_delete_workspace_removes_an_extended_attribute(
    admin_client, workspace_fixture, seeded
) -> None:
    admin_client.post(
        f"/api/v1/workspaces/{workspace_fixture.id}/attribute-definitions/Risk/",
        {"name": "risk_comment", "kind": "extended", "type": "text"},
        format="json",
    )
    response = admin_client.delete(
        f"/api/v1/workspaces/{workspace_fixture.id}/attribute-definitions/Risk/"
        f"?name=risk_comment"
    )
    assert response.status_code == 200
    assert "risk_comment" not in [a["name"] for a in response.json()["attributes"]]


@pytest.mark.django_db
def test_get_usage_count_of_an_unreferenced_attribute_is_zero(
    admin_client, workspace_fixture, seeded
) -> None:
    response = admin_client.get(
        f"/api/v1/workspaces/{workspace_fixture.id}/attribute-definitions/Risk/usage/"
        f"?name=note"
    )
    assert response.status_code == 200
    assert response.json()["count"] == 0


@pytest.mark.django_db
def test_get_usage_count_requires_admin(editor_client, workspace_fixture, seeded) -> None:
    response = editor_client.get(
        f"/api/v1/workspaces/{workspace_fixture.id}/attribute-definitions/Risk/usage/"
        f"?name=note"
    )
    assert response.status_code == 403


@pytest.mark.django_db
def test_get_usage_count_without_a_name_is_400(
    admin_client, workspace_fixture, seeded
) -> None:
    response = admin_client.get(
        f"/api/v1/workspaces/{workspace_fixture.id}/attribute-definitions/Risk/usage/"
    )
    assert response.status_code == 400


@pytest.mark.django_db
def test_export_global_returns_a_re_importable_document(admin_client, seeded) -> None:
    response = admin_client.get("/api/v1/attribute-defaults/Risk/standard/export/")
    assert response.status_code == 200
    body = response.json()
    assert body["schema_version"] == 1
    assert body["item_type"] == "Risk"
    assert [a["name"] for a in body["attributes"]] == ["title"]


@pytest.mark.django_db
def test_export_global_requires_admin(editor_client, seeded) -> None:
    response = editor_client.get("/api/v1/attribute-defaults/Risk/standard/export/")
    assert response.status_code == 403


@pytest.mark.django_db
def test_import_global_adds_a_new_attribute(admin_client, seeded) -> None:
    response = admin_client.post(
        "/api/v1/attribute-defaults/Risk/standard/import/",
        {
            "schema_version": 1,
            "attributes": [{"name": "note", "kind": "extended", "type": "text"}],
        },
        format="json",
    )
    assert response.status_code == 200
    assert "note" in [a["name"] for a in response.json()["attributes"]]


@pytest.mark.django_db
def test_import_global_rejects_an_unrecognized_schema_version_with_400(
    admin_client, seeded
) -> None:
    response = admin_client.post(
        "/api/v1/attribute-defaults/Risk/standard/import/",
        {"schema_version": 99, "attributes": []},
        format="json",
    )
    assert response.status_code == 400


@pytest.mark.django_db
def test_import_global_honors_the_on_collision_query_param(admin_client, seeded) -> None:
    response = admin_client.post(
        "/api/v1/attribute-defaults/Risk/standard/import/?on_collision=overwrite",
        {"schema_version": 1, "attributes": [dict(TITLE, section="header")]},
        format="json",
    )
    assert response.status_code == 200
    by_name = {a["name"]: a for a in response.json()["attributes"]}
    assert by_name["title"]["section"] == "header"


@pytest.mark.django_db
def test_export_workspace_returns_a_document(admin_client, workspace_fixture, seeded) -> None:
    response = admin_client.get(
        f"/api/v1/workspaces/{workspace_fixture.id}/attribute-definitions/Risk/export/"
    )
    assert response.status_code == 200
    assert response.json()["item_type"] == "Risk"


@pytest.mark.django_db
def test_export_conflicted_workspace_definition_returns_409(
    admin_client, tenant_fixture, workspace_fixture, seeded
) -> None:
    from attribute_definitions.workspace_definition_store import (
        WorkspaceAttributeDefinitionStore,
    )

    attributes = [TITLE, {"name": "legacy_note", "kind": "extended", "type": "text"}]
    seeded.update(tenant_fixture.id, "Risk", "extended", attributes)
    store = WorkspaceAttributeDefinitionStore()
    store.resolve(tenant_fixture.id, workspace_fixture.id, "Risk", "extended")
    store.update(tenant_fixture.id, workspace_fixture.id, "Risk", attributes)

    response = admin_client.get(
        f"/api/v1/workspaces/{workspace_fixture.id}/attribute-definitions/Risk/export/"
    )

    assert response.status_code == 409
    assert response.json() == {
        "error": {
            "code": "CONFLICT",
            "message": (
                "Customized definition 'Risk' uses preset 'extended', but workspace "
                "requests 'standard'; target preset lacks: legacy_note. "
                "Reconcile the customization or explicitly reset it."
            ),
            "details": [],
            # R2A-001: the error envelope mirrors the X-Request-ID header.
            "request_id": response.headers["X-Request-ID"],
        }
    }
    row = store.get(tenant_fixture.id, workspace_fixture.id, "Risk")
    assert row.preset == "extended"
    assert row.is_customized is True


@pytest.mark.django_db
def test_import_workspace_adds_a_new_attribute(admin_client, workspace_fixture, seeded) -> None:
    response = admin_client.post(
        f"/api/v1/workspaces/{workspace_fixture.id}/attribute-definitions/Risk/import/",
        {
            "schema_version": 1,
            "attributes": [{"name": "note", "kind": "extended", "type": "text"}],
        },
        format="json",
    )
    assert response.status_code == 200
    assert "note" in [a["name"] for a in response.json()["attributes"]]


@pytest.mark.django_db
def test_workspace_definition_without_a_global_is_404(
    admin_client, workspace_fixture
) -> None:
    response = admin_client.get(
        f"/api/v1/workspaces/{workspace_fixture.id}/attribute-definitions/Goal/"
    )
    assert response.status_code == 404


@pytest.mark.django_db
def test_unknown_workspace_uuid_is_404(admin_client, seeded) -> None:
    response = admin_client.get(
        f"/api/v1/workspaces/{uuid.uuid4()}/attribute-definitions/Risk/"
    )
    assert response.status_code == 404


# ---------------------------------------------------------------------------
# Cross-tenant isolation (code review, Task 10). ``authed_client`` is an admin
# of the *Bundle* tenant while ``workspace_fixture`` belongs to
# ``tenant_fixture`` — i.e. two genuinely different tenants, no extra fixture
# needed. A workspace that exists but is owned by someone else is 403, never a
# 500 and never a 200.
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_foreign_tenant_workspace_is_403_not_500(
    authed_client, workspace_fixture, seeded
) -> None:
    response = authed_client.get(
        f"/api/v1/workspaces/{workspace_fixture.id}/attribute-definitions/Risk/"
    )
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "PERMISSION_DENIED"


@pytest.mark.django_db
def test_a_warm_cache_entry_is_not_served_across_tenants(
    admin_client, authed_client, workspace_fixture, seeded
) -> None:
    """The owner's read warms ``attribute_def_cache_key`` (keyed by workspace
    alone); a foreign tenant must still be rejected instead of getting a 200
    off that entry. Same trap ``presets.gate.get_preset`` guards for its own
    ``_tier_cache`` (SA-15)."""
    warm = admin_client.get(
        f"/api/v1/workspaces/{workspace_fixture.id}/attribute-definitions/Risk/"
    )
    assert warm.status_code == 200

    response = authed_client.get(
        f"/api/v1/workspaces/{workspace_fixture.id}/attribute-definitions/Risk/"
    )
    assert response.status_code == 403, (
        "cross-tenant read served from the shared cache: "
        f"{response.content[:200]!r}"
    )


@pytest.mark.django_db
def test_foreign_tenant_workspace_create_is_403_not_500(
    authed_client, workspace_fixture, seeded
) -> None:
    """Post-review M3: ``create_workspace`` resolves the workspace preset
    through the gate, which raises ``CrossTenantWorkspaceError`` — a
    ``PresetError``, NOT a ``ValueError``, so the view's existing
    ``AttributeSchemaError`` clause never caught it and it 500'd."""
    response = authed_client.post(
        f"/api/v1/workspaces/{workspace_fixture.id}/attribute-definitions/Risk/",
        {"name": "risk_comment", "kind": "extended", "type": "text"},
        format="json",
    )
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "PERMISSION_DENIED"


@pytest.mark.django_db
def test_foreign_tenant_workspace_delete_is_403_not_500(
    authed_client, workspace_fixture, seeded
) -> None:
    response = authed_client.delete(
        f"/api/v1/workspaces/{workspace_fixture.id}"
        f"/attribute-definitions/Risk/?name=note"
    )
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "PERMISSION_DENIED"


def test_put_maps_cross_tenant_workspace_error_to_403(monkeypatch) -> None:
    """H-167: a ``CrossTenantWorkspaceError`` raised by ``update_workspace``
    must map to 403 PERMISSION_DENIED, never escape as an uncaught 500."""
    from unittest.mock import MagicMock

    from presets.exceptions import CrossTenantWorkspaceError
    from rest_api import attribute_definition_views as views

    class _Ctx:
        tenant_id = uuid.uuid4()

        def has_role(self, role: str) -> bool:
            return True

    class _Service:
        def update_workspace(self, *args, **kwargs):
            raise CrossTenantWorkspaceError("workspace belongs to another tenant")

    request = MagicMock()
    request.data = {"attributes": []}
    monkeypatch.setattr(views, "get_auth_context", lambda _request: _Ctx())
    monkeypatch.setattr(views, "AttributeDefinitionService", lambda: _Service())

    response = views.WorkspaceAttributeDefinitionView().put(
        request, workspace_id=uuid.uuid4(), item_type="Risk"
    )

    assert response.status_code == 403
    assert response.data["error"]["code"] == "PERMISSION_DENIED"
