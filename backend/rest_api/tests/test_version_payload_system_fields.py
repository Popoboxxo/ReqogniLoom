"""A-01 — owner written after the typed service must reach the newest revision.

REST persists owner/reporter/priority through ``ArtifactAttributeGateway`` after
the type's service has already recorded, so the gateway appends the revision.
"""
from __future__ import annotations

import pytest

from attribute_definitions.global_definition_store import (
    GlobalAttributeDefinitionStore,
)
from persistence.models import Artifact, ArtifactVersion, Requirement

TITLE = {"name": "title", "kind": "core", "type": "text", "required": True}
OWNER = {
    "name": "owner",
    "kind": "core",
    "type": "actor",
    "visible": True,
    "editable": True,
    "multiple": False,
    "allow_external": True,
}


@pytest.fixture
def requirement_definition(tenant):
    GlobalAttributeDefinitionStore().initialize(
        tenant.id, "Requirement", "extended", [TITLE, OWNER]
    )


def _owner(name: str) -> dict:
    return {"kind": "external", "name": name}


def _newest(requirement_id: str) -> tuple[dict, Artifact]:
    artifact = Requirement.unscoped.get(id=requirement_id).artifact
    head = (
        ArtifactVersion.unscoped.filter(artifact_id=artifact.id)
        .order_by("-revision")
        .first()
    )
    return head.payload, Artifact.unscoped.get(id=artifact.id)


@pytest.mark.django_db
def test_create_with_owner_is_in_the_newest_revision(
    authed_client, workspace, requirement_definition
):
    response = authed_client.post(
        "/api/v1/requirements/",
        {"workspace_id": str(workspace.id), "title": "Owned", "owner": _owner("Ann")},
        format="json",
    )
    assert response.status_code == 201, response.content

    payload, artifact = _newest(response.json()["id"])

    assert artifact.owner_id is not None
    assert payload["owner"] == str(artifact.owner_id)
    assert payload["title"] == "Owned"


@pytest.mark.django_db
def test_patch_owner_only_records_the_new_owner(
    authed_client, workspace, requirement_definition
):
    created = authed_client.post(
        "/api/v1/requirements/",
        {"workspace_id": str(workspace.id), "title": "Owned", "owner": _owner("Ann")},
        format="json",
    ).json()
    before, _ = _newest(created["id"])

    response = authed_client.patch(
        f"/api/v1/requirements/{created['id']}/",
        {"owner": _owner("Bob"), "change_reason": "handover"},
        format="json",
    )
    assert response.status_code == 200, response.content

    payload, artifact = _newest(created["id"])
    assert payload["owner"] == str(artifact.owner_id)
    assert payload["owner"] != before["owner"]
