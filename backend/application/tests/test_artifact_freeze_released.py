"""``is_released``: the freeze check for every artifact type (spec 4.3)."""
from __future__ import annotations

from unittest.mock import patch

import pytest

from application.artifact_freeze import (
    ArtifactFreezeLookupError,
    is_frozen,
    is_released,
)
from persistence.artifact_backing import model_for
from persistence.models import Artifact, Tenant, Workspace
from persistence.tenancy import TenantContext
from workflow.models import WorkflowEngineDefinition, WorkflowItemState

TITLED = ["Requirement", "Document", "TestPlan", "Risk", "Issue", "TestCase", "Adr"]


@pytest.fixture
def workspace(db):
    tenant = Tenant.objects.create(name="Rel", slug="released", is_active=True)
    TenantContext.set_tenant(tenant.id)
    yield Workspace.objects.create(tenant=tenant, name="ws")
    TenantContext.clear_tenant()


def _item(workspace, item_type, state):
    artifact = Artifact.objects.create(
        tenant=workspace.tenant, workspace=workspace, artifact_type=item_type
    )
    entity = model_for(item_type).objects.create(
        tenant=workspace.tenant,
        artifact=artifact,
        workspace_id=workspace.id,
        title="Item",
        **({"kind": "Spec"} if item_type == "Document" else {}),
    )
    definition = WorkflowEngineDefinition.objects.create(
        tenant=workspace.tenant,
        workspace_id=workspace.id,
        item_type=item_type,
        preset="standard",
        workflow_json={
            "states": ["draft", "done"],
            "transitions": [],
            "state_meta": {"done": {"freeze_on_enter": True}},
        },
    )
    WorkflowItemState.objects.create(
        tenant=workspace.tenant,
        item_id=entity.id,
        item_type=item_type,
        workspace_id=workspace.id,
        definition=definition,
        current_state=state,
    )
    return artifact


@pytest.mark.parametrize("item_type", TITLED)
def test_released_in_a_freezing_state(workspace, item_type) -> None:
    info = is_released(_item(workspace, item_type, "done"))
    assert info is not None and info.state_name == "done"


def test_not_released_in_an_open_state(workspace) -> None:
    assert is_released(_item(workspace, "Risk", "draft")) is None


def test_is_frozen_does_not_widen(workspace) -> None:
    """The write gates of the other types must not get stricter."""
    assert is_frozen(_item(workspace, "Risk", "done")) is None


def test_lookup_error_is_raised_for_every_type(workspace) -> None:
    artifact = _item(workspace, "Risk", "done")
    with (
        patch("workflow.state_reader.current_states", side_effect=RuntimeError("down")),
        pytest.raises(ArtifactFreezeLookupError),
    ):
        is_released(artifact)
