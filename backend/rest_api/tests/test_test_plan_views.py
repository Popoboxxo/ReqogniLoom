"""Issue #2329 — the TestPlan REST surface.

Covers the contract the issue asks for:

* CRUD: create allocates ``TP-NNN`` and reports ``Entwurf``; retrieve/list/
  update/delete/reactivate round-trip through ``TestPlanService`` (ADR-01);
* the strategy payload (test levels, entry/exit criteria, risk class,
  environments) survives a write/read cycle;
* workflow transitions: Entwurf -> In Prüfung -> Freigegeben, and an illegal
  jump is refused by the workspace's own graph;
* soft delete: DELETE 204, GET 200 with ``status="outdated"``, lists hide the
  row unless ``?include_outdated=true``, reactivate restores it;
* traceability: a TestPlan links to a TestCase and to a Requirement through
  the generic ``references`` link type;
* tenant fence: another tenant cannot read the plan.

The workspace fixture runs the Extended preset, so transitions carry a
``change_reason`` -- the stricter preset, which proves the gate wiring.
"""
from __future__ import annotations

import uuid

import pytest
from rest_framework.test import APIClient

from auth_tenancy.models import ROLE_ADMIN, UserRole
from persistence.middleware import clear_request_tenant, set_request_tenant
from persistence.models import Tenant, User, Workspace
from workflow.services import create_default_workflow

pytestmark = pytest.mark.django_db

COLLECTION = "/api/v1/test-plans/"


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _test_plan_workflow(tenant, workspace):
    """Provision the ``test_plan_default`` workflow the transitions need."""
    set_request_tenant(tenant.id)
    try:
        create_default_workflow(
            workspace_id=workspace.id,
            preset="test_plan_default",
            item_type="TestPlan",
            tenant_id=tenant.id,
        )
    finally:
        clear_request_tenant()


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _payload(workspace, **overrides) -> dict:
    payload = {
        "workspace_id": str(workspace.id),
        "title": "System test strategy",
        "description": "Strategy for the system test level",
        "test_levels": ["system", "acceptance"],
        "entry_criteria": "Build is green",
        "exit_criteria": "No open blocker",
        "risk_class": "high",
        "environments": ["staging", "prod-mirror"],
    }
    payload.update(overrides)
    return payload


def _create(client, workspace, **overrides) -> dict:
    response = client.post(COLLECTION, _payload(workspace, **overrides), format="json")
    assert response.status_code == 201, response.content
    return response.json()


def _transition(client, plan_id: str, target: str, **extra):
    body = {"target_state": target, "change_reason": "test transition", **extra}
    return client.post(f"{COLLECTION}{plan_id}/transitions/", body, format="json")


def _other_tenant_client() -> APIClient:
    """An admin client of a second tenant (for the tenant fence)."""
    suffix = uuid.uuid4().hex[:8]
    tenant = Tenant.objects.create(
        name=f"Other-{suffix}", slug=f"other-{suffix}", is_active=True
    )
    user = User.objects.create(
        username=f"other-{suffix}", email=f"other-{suffix}@t.test", tenant=tenant
    )
    user.set_password("hunter2pass")
    user.save(update_fields=["password"])
    set_request_tenant(tenant.id)
    try:
        workspace = Workspace.objects.create(
            tenant=tenant, name=f"Other WS {suffix}", preset={"name": "standard"}
        )
        UserRole.objects.create(
            tenant=tenant, user=user, workspace=workspace, role=ROLE_ADMIN
        )
    finally:
        clear_request_tenant()
    client = APIClient()
    login = client.post(
        "/api/v1/auth/login/",
        {"username": user.username, "password": "hunter2pass"},
        format="json",
    )
    assert login.status_code == 200, login.content
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {login.json()['token']}")
    return client


# ---------------------------------------------------------------------------
# CRUD
# ---------------------------------------------------------------------------


def test_create_allocates_uid_reports_initial_state_and_strategy_fields(
    authed_client, workspace
) -> None:
    body = _create(authed_client, workspace)

    assert body["uid"].startswith("TP-")
    assert body["workspace_id"] == str(workspace.id)
    assert body["status"] == "Entwurf"
    assert body["version"] == 1
    assert body["test_levels"] == ["system", "acceptance"]
    assert body["risk_class"] == "high"
    assert body["environments"] == ["staging", "prod-mirror"]
    assert body["entry_criteria"] == "Build is green"
    assert body["exit_criteria"] == "No open blocker"
    # The backing Artifact makes the plan a trace-link endpoint.
    assert body["artifact_id"]


def test_create_rejects_an_unknown_test_level(authed_client, workspace) -> None:
    response = authed_client.post(
        COLLECTION, _payload(workspace, test_levels=["smoke"]), format="json"
    )
    assert response.status_code == 400, response.content


def test_list_returns_only_the_workspace_plans(authed_client, workspace) -> None:
    created = _create(authed_client, workspace)
    response = authed_client.get(f"{COLLECTION}?workspace_id={workspace.id}")
    assert response.status_code == 200, response.content
    ids = [row["id"] for row in response.json()["results"]]
    assert created["id"] in ids


def test_retrieve_round_trips(authed_client, workspace) -> None:
    created = _create(authed_client, workspace)
    response = authed_client.get(f"{COLLECTION}{created['id']}/")
    assert response.status_code == 200, response.content
    assert response.json()["title"] == "System test strategy"


def test_patch_updates_fields_and_bumps_version(authed_client, workspace) -> None:
    created = _create(authed_client, workspace)
    response = authed_client.patch(
        f"{COLLECTION}{created['id']}/",
        {"title": "Revised strategy", "test_levels": ["unit"]},
        format="json",
    )
    assert response.status_code == 200, response.content
    body = response.json()
    assert body["title"] == "Revised strategy"
    assert body["test_levels"] == ["unit"]
    assert body["version"] == created["version"] + 1


def test_delete_is_a_soft_delete_and_reactivate_restores(
    authed_client, workspace
) -> None:
    created = _create(authed_client, workspace)

    deleted = authed_client.delete(f"{COLLECTION}{created['id']}/")
    assert deleted.status_code == 204, deleted.content

    # The row is retained and the GET still answers 200 with the flag.
    fetched = authed_client.get(f"{COLLECTION}{created['id']}/")
    assert fetched.status_code == 200
    assert fetched.json()["status"] == "outdated"

    hidden = authed_client.get(f"{COLLECTION}?workspace_id={workspace.id}")
    assert created["id"] not in [row["id"] for row in hidden.json()["results"]]

    shown = authed_client.get(
        f"{COLLECTION}?workspace_id={workspace.id}&include_outdated=true"
    )
    assert created["id"] in [row["id"] for row in shown.json()["results"]]

    restored = authed_client.post(f"{COLLECTION}{created['id']}/reactivate/")
    assert restored.status_code == 200, restored.content
    payload = restored.json()
    assert payload["test_plan"].get("status") == "Entwurf", payload


# ---------------------------------------------------------------------------
# Workflow
# ---------------------------------------------------------------------------


def test_transition_entwurf_to_freigegeben(authed_client, workspace) -> None:
    created = _create(authed_client, workspace)

    review = _transition(authed_client, created["id"], "In Prüfung")
    assert review.status_code == 200, review.content

    approved = _transition(authed_client, created["id"], "Freigegeben")
    assert approved.status_code == 200, approved.content
    # The transitions action answers the transition result plus the refreshed
    # entity embedded under the entity key.
    payload = approved.json()
    assert payload["new_state"] == "Freigegeben"
    assert payload["test_plan"].get("status") == "Freigegeben", payload


def test_illegal_transition_is_refused(authed_client, workspace) -> None:
    created = _create(authed_client, workspace)
    response = _transition(authed_client, created["id"], "Freigegeben")
    assert response.status_code >= 400, response.content


# ---------------------------------------------------------------------------
# Traceability
# ---------------------------------------------------------------------------


def _create_traceable(client, workspace) -> tuple[dict, dict]:
    """Create a TestCase and a Requirement through their REST surfaces."""
    test_case = client.post(
        "/api/v1/testcases/",
        {"workspace_id": str(workspace.id), "title": "Login rejects empty password"},
        format="json",
    )
    assert test_case.status_code == 201, test_case.content
    requirement = client.post(
        "/api/v1/requirements/",
        {
            "workspace_id": str(workspace.id),
            "title": "Login validates both fields",
            "description": "Both fields are checked before submit.",
        },
        format="json",
    )
    assert requirement.status_code == 201, requirement.content
    return test_case.json(), requirement.json()


@pytest.mark.parametrize("target", ["test_case", "requirement"])
def test_plan_links_to_test_case_and_requirement(
    authed_client, workspace, target
) -> None:
    plan = _create(authed_client, workspace)
    test_case, requirement = _create_traceable(authed_client, workspace)
    target_row = test_case if target == "test_case" else requirement

    response = authed_client.post(
        "/api/v1/trace-links/",
        {
            "source_id": plan["id"],
            "target_id": target_row["id"],
            "link_type": "references",
        },
        format="json",
    )
    assert response.status_code == 201, response.content
    body = response.json()
    assert body["link_type"] == "references"
    # The stored source is the TestPlan's backing Artifact, not the entity id.
    assert body["source_id"] == plan["artifact_id"]


# ---------------------------------------------------------------------------
# Tenant fence
# ---------------------------------------------------------------------------


def test_another_tenant_cannot_read_the_plan(authed_client, workspace) -> None:
    created = _create(authed_client, workspace)
    foreign = _other_tenant_client()
    response = foreign.get(f"{COLLECTION}{created['id']}/")
    assert response.status_code in (403, 404), response.content
