"""#2332 - the advertised attribute contract and the write path must agree.

Two defects, one contract:

* the resolved attribute definition advertises ``kind="extended"`` attributes
  (``difficulty``, ``criticality``, ...) as editable form fields, but the write
  contract only carried them nested in ``custom_fields`` - a generic renderer
  built from the definition sent them flat and collected ``400 Unknown field``;
* ``actor`` system fields (``owner``/``reporter``) were plain JSON fields, so
  ``{"owner": "qa.admin"}`` or a bare UUID passed the serializer and the
  request answered 200 without persisting anything.

The fix folds a flat extended value into ``custom_fields`` before any
serializer runs (one shared seam for create and update), validates the actor
wire shape at the field boundary, and turns an actor value that cannot be
stored into a field-level 400.

Real DB + JWT throughout: the interaction between the view, the definition,
the serializer and the service is exactly what a mock would hide.
"""
from __future__ import annotations

import uuid

import pytest

from attribute_definitions.global_definition_store import (
    GlobalAttributeDefinitionStore,
)

TITLE = {"name": "title", "kind": "core", "type": "text", "required": True}
OWNER = {
    "name": "owner",
    "kind": "core",
    "type": "actor",
    "visible": True,
    "editable": True,
    "multiple": False,
    "allow_external": False,
}
DIFFICULTY = {
    "name": "difficulty",
    "kind": "extended",
    "type": "enum",
    "visible": True,
    "editable": True,
    "options": [
        {"value": "low", "label_de": "Niedrig", "label_en": "Low"},
        {"value": "high", "label_de": "Hoch", "label_en": "High"},
    ],
}


@pytest.fixture
def requirement_definition(tenant):
    """Bootstrapped Requirement definition for the ``extended`` workspace."""
    GlobalAttributeDefinitionStore().initialize(
        tenant.id, "Requirement", "extended", [TITLE, OWNER, DIFFICULTY]
    )


def _create(client, workspace_id) -> dict:
    response = client.post(
        "/api/v1/requirements/",
        {"workspace_id": str(workspace_id), "title": "Contract"},
        format="json",
    )
    assert response.status_code == 201, response.content
    return response.json()


def _field_errors(response) -> set[str]:
    details = response.json().get("error", {}).get("details") or []
    return {entry.get("field") for entry in details if isinstance(entry, dict)}


# ---------------------------------------------------------------------------
# Extended attributes advertised by the definition are writable flat
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_create_accepts_an_extended_attribute_sent_flat(
    authed_client, workspace, requirement_definition
):
    response = authed_client.post(
        "/api/v1/requirements/",
        {
            "workspace_id": str(workspace.id),
            "title": "Flat extended",
            "difficulty": "low",
        },
        format="json",
    )

    assert response.status_code == 201, response.content
    body = response.json()
    assert body["custom_fields"]["difficulty"] == "low"

    detail = authed_client.get(f"/api/v1/requirements/{body['id']}/")
    assert detail.json()["custom_fields"]["difficulty"] == "low"


@pytest.mark.django_db
def test_patch_accepts_an_extended_attribute_sent_flat(
    authed_client, workspace, requirement_definition
):
    requirement = _create(authed_client, workspace.id)

    response = authed_client.patch(
        f"/api/v1/requirements/{requirement['id']}/",
        {"difficulty": "high", "change_reason": "#2332 flat extended"},
        format="json",
    )

    assert response.status_code == 200, response.content
    assert response.json()["custom_fields"]["difficulty"] == "high"


@pytest.mark.django_db
def test_flat_extended_value_is_still_type_checked(
    authed_client, workspace, requirement_definition
):
    """Folding is not a bypass: the definition's enum rule still applies."""
    requirement = _create(authed_client, workspace.id)

    response = authed_client.patch(
        f"/api/v1/requirements/{requirement['id']}/",
        {"difficulty": "medium", "change_reason": "#2332 invalid enum"},
        format="json",
    )

    assert response.status_code == 400, response.content
    assert "difficulty" in _field_errors(response)


@pytest.mark.django_db
def test_explicit_custom_fields_payload_still_works(
    authed_client, workspace, requirement_definition
):
    """The documented nested form keeps working unchanged."""
    requirement = _create(authed_client, workspace.id)

    response = authed_client.patch(
        f"/api/v1/requirements/{requirement['id']}/",
        {"custom_fields": {"difficulty": "high"}, "change_reason": "#2332 nested"},
        format="json",
    )

    assert response.status_code == 200, response.content
    assert response.json()["custom_fields"]["difficulty"] == "high"


# ---------------------------------------------------------------------------
# Actor values: wrong shape is a 400 naming the field, never a silent 200
# ---------------------------------------------------------------------------


@pytest.mark.django_db
@pytest.mark.parametrize(
    "bad_value",
    [
        "qa.admin",
        # Fixed literals, never uuid4(): a random value in a test id makes every
        # xdist worker collect a different node id ("Different tests were
        # collected between gw0 and gw1", #2332).
        "a23ab052-89a1-462f-bad3-2961a2ab3cb6",
        ["not-an-actor"],
        {"kind": "robot", "id": "2c0b01b6-6a1f-4b2e-b162-c8439776a814"},
        {"kind": "user"},
    ],
)
def test_malformed_owner_is_rejected_field_level(
    authed_client, workspace, requirement_definition, bad_value
):
    requirement = _create(authed_client, workspace.id)

    response = authed_client.patch(
        f"/api/v1/requirements/{requirement['id']}/",
        {"owner": bad_value, "change_reason": "#2332 bad owner"},
        format="json",
    )

    assert response.status_code == 400, response.content
    assert "owner" in _field_errors(response)

    detail = authed_client.get(f"/api/v1/requirements/{requirement['id']}/")
    assert detail.json()["owner"] is None, "a rejected value must not be stored"


@pytest.mark.django_db
def test_well_formed_but_unknown_actor_is_rejected_before_it_is_dropped(
    authed_client, workspace, requirement_definition
):
    requirement = _create(authed_client, workspace.id)

    response = authed_client.patch(
        f"/api/v1/requirements/{requirement['id']}/",
        {
            "owner": {"kind": "user", "id": str(uuid.uuid4())},
            "change_reason": "#2332 unknown actor",
        },
        format="json",
    )

    assert response.status_code == 400, response.content
    assert "owner" in _field_errors(response)


@pytest.mark.django_db
def test_malformed_owner_is_rejected_on_create_too(
    authed_client, workspace, requirement_definition
):
    response = authed_client.post(
        "/api/v1/requirements/",
        {
            "workspace_id": str(workspace.id),
            "title": "Bad owner",
            "owner": "qa.admin",
        },
        format="json",
    )

    assert response.status_code == 400, response.content
    assert "owner" in _field_errors(response)


@pytest.mark.django_db
def test_malformed_owner_is_rejected_without_any_attribute_definition(
    authed_client, workspace
):
    """The field-level shape check does not depend on a bootstrapped definition.

    This is the "no definition in this workspace" case: the definition gate
    degrades to a no-op, which used to leave the plain JSON field as the only
    guard - and it accepted ``"qa.admin"``.
    """
    response = authed_client.post(
        "/api/v1/requirements/",
        {
            "workspace_id": str(workspace.id),
            "title": "No definition",
            "owner": "qa.admin",
        },
        format="json",
    )

    assert response.status_code == 400, response.content
    assert "owner" in _field_errors(response)


# ---------------------------------------------------------------------------
# acceptance_criteria: the text field names the field that takes the list
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_acceptance_criteria_list_points_at_the_structured_field(authed_client, workspace):
    requirement = _create(authed_client, workspace.id)

    response = authed_client.patch(
        f"/api/v1/requirements/{requirement['id']}/",
        {"acceptance_criteria": ["A", "B"], "change_reason": "#2332 list form"},
        format="json",
    )

    assert response.status_code == 400, response.content
    assert "acceptance_criteria" in _field_errors(response)
    rendered = str(response.json()["error"])
    assert "acceptance_criteria_items" in rendered, rendered
