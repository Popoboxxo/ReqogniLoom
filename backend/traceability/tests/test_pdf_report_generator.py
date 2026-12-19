"""Tests for traceability.pdf_report_generator's status resolution.

C4 (Datenmodell-Konsolidierung Phase 1 review): the PDF report is a
generated deliverable artifact — rendering a permanently-frozen creation-time
``status`` for every requirement is a visible product defect, not just an
internal inconsistency. ``_fetch_workspace_data`` must resolve ``status``
through ``workflow.state_reader``, batched, with a fallback to the (now
write-once) column for a Requirement never wired into a WorkflowItemState.
"""
from __future__ import annotations

import uuid

import pytest

from persistence.tenancy import TenantContext
from traceability.pdf_report_generator import _fetch_workspace_data

pytestmark = pytest.mark.django_db


def test_req_status_map_reflects_the_engine_state_not_the_stale_column():
    from persistence.models import Artifact, Requirement, Tenant, Workspace
    from workflow.lifecycle_manager import StateLifecycleManager
    from workflow.services import create_default_workflow
    from workflow.transition_validator import ValidationResult

    tenant = Tenant.objects.create(name="pdf-status-tenant", slug="pdf-status-tenant")
    TenantContext.set_tenant(tenant.id)
    try:
        workspace = Workspace.objects.create(tenant=tenant, name="pdf-status-ws")
        artifact = Artifact.objects.create(
            tenant=tenant, workspace=workspace, artifact_type="Requirement"
        )
        req = Requirement.objects.create(
            tenant=tenant,
            artifact=artifact,
            workspace=workspace,
            title="Rendered in the PDF",
        )

        create_default_workflow(
            workspace_id=workspace.id,
            # "extended", not "standard": the fixture drives a real transition
            # to "in_review", which only the extended preset declares. The
            # DATA-06 membership trigger now rejects a state outside the owning
            # definition instead of silently storing it.
            preset="extended",
            item_type="Requirement",
            tenant_id=tenant.id,
        )
        manager = StateLifecycleManager()
        manager.initialize_workflow_states([req.id], "Requirement", workspace.id)
        manager.perform_transition(
            item_id=req.id,
            item_type="Requirement",
            workspace_id=workspace.id,
            target_state="in_review",
            transitioned_by="test",
            validation_result=ValidationResult(valid=True),
        )
        # Task 12: the `status` column is dropped entirely -- there is no
        # frozen creation-time column value left to also check.

        data = _fetch_workspace_data(workspace.id, ctx=None)
    finally:
        TenantContext.clear_tenant()

    assert data["req_status_map"].get(str(req.id)) == "in_review"


def test_req_status_map_falls_back_to_the_column_for_an_untracked_requirement():
    from persistence.models import Artifact, Requirement, Tenant, Workspace

    tenant = Tenant.objects.create(
        name="pdf-status-untracked-tenant", slug="pdf-status-untracked-tenant"
    )
    TenantContext.set_tenant(tenant.id)
    try:
        workspace = Workspace.objects.create(tenant=tenant, name="pdf-status-untracked-ws")
        artifact = Artifact.objects.create(
            tenant=tenant, workspace=workspace, artifact_type="Requirement"
        )
        req = Requirement.objects.create(
            tenant=tenant,
            artifact=artifact,
            workspace=workspace,
            title="No workflow definition",
        )

        data = _fetch_workspace_data(workspace.id, ctx=None)
    finally:
        TenantContext.clear_tenant()

    assert data["req_status_map"].get(str(req.id)) is None
    # Task 12: the `status` column is dropped -- _build_requirement_document
    # falls back to the "draft" preset initial state when the map has no
    # entry (documented, reviewed data-loss tradeoff, see the Task 12 report
    # Finding 2), verified directly here since the map itself is the seam.


def test_user_controlled_text_is_escaped_in_paragraph_markup(monkeypatch):
    """#2518 H-231: category/workspace names never reach Paragraph markup raw.

    reportlab's ``Paragraph`` parses an XML-like markup, so an unescaped
    ``<`` in a user-controlled value either swallows the rest of the text,
    injects tags or crashes the export. The story is captured instead of
    rendered so the assertion sees the exact markup handed to reportlab.
    """
    from reportlab.platypus import Paragraph, SimpleDocTemplate

    from traceability.pdf_report_generator import _build_requirement_document

    captured: list = []
    monkeypatch.setattr(
        SimpleDocTemplate,
        "build",
        lambda self, story, *args, **kwargs: captured.extend(story),
    )

    class _Req:
        id = uuid.uuid4()
        category = "<script>cat</script>"
        title = "Title"
        description = "Description"
        version = 1

    data = {
        "workspace_name": "<b>WS</b>",
        "workspace_id": str(uuid.uuid4()),
        "terminology_profile": "<i>term</i>",
        "requirements": [_Req()],
        "req_status_map": {},
        "architecture_elements": [],
        "testcases": [],
        "tracelinks": [],
        "req_to_tests": {},
    }

    _build_requirement_document(data)

    joined = "\n".join(
        flowable.text
        for flowable in captured
        if isinstance(flowable, Paragraph)
    )
    assert "<b>WS</b>" not in joined
    assert "&lt;b&gt;WS&lt;/b&gt;" in joined
    assert "Category: &lt;script&gt;cat&lt;/script&gt;" in joined
