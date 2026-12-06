"""Filter language + separated axes on the Requirements list (issues #2224/#2223).

Pins the transport contract:

* ``GET /filters/dialects/`` and ``GET /filters/capabilities/`` answer the
  registry and the allow-list from the attribute definition,
* ``POST /filters/validate/`` returns ``{valid, issues}`` with positions,
* ``GET /requirements/?filter=`` applies the expression server-side and rejects
  injection/unknown fields with a structured 400 (never a 500),
* ``workflow_state`` and ``lifecycle_status`` are independent axes and
  ``status=outdated`` is refused with ``FILTER_UNKNOWN_VALUE``.
"""
from __future__ import annotations

import uuid

import pytest
from rest_framework.test import APIClient

from auth_tenancy.models import ROLE_EDITOR, UserRole
from persistence.middleware import clear_request_tenant, set_request_tenant
from persistence.models import Artifact, Requirement, Tenant, User, Workspace

pytestmark = pytest.mark.django_db

REQUIREMENTS = "/api/v1/requirements/"
DIALECTS = "/api/v1/filters/dialects/"
CAPABILITIES = "/api/v1/filters/capabilities/"
VALIDATE = "/api/v1/filters/validate/"
_PASSWORD = "hunter2pass"


def _requirement(
    tenant: Tenant,
    workspace: Workspace,
    title: str,
    *,
    uid: str,
    level: int = 1,
    category: str = "Functional",
) -> Requirement:
    set_request_tenant(tenant.id)
    try:
        artifact = Artifact.objects.create(
            tenant=tenant, workspace=workspace, artifact_type="Requirement"
        )
        return Requirement.objects.create(
            tenant=tenant,
            artifact=artifact,
            title=title,
            uid=uid,
            description=f"d {title}",
            level=level,
            category=category,
        )
    finally:
        clear_request_tenant()


def _client_for(tenant: Tenant, workspace: Workspace) -> APIClient:
    suffix = uuid.uuid4().hex[:8]
    user = User.objects.create(
        username=f"flt-{suffix}", email=f"flt-{suffix}@t.test", tenant=tenant
    )
    user.set_password(_PASSWORD)
    user.save(update_fields=["password"])
    set_request_tenant(tenant.id)
    try:
        UserRole.objects.create(
            tenant=tenant, user=user, workspace=workspace, role=ROLE_EDITOR
        )
    finally:
        clear_request_tenant()
    client = APIClient()
    login = client.post(
        "/api/v1/auth/login/",
        {"username": user.username, "password": _PASSWORD},
        format="json",
    )
    assert login.status_code == 200, login.content
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {login.json()['token']}")
    return client


def _ids(client: APIClient, workspace: Workspace, **params) -> set[str]:
    query = {"workspace_id": str(workspace.id), "page_size": "100", **params}
    response = client.get(REQUIREMENTS, query)
    assert response.status_code == 200, response.content
    return {row["id"] for row in response.json()["results"]}


@pytest.fixture
def data(tenant: Tenant, workspace: Workspace):
    alpha = _requirement(tenant, workspace, "Alpha login", uid="R-1")
    beta = _requirement(
        tenant, workspace, "Beta export", uid="R-2", level=2, category="Non-Functional"
    )
    gamma = _requirement(tenant, workspace, "Gamma docs", uid="R-3")
    return {
        "tenant": tenant,
        "workspace": workspace,
        "alpha": alpha,
        "beta": beta,
        "gamma": gamma,
    }


# ---------------------------------------------------------------------------
# Dialects / capabilities / validate
# ---------------------------------------------------------------------------


def test_dialects_endpoint_lists_cel_as_default(authed_client):
    response = authed_client.get(DIALECTS)
    assert response.status_code == 200, response.content
    body = response.json()
    assert body["default"] == "cel@1"
    assert {d["id"] for d in body["dialects"]} == {"cel@1"}
    assert body["dialects"][0]["status"] == "default"


def test_capabilities_come_from_the_definition_and_hide_structure(
    authed_client, workspace
):
    response = authed_client.get(
        CAPABILITIES,
        {"workspace_id": str(workspace.id), "item_type": "Requirement"},
    )
    assert response.status_code == 200, response.content
    body = response.json()
    names = {field["name"] for field in body["fields"]}
    assert {"title", "status", "level", "priority"} <= names
    assert not ({"id", "workspace", "artifact", "lifecycle_status"} & names)
    status_field = next(f for f in body["fields"] if f["name"] == "status")
    assert set(status_field["operators"]) == {"==", "!=", "in"}
    assert body["limits"]["max_expression_length"] == 512


def test_validate_reports_positions_and_never_raises(authed_client, workspace):
    ok = authed_client.post(
        VALIDATE,
        {
            "workspace_id": str(workspace.id),
            "item_type": "Requirement",
            "filter": 'title == "x"',
        },
        format="json",
    )
    assert ok.status_code == 200, ok.content
    assert ok.json() == {"valid": True, "issues": []}

    bad = authed_client.post(
        VALIDATE,
        {
            "workspace_id": str(workspace.id),
            "item_type": "Requirement",
            "filter": 'title == "x" && nope == 1',
        },
        format="json",
    )
    assert bad.status_code == 200, bad.content
    payload = bad.json()
    assert payload["valid"] is False
    issue = payload["issues"][0]
    assert issue["code"] == "FILTER_UNKNOWN_FIELD"
    assert issue["position"] == len('title == "x" && ')


def test_unknown_dialect_is_a_structured_400(authed_client, data):
    response = authed_client.get(
        REQUIREMENTS,
        {
            "workspace_id": str(data["workspace"].id),
            "filter": 'title == "x"',
            "dialect": "nope@9",
        },
    )
    assert response.status_code == 400, response.content
    assert response.json()["error"]["code"] == "FILTER_UNKNOWN_DIALECT"


# ---------------------------------------------------------------------------
# Filtering on the Requirements list
# ---------------------------------------------------------------------------


def test_filter_expression_narrows_the_list(authed_client, data):
    assert _ids(
        authed_client, data["workspace"], filter='title == "Alpha login"'
    ) == {str(data["alpha"].id)}
    assert _ids(
        authed_client,
        data["workspace"],
        filter='(category == "Functional" || level == 2) && title != "Gamma docs"',
    ) == {str(data["alpha"].id), str(data["beta"].id)}
    assert _ids(
        authed_client, data["workspace"], filter='contains(uid, "R-")'
    ) == {
        str(data["alpha"].id),
        str(data["beta"].id),
        str(data["gamma"].id),
    }


def test_unknown_field_answers_with_code_and_position(authed_client, data):
    response = authed_client.get(
        REQUIREMENTS,
        {"workspace_id": str(data["workspace"].id), "filter": 'nope == "x"'},
    )
    assert response.status_code == 400, response.content
    body = response.json()["error"]
    assert body["code"] == "FILTER_UNKNOWN_FIELD"
    assert body["details"][0]["position"] == 0


@pytest.mark.parametrize(
    "expression",
    [
        'title == "x" OR 1=1',
        'title == "x"; DROP TABLE requirements',
        'artifact__workspace == "x"',
        'title == "x" -- comment',
        'eval("x") == 1',
    ],
)
def test_injection_attempts_are_rejected_not_executed(authed_client, data, expression):
    response = authed_client.get(
        REQUIREMENTS,
        {"workspace_id": str(data["workspace"].id), "filter": expression},
    )
    assert response.status_code == 400, response.content
    code = response.json()["error"]["code"]
    assert code.startswith("FILTER_")


def test_filter_is_applied_after_workspace_scoping(authed_client, data, tenant):
    set_request_tenant(tenant.id)
    try:
        other = Workspace.objects.create(tenant=tenant, name="other ws")
    finally:
        clear_request_tenant()
    foreign = _requirement(tenant, other, "Alpha login", uid="R-9")
    ids = _ids(authed_client, data["workspace"], filter='title == "Alpha login"')
    assert str(foreign.id) not in ids
    assert ids == {str(data["alpha"].id)}


# ---------------------------------------------------------------------------
# Two axes: workflow_state vs lifecycle_status
# ---------------------------------------------------------------------------


def test_default_hides_outdated_and_lifecycle_status_selects_them(
    authed_client, data
):
    set_request_tenant(data["tenant"].id)
    try:
        Artifact.objects.filter(pk=data["gamma"].artifact_id).update(
            lifecycle_status="outdated"
        )
    finally:
        clear_request_tenant()
    assert str(data["gamma"].id) not in _ids(authed_client, data["workspace"])
    assert _ids(
        authed_client, data["workspace"], lifecycle_status="outdated"
    ) == {str(data["gamma"].id)}
    assert str(data["gamma"].id) in _ids(
        authed_client, data["workspace"], lifecycle_status="all"
    )


def test_status_outdated_spelling_is_refused_with_a_hint(authed_client, data):
    response = authed_client.get(
        REQUIREMENTS,
        {"workspace_id": str(data["workspace"].id), "status": "outdated"},
    )
    assert response.status_code == 400, response.content
    body = response.json()["error"]
    assert body["code"] == "FILTER_UNKNOWN_VALUE"
    assert "lifecycle" in body["message"].lower()


def test_invalid_lifecycle_status_is_a_structured_400(authed_client, data):
    response = authed_client.get(
        REQUIREMENTS,
        {"workspace_id": str(data["workspace"].id), "lifecycle_status": "deleted"},
    )
    assert response.status_code == 400, response.content
    assert response.json()["error"]["code"] == "FILTER_UNKNOWN_VALUE"


def test_workflow_state_axis_is_independent_and_accepted(authed_client, data):
    # Requirement's preset initial state is "draft"; rows without a
    # WorkflowItemState row project it, so the axis is exercisable without
    # provisioning a workflow definition.
    assert _ids(
        authed_client, data["workspace"], workflow_state="draft"
    ) == {str(row.id) for row in (data["alpha"], data["beta"], data["gamma"])}
    assert _ids(
        authed_client, data["workspace"], workflow_state="approved"
    ) == set()


def test_canonical_workflow_state_wins_over_the_legacy_status_alias(
    authed_client, data
):
    # Both sent: the canonical key decides, and the deprecated key's lifecycle
    # overload cannot veto it.
    response = authed_client.get(
        REQUIREMENTS,
        {
            "workspace_id": str(data["workspace"].id),
            "status": "outdated",
            "workflow_state": "draft",
        },
    )
    assert response.status_code == 200, response.content
    assert len(response.json()["results"]) == 3
