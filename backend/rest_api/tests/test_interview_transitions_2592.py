"""#2592 — interview sessions use the standard workflow system end to end.

The issue's finding: `Interview` has a workflow preset (`interview_default`),
a status resolved through the engine and two implicit transitions, but no
transition surface at all. An agent or user could not move a session through
its lifecycle except by triggering `formalize()`/`abandon()`, and the list
showed a status nobody could set.

These tests pin the four acceptance criteria of the REST/start half:

* a session has a `WorkflowItemState` from the moment it is created, so
  ``current_state("Interview", id)`` is never ``None``;
* ``GET /api/v1/interviews/{id}/transitions/`` answers the
  ``interview_default`` graph (state, version, states, allowed transitions);
* ``POST`` performs an allowed edge and refuses an illegal one with the same
  error shape every other entity type produces;
* the existing status guard still holds after a transition (no chat in
  ``completed``/``abandoned``), and role gates are unchanged (a viewer / a
  non-member is refused).

Uses the shared ``tenant``/``authed_client`` fixtures from
``rest_api/tests/conftest.py`` and the module-local ``workspace`` override used
by ``test_interview_views.py`` — the plain conftest workspace skips
``provision_workspace_defaults`` and therefore has no ``interview_default``
definition, which is a different (legacy) case.
"""
from __future__ import annotations

import uuid

import pytest

from application.workspace_provisioning import provision_workspace_defaults
from auth_tenancy.models import ROLE_EDITOR, ROLE_VIEWER, UserRole
from persistence.middleware import clear_request_tenant, set_request_tenant
from persistence.models import Tenant, User, Workspace
from persistence.tenancy import TenantContext
from rest_framework.test import APIClient
from workflow import state_reader

pytestmark = pytest.mark.django_db

_PASSWORD = "hunter2pass"


@pytest.fixture
def workspace(tenant: Tenant) -> Workspace:
    """The shared tenant plus a *provisioned* workspace.

    Overrides ``rest_api/tests/conftest.py``'s fixture (module-scoped shadowing,
    same precedent as ``test_interview_views.py``): the plain fixture skips
    ``provision_workspace_defaults``, so it has no ``interview_default``
    definition and no ``WorkflowItemState`` can exist there at all (FK
    PROTECT). This module is about the provisioned path.
    """
    TenantContext.set_tenant(tenant.id)
    try:
        ws = Workspace.objects.create(
            tenant=tenant, name="Interview WF WS", preset={"name": "extended"}
        )
        provision_workspace_defaults(
            workspace_id=ws.id, tenant_id=tenant.id, requirement_preset="extended"
        )
        return ws
    finally:
        TenantContext.clear_tenant()


def _client_for(tenant: Tenant, username: str, role: str | None, workspace: Workspace) -> APIClient:
    """Log in a fresh user holding *role* in *workspace* (``None`` = no role)."""
    suffix = uuid.uuid4().hex[:8]
    user = User.objects.create(
        username=f"{username}-{suffix}", email=f"{username}-{suffix}@t.test", tenant=tenant
    )
    user.set_password(_PASSWORD)
    user.save(update_fields=["password"])
    if role is not None:
        set_request_tenant(tenant.id)
        try:
            UserRole.objects.create(
                tenant=tenant, user=user, workspace=workspace, role=role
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


@pytest.fixture
def standard_workspace(tenant: Tenant) -> Workspace:
    """Same tenant, standard rigor preset — a transition without a reason.

    The extended preset mandates a ``change_reason`` on *every* transition, so
    it cannot show whether ``interview_default`` itself is self-service.
    """
    TenantContext.set_tenant(tenant.id)
    try:
        ws = Workspace.objects.create(
            tenant=tenant, name="Interview WF Std WS", preset={"name": "standard"}
        )
        provision_workspace_defaults(
            workspace_id=ws.id, tenant_id=tenant.id, requirement_preset="standard"
        )
        return ws
    finally:
        TenantContext.clear_tenant()


@pytest.fixture
def state_registry(tenant: Tenant):
    """Arm the tenant context for direct ORM/engine assertions."""
    TenantContext.set_tenant(tenant.id)
    try:
        yield
    finally:
        TenantContext.clear_tenant()


def _start_session(client: APIClient, workspace: Workspace) -> str:
    response = client.post(
        "/api/v1/interviews/",
        {"artifact_type": "Requirement", "workspace_id": str(workspace.id)},
        format="json",
    )
    assert response.status_code == 201, response.content
    return response.json()["id"]


def _get_transitions(client: APIClient, session_id: str):
    return client.get(f"/api/v1/interviews/{session_id}/transitions/")


def _post_transition(client: APIClient, session_id: str, target_state: str, **extra):
    # The `workspace` fixture below is provisioned with the EXTENDED rigor
    # preset (like `test_interview_views.py`), and Extended mandates a
    # change_reason on every transition (REQ-169: the effective gate is the OR
    # of the per-transition flag and the workspace policy). The pure
    # per-transition gate — both interview edges are editor self-service and
    # need no reason — is asserted separately against a standard-tier
    # workspace.
    body = {"target_state": target_state, "change_reason": "issue-2592 test", **extra}
    return client.post(
        f"/api/v1/interviews/{session_id}/transitions/", body, format="json"
    )


class TestSessionStartsWithWorkflowState:
    def test_start_creates_a_workflow_item_state(
        self, authed_client, workspace, state_registry
    ):
        """Acceptance criterion 1: current_state is never ``None``."""
        from workflow.models import WorkflowItemState

        session_id = _start_session(authed_client, workspace)

        item_state = WorkflowItemState.objects.get(
            item_id=session_id, item_type="Interview"
        )
        assert item_state.current_state == "in_progress"
        assert state_reader.current_state("Interview", session_id) == "in_progress"

    def test_multi_mode_session_is_tracked_too(
        self, authed_client, workspace, state_registry
    ):
        """The type-less discovery session uses the same item type/graph."""
        from workflow.models import WorkflowItemState

        response = authed_client.post(
            "/api/v1/interviews/",
            {"session_kind": "multi", "workspace_id": str(workspace.id)},
            format="json",
        )
        assert response.status_code == 201, response.content

        assert WorkflowItemState.objects.filter(
            item_id=response.json()["id"], item_type="Interview"
        ).exists()


class TestRestTransitions:
    def test_get_lists_the_interview_default_graph(self, authed_client, workspace):
        session_id = _start_session(authed_client, workspace)

        response = _get_transitions(authed_client, session_id)

        assert response.status_code == 200, response.content
        body = response.json()
        assert body["current_state"] == "in_progress"
        # CR-08: the workflow revision a client echoes back as expected_version.
        assert body["version"] is not None
        assert set(body["states"]) == {"in_progress", "completed", "abandoned"}
        assert {
            transition["target_state"] for transition in body["allowed_transitions"]
        } == {"completed", "abandoned"}
        # REQ-169: this workspace runs the EXTENDED preset, so every transition
        # reports the effective gate (preset policy OR per-transition flag) and
        # the UI would collect a reason. The per-transition truth ("neither
        # interview edge needs one") is asserted in
        # `test_standard_preset_reports_a_self_service_gate`.
        assert all(
            transition["requires_change_reason"] is True
            for transition in body["allowed_transitions"]
        )

    def test_standard_preset_reports_a_self_service_gate(
        self, tenant, standard_workspace
    ):
        """`interview_default`'s own edges need no change reason (REQ-169).

        The extended-tier fixture above cannot show this: there the workspace
        policy alone makes every transition reason-bearing.
        """
        client = _client_for(tenant, "std-editor", ROLE_EDITOR, standard_workspace)
        session_id = _start_session(client, standard_workspace)

        body = _get_transitions(client, session_id).json()

        assert all(
            transition["requires_change_reason"] is False
            for transition in body["allowed_transitions"]
        ), body["allowed_transitions"]

    def test_post_performs_an_allowed_transition(
        self, authed_client, workspace, state_registry
    ):
        session_id = _start_session(authed_client, workspace)

        response = _post_transition(authed_client, session_id, "completed")

        assert response.status_code == 200, response.content
        body = response.json()
        assert body["previous_state"] == "in_progress"
        assert body["new_state"] == "completed"
        assert state_reader.current_state("Interview", session_id) == "completed"

    def test_post_refuses_an_illegal_target_state(self, authed_client, workspace):
        """Same error picture as every other type: 400 VALIDATION_ERROR."""
        session_id = _start_session(authed_client, workspace)

        response = _post_transition(authed_client, session_id, "draft")

        assert response.status_code == 400, response.content
        assert response.json()["error"]["code"] == "VALIDATION_ERROR"

    def test_post_requires_target_state(self, authed_client, workspace):
        session_id = _start_session(authed_client, workspace)

        response = authed_client.post(
            f"/api/v1/interviews/{session_id}/transitions/", {}, format="json"
        )

        assert response.status_code == 400, response.content

    def test_unknown_session_is_404(self, authed_client, workspace):
        response = _get_transitions(authed_client, str(uuid.uuid4()))

        assert response.status_code == 404, response.content

    def test_malformed_session_id_is_404(self, authed_client, workspace):
        """The mixin maps a non-UUID pk to NOT_FOUND, like every other type."""
        response = authed_client.get("/api/v1/interviews/not-a-uuid/transitions/")

        assert response.status_code == 404, response.content


class TestStatusGuardAfterTransition:
    def test_chat_is_refused_once_completed(self, authed_client, workspace):
        session_id = _start_session(authed_client, workspace)
        assert _post_transition(authed_client, session_id, "completed").status_code == 200

        response = authed_client.post(
            f"/api/v1/interviews/{session_id}/chat/", {"message": "hi"}, format="json"
        )

        assert response.status_code == 400, response.content
        assert "completed" in response.json()["error"]["message"]

    def test_answer_is_refused_once_abandoned(self, authed_client, workspace):
        session_id = _start_session(authed_client, workspace)
        assert _post_transition(authed_client, session_id, "abandoned").status_code == 200

        response = authed_client.post(
            f"/api/v1/interviews/{session_id}/answer/",
            {"field": "title", "value": "SSO"},
            format="json",
        )

        assert response.status_code == 400, response.content

    def test_completed_is_terminal(self, authed_client, workspace):
        """No edge leaves ``completed`` — the engine's graph, not a UI rule."""
        session_id = _start_session(authed_client, workspace)
        assert _post_transition(authed_client, session_id, "completed").status_code == 200

        response = _post_transition(authed_client, session_id, "abandoned")

        assert response.status_code == 400, response.content


class TestRoleGates:
    def test_viewer_cannot_transition(self, authed_client, tenant, workspace):
        session_id = _start_session(authed_client, workspace)
        viewer = _client_for(tenant, "viewer", ROLE_VIEWER, workspace)

        response = _post_transition(viewer, session_id, "completed")

        assert response.status_code == 403, response.content
        # The session is untouched by the refused request.
        assert _get_transitions(authed_client, session_id).json()["current_state"] == (
            "in_progress"
        )

    def test_non_member_cannot_transition(self, authed_client, tenant, workspace):
        session_id = _start_session(authed_client, workspace)
        outsider = _client_for(tenant, "outsider", None, workspace)

        response = _post_transition(outsider, session_id, "completed")

        assert response.status_code == 403, response.content
