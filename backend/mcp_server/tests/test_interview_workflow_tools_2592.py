"""#2592 — ``interview.transitions`` / ``interview.transition`` over MCP.

The issue's finding: ``interview.*`` exposed the whole session lifecycle except
the workflow itself, so an agent could start/answer/formalize/abandon a session
but could not read or drive ``interview_default``'s transitions — the one thing
every other workflow-backed entity type already had (``artifact.transitions``).

These tests use the real service (no mocked ``InterviewService``), like
``test_interview_tool_group_formalize_parity.py``: the point is the parity
contract between the two transports, and a mocked service cannot prove that
``interview.transition`` reaches the engine's gates or that the payload shape
matches REST's ``GET/POST .../transitions/``.

Also pins the dispatcher-level registrations a new tool silently needs:

* ``mcp_server.workspace_scope._TOOL_TARGETS`` — without it the call is gated
  against the caller's tenant-wide role union instead of the session's own
  workspace (``test_mcp_workspace_scope.py`` ratchets this for every tool);
* ``mcp_server.tool_policy.GROUP_SPECS`` — ``interview.transitions`` is a READ
  operation and must not require the write role.
"""
from __future__ import annotations

import uuid

import pytest

from auth_tenancy.context import AuthContext, AuthMethod
from mcp_server.tools.interview import InterviewToolGroup
from persistence.models import Tenant, User, Workspace
from persistence.tenancy import TenantContext
from workflow import state_reader
from workflow.services import create_default_workflow

pytestmark = pytest.mark.django_db

# Fixture-only key: no real credential, just a shape the auth stub accepts. The
# ``placeholder`` marker is the W1 secret scanner's documented allowlist token
# (``_SAFE_PATTERNS``) — the scanner pattern still matches, the allowlist is
# what clears it.
VALID_API_KEY = "reqlo_placeholder_testkey1234"


@pytest.fixture
def tenant(db: None) -> Tenant:
    return Tenant.objects.create(name="2592 Tenant", slug="issue-2592-tenant")


@pytest.fixture
def workspace(tenant: Tenant) -> Workspace:
    """A workspace with a provisioned ``interview_default`` definition.

    Same shape the real stack provisions (``workspace_provisioning`` loops
    ``workflow.item_types.WORKFLOW_ITEM_TYPES``); only the Interview definition
    is needed here.
    """
    TenantContext.set_tenant(tenant.id)
    try:
        workspace = Workspace.objects.create(tenant=tenant, name="WF WS")
        create_default_workflow(
            workspace_id=workspace.id,
            preset="interview_default",
            item_type="Interview",
            tenant_id=tenant.id,
        )
        return workspace
    finally:
        TenantContext.clear_tenant()


@pytest.fixture
def user(tenant: Tenant) -> User:
    return User.objects.create(
        username="issue-2592-user",
        email="issue-2592@example.test",
        tenant=tenant,
        is_active=True,
    )


@pytest.fixture
def ctx(tenant: Tenant, user: User) -> AuthContext:
    return AuthContext(
        user_id=user.id,
        tenant_id=tenant.id,
        active_roles=("editor",),
        auth_method=AuthMethod.API_KEY,
    )


def _start(group: InterviewToolGroup, ctx: AuthContext, workspace: Workspace) -> str:
    started = group.execute_tool(
        tool_name="interview.start",
        params={"artifact_type": "Requirement", "workspace_id": str(workspace.id)},
        auth_context=ctx,
        api_key=VALID_API_KEY,
    )
    assert started.success is True, started.message
    return started.data["id"]


def _transitions(group: InterviewToolGroup, ctx: AuthContext, session_id: str):
    return group.execute_tool(
        tool_name="interview.transitions",
        params={"session_id": session_id},
        auth_context=ctx,
        api_key=VALID_API_KEY,
    )


def _transition(group: InterviewToolGroup, ctx: AuthContext, session_id: str, **extra):
    return group.execute_tool(
        tool_name="interview.transition",
        params={"session_id": session_id, **extra},
        auth_context=ctx,
        api_key=VALID_API_KEY,
    )


class TestInterviewTransitionsTool:
    def test_reads_the_interview_default_graph(self, ctx, workspace):
        group = InterviewToolGroup()
        session_id = _start(group, ctx, workspace)

        result = _transitions(group, ctx, session_id)

        assert result.success is True, result.message
        payload = result.data
        assert payload["current_state"] == "in_progress"
        assert payload["item_type"] == "Interview"
        assert payload["version"] is not None
        assert set(payload["states"]) == {"in_progress", "completed", "abandoned"}
        assert {
            transition["target_state"] for transition in payload["allowed_transitions"]
        } == {"completed", "abandoned"}
        # Same key shape as artifact.transitions, so one agent loop can consume
        # either tool without branching.
        assert set(payload["allowed_transitions"][0]) == {
            "target_state",
            "requires_change_reason",
            "signature_gate",
        }

    def test_unknown_session_is_not_found(self, ctx, workspace):
        group = InterviewToolGroup()

        result = _transitions(group, ctx, str(uuid.uuid4()))

        assert result.success is False
        assert result.error_code == "NOT_FOUND", result.message


class TestInterviewTransitionTool:
    def test_performs_an_allowed_transition(self, ctx, workspace):
        group = InterviewToolGroup()
        session_id = _start(group, ctx, workspace)

        result = _transition(group, ctx, session_id, target_state="completed")

        assert result.success is True, result.message
        assert result.data["previous_state"] == "in_progress"
        assert result.data["new_state"] == "completed"
        assert state_reader.current_state("Interview", session_id) == "completed"

    def test_refuses_an_illegal_target_state(self, ctx, workspace):
        group = InterviewToolGroup()
        session_id = _start(group, ctx, workspace)

        result = _transition(group, ctx, session_id, target_state="draft")

        assert result.success is False
        assert result.error_code == "VALIDATION_ERROR", result.message

    def test_requires_target_state(self, ctx, workspace):
        group = InterviewToolGroup()
        session_id = _start(group, ctx, workspace)

        result = group.execute_tool(
            tool_name="interview.transition",
            params={"session_id": session_id},
            auth_context=ctx,
            api_key=VALID_API_KEY,
        )

        assert result.success is False
        assert result.error_code == "VALIDATION_ERROR", result.message

    def test_stale_expected_version_is_a_conflict(self, ctx, workspace):
        """CR-08 parity: the integer revision is forwarded, not silently dropped."""
        group = InterviewToolGroup()
        session_id = _start(group, ctx, workspace)

        result = _transition(
            group,
            ctx,
            session_id,
            target_state="completed",
            expected_version=999,
        )

        assert result.success is False
        assert result.error_code == "CONFLICT", result.message


class TestDispatcherRegistrations:
    def test_both_tools_resolve_their_workspace_from_the_session(self):
        """``_TOOL_TARGETS`` entry — without it the call is unscoped (fail-closed
        denial, i.e. unusable, rather than working)."""
        from mcp_server.workspace_scope import _TOOL_TARGETS

        for name in ("interview.transitions", "interview.transition"):
            assert _TOOL_TARGETS.get(name) == (("session_id", "interview"),), name

    def test_transitions_is_a_read_tool_and_transition_a_write(self):
        from mcp_server.tool_registry import ToolRegistry

        registry = ToolRegistry()
        assert registry._is_write_tool("interview.transitions") is False
        assert registry._is_write_tool("interview.transition") is True
