"""#2592 — the workflow-state backfill covers interview sessions too.

``backfill_workflow_item_states`` is the maintenance seam for rows that predate
the create-time workflow seeding. Interview sessions are workflow-tracked
(``("Interview", "interview_default")``) but are not ``Artifact``-backed, so
they were missing from that sweep: a session created before ``start()`` seeded
the state — or while its workspace had no ``interview_default`` definition —
kept reporting the preset's *fallback* state for the rest of its life, which is
exactly the "in_progress vs never initialised" ambiguity the issue reports.

The command is idempotent (it delegates to
``StateLifecycleManager.ensure_item_state``), so running it twice must not
create a second row or reset an existing state.
"""
from __future__ import annotations

import pytest
from django.core.management import call_command

from persistence.models import InterviewSession, Tenant, Workspace
from persistence.tenancy import TenantContext
from workflow import state_reader
from workflow.models import WorkflowItemState
from workflow.services import create_default_workflow

pytestmark = pytest.mark.django_db


@pytest.fixture
def tenant(db: None) -> Tenant:
    return Tenant.objects.create(name="2592 Backfill", slug="issue-2592-backfill")


@pytest.fixture
def workspace(tenant: Tenant) -> Workspace:
    TenantContext.set_tenant(tenant.id)
    try:
        workspace = Workspace.objects.create(tenant=tenant, name="Backfill WS")
        create_default_workflow(
            workspace_id=workspace.id,
            preset="interview_default",
            item_type="Interview",
            tenant_id=tenant.id,
        )
        return workspace
    finally:
        TenantContext.clear_tenant()


def _legacy_session(tenant: Tenant, workspace: Workspace) -> InterviewSession:
    """A session row with no ``WorkflowItemState`` — the pre-#2592 shape."""
    TenantContext.set_tenant(tenant.id)
    try:
        return InterviewSession.objects.create(
            workspace_id=workspace.id,
            artifact_type="Requirement",
            session_kind=InterviewSession.SESSION_KIND_SINGLE,
            collected_fields={},
        )
    finally:
        TenantContext.clear_tenant()


def _states(session_id) -> list[WorkflowItemState]:
    return list(
        WorkflowItemState.unscoped.filter(item_id=session_id, item_type="Interview")
    )


def test_backfill_seeds_a_missing_interview_state(tenant, workspace):
    session = _legacy_session(tenant, workspace)
    assert _states(session.id) == []

    call_command("backfill_workflow_item_states", workspace_id=str(workspace.id))

    states = _states(session.id)
    assert len(states) == 1
    assert states[0].current_state == "in_progress"
    TenantContext.set_tenant(tenant.id)
    try:
        assert state_reader.current_state("Interview", session.id) == "in_progress"
    finally:
        TenantContext.clear_tenant()


def test_backfill_is_idempotent(tenant, workspace):
    session = _legacy_session(tenant, workspace)

    call_command("backfill_workflow_item_states", workspace_id=str(workspace.id))
    call_command("backfill_workflow_item_states", workspace_id=str(workspace.id))

    assert len(_states(session.id)) == 1
