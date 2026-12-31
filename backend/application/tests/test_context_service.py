"""Tests for ContextService (Issue #377, context_graph Task 6).

Real-DB, following the same seeding convention as
``application/tests/test_search_service.py``.
"""
from __future__ import annotations

import uuid
from unittest.mock import MagicMock, patch

import pytest

from context_graph.tests.conftest import (
    seed_context_settings,
    seed_glossary_term,
    seed_requirement,
    seed_workspace,
)
from traceability.types import LinkType

pytestmark = pytest.mark.django_db(transaction=True)


def _clear():
    from persistence.tenancy import TenantContext

    TenantContext.clear_tenant()


class TestGetContext:
    def test_hard_and_soft_edges_are_kept_separate(self):
        from application.context_service import get_context
        from application.event_bus import DomainEvent
        from context_graph.projector import ContextGraphProjector
        from persistence.models import TraceLink
        from traceability.types import LinkType

        tenant, workspace, ctx = seed_workspace("cg-ctxsvc")
        seed_context_settings(tenant, workspace, enabled_generators=["glossary"])
        seed_glossary_term(tenant, workspace, term="Autopilot")
        req_a = seed_requirement(tenant, workspace, title="Autopilot engage", uid="REQ-A")
        req_b = seed_requirement(tenant, workspace, title="Autopilot disengage", uid="REQ-B")
        req_parent = seed_requirement(tenant, workspace, title="Parent req", uid="REQ-P")

        # A real hard TraceLink (derives-from) — distinct from the soft
        # shares-term edge the glossary generator will produce for A/B.
        TraceLink.objects.create(
            tenant=tenant,
            source=req_a.artifact,
            target=req_parent.artifact,
            link_type=LinkType.DERIVES_FROM,
        )

        # Trigger the projector for the soft edge.
        event = DomainEvent(
            event_type="RequirementCreated",
            entity_id=req_a.id,
            workspace_id=workspace.id,
            payload={"artifact_id": str(req_a.artifact_id)},
        )
        ContextGraphProjector().handle_event(event)
        from persistence.tenancy import TenantContext

        TenantContext.set_tenant(tenant.id)

        try:
            result = get_context(req_a.artifact_id, ctx)
        finally:
            _clear()

        assert any(n.artifact_id == str(req_parent.artifact_id) for n in result.downstream)
        assert any(n.artifact_id == str(req_b.artifact_id) for n in result.semantic)
        # Hard/soft never mixed into one list.
        assert not any(n.artifact_id == str(req_b.artifact_id) for n in result.downstream)
        assert not any(n.artifact_id == str(req_parent.artifact_id) for n in result.semantic)
        assert result.stale is False

    def test_no_settings_row_reports_stale_with_empty_semantic(self):
        from application.context_service import get_context

        tenant, workspace, ctx = seed_workspace("cg-ctxsvc-nosettings")
        req = seed_requirement(tenant, workspace, title="Solo requirement", uid="REQ-S")

        try:
            result = get_context(req.artifact_id, ctx)
        finally:
            _clear()

        assert result.stale is True
        assert result.semantic == []

    def test_unknown_include_value_raises(self):
        from application.base import ValidationError
        from application.context_service import get_context

        tenant, workspace, ctx = seed_workspace("cg-ctxsvc-badinclude")
        req = seed_requirement(tenant, workspace, title="Req", uid="REQ-X")

        try:
            with pytest.raises(ValidationError):
                get_context(req.artifact_id, ctx, include=["bogus"])
        finally:
            _clear()


class TestGetRelated:
    def test_tenant_scope_is_rejected_not_narrowed(self):
        from application.context_service import UnsupportedScopeError, get_related

        tenant, workspace, ctx = seed_workspace("cg-related-scope")
        req = seed_requirement(tenant, workspace, title="Req", uid="REQ-Y")

        try:
            with pytest.raises(UnsupportedScopeError):
                get_related(req.artifact_id, ctx, scope="tenant")
        finally:
            _clear()

    def test_empty_result_is_empty_list(self):
        from application.context_service import get_related

        tenant, workspace, ctx = seed_workspace("cg-related-empty")
        req = seed_requirement(tenant, workspace, title="Lonely req", uid="REQ-Z")

        try:
            result = get_related(req.artifact_id, ctx)
        finally:
            _clear()

        assert result.related == []
        assert result.scope == "workspace"

    def test_related_returns_soft_edges_with_enrichment(self):
        from application.context_service import get_related
        from application.event_bus import DomainEvent
        from context_graph.projector import ContextGraphProjector

        tenant, workspace, ctx = seed_workspace("cg-related-hit")
        seed_context_settings(tenant, workspace, enabled_generators=["glossary"])
        seed_glossary_term(tenant, workspace, term="Autopilot")
        req_a = seed_requirement(tenant, workspace, title="Autopilot engage", uid="REQ-A")
        req_b = seed_requirement(tenant, workspace, title="Autopilot disengage", uid="REQ-B")

        event = DomainEvent(
            event_type="RequirementCreated",
            entity_id=req_a.id,
            workspace_id=workspace.id,
            payload={"artifact_id": str(req_a.artifact_id)},
        )
        ContextGraphProjector().handle_event(event)
        from persistence.tenancy import TenantContext

        TenantContext.set_tenant(tenant.id)

        try:
            result = get_related(req_a.artifact_id, ctx)
        finally:
            _clear()

        assert len(result.related) == 1
        hit = result.related[0]
        assert hit.artifact_id == str(req_b.artifact_id)
        assert hit.title == "Autopilot disengage"
        assert hit.edge_kind == "shares-term"


def _link(tenant, source_artifact, target_artifact, link_type):
    from persistence.models import TraceLink

    TraceLink.objects.create(
        tenant=tenant,
        source=source_artifact,
        target=target_artifact,
        link_type=link_type,
    )


def _seed_risk(tenant, workspace, *, title: str):
    """Task 12: no `status` kwarg -- the column is dropped. A freshly-seeded
    risk has no WorkflowItemState either, so it starts "untracked" until a
    caller (e.g. _close_via_engine) registers one."""
    from application.models import Risk
    from persistence.models import Artifact

    artifact = Artifact.objects.create(tenant=tenant, workspace=workspace, artifact_type="Risk")
    risk = Risk.objects.create(
        artifact=artifact,
        workspace_id=workspace.id,
        tenant_id=tenant.id,
        title=title,
    )
    return artifact, risk


def _seed_issue(tenant, workspace, *, title: str):
    """Task 12: no `status` kwarg -- the column is dropped. A freshly-seeded
    issue has no WorkflowItemState either, so it starts "untracked" until a
    caller (e.g. _close_via_engine) registers one."""
    from application.models import Issue
    from persistence.models import Artifact

    artifact = Artifact.objects.create(tenant=tenant, workspace=workspace, artifact_type="Issue")
    issue = Issue.objects.create(
        artifact=artifact,
        workspace_id=workspace.id,
        tenant_id=tenant.id,
        title=title,
    )
    return artifact, issue


def _close_via_engine(tenant, workspace, item_id, item_type, preset, target_state):
    """Drive a real WorkflowEngine transition without the (now removed)
    ``status`` column mirror — proves the seam, not the raw column, is what
    ``_open_risks_for_artifact``/``_open_issues_for_artifact`` must trust."""
    from workflow.lifecycle_manager import StateLifecycleManager
    from workflow.services import create_default_workflow
    from workflow.transition_validator import ValidationResult

    create_default_workflow(
        workspace_id=workspace.id, preset=preset, item_type=item_type, tenant_id=tenant.id
    )
    manager = StateLifecycleManager()
    manager.initialize_workflow_states([item_id], item_type, workspace.id)
    manager.perform_transition(
        item_id=item_id,
        item_type=item_type,
        workspace_id=workspace.id,
        target_state=target_state,
        transitioned_by="test",
        validation_result=ValidationResult(valid=True),
    )


class TestOpenRisksAndIssuesReadTheEngine:
    """Datenmodell-Konsolidierung Phase 1 (Finding A.2): ``_open_risks_for_artifact``/
    ``_open_issues_for_artifact`` must resolve the current state through
    ``workflow.state_reader`` — the ``status`` column is no longer written by
    the workflow engine and would otherwise report a stale value forever."""

    def test_open_risks_excludes_a_risk_closed_only_in_the_engine(self):
        from application.context_service import _open_risks_for_artifact

        tenant, workspace, ctx = seed_workspace("cg-risk-engine")
        req = seed_requirement(tenant, workspace, title="Req", uid="REQ-RISK-1")
        risk_artifact, risk = _seed_risk(tenant, workspace, title="Stale risk")
        # 'mitigates' runs Risk -> Requirement (link_types.builtin).
        _link(tenant, risk_artifact, req.artifact, LinkType.MITIGATES.value)

        try:
            # Task 12: the `status` column is dropped entirely -- only
            # WorkflowItemState can say "Closed" now.
            _close_via_engine(tenant, workspace, risk.id, "Risk", "risk_default", "Closed")
            result = _open_risks_for_artifact(req.artifact_id)
        finally:
            _clear()

        assert result == []

    def test_open_risks_keeps_a_tracked_open_risk_with_resolved_status(self):
        from application.context_service import _open_risks_for_artifact

        tenant, workspace, ctx = seed_workspace("cg-risk-open")
        req = seed_requirement(tenant, workspace, title="Req", uid="REQ-RISK-2")
        risk_artifact, risk = _seed_risk(tenant, workspace, title="Open risk")
        # 'mitigates' runs Risk -> Requirement (link_types.builtin).
        _link(tenant, risk_artifact, req.artifact, LinkType.MITIGATES.value)

        try:
            _close_via_engine(
                tenant, workspace, risk.id, "Risk", "risk_default", "Monitored"
            )
            result = _open_risks_for_artifact(req.artifact_id)
        finally:
            _clear()

        assert len(result) == 1
        assert result[0]["status"] == "Monitored"

    def test_open_risks_falls_back_to_the_initial_state_for_an_untracked_risk(self):
        """No WorkflowItemState row at all (e.g. a pre-Phase-0 row). Task 12:
        the `status` column is dropped, so the function can no longer fall
        back to a frozen legacy value -- it reports the risk_default
        preset's initial state ("Identified") instead (documented, reviewed
        data-loss tradeoff, see the Task 12 report Finding 2). "Identified"
        is an open state, so the risk must not be silently dropped from the
        open-risks list."""
        from application.context_service import _open_risks_for_artifact

        tenant, workspace, ctx = seed_workspace("cg-risk-untracked")
        req = seed_requirement(tenant, workspace, title="Req", uid="REQ-RISK-3")
        risk_artifact, risk = _seed_risk(tenant, workspace, title="Untracked risk")
        # 'mitigates' runs Risk -> Requirement (link_types.builtin).
        _link(tenant, risk_artifact, req.artifact, LinkType.MITIGATES.value)

        try:
            result = _open_risks_for_artifact(req.artifact_id)
        finally:
            _clear()

        assert len(result) == 1
        assert result[0]["status"] == "Identified"

    def test_open_issues_excludes_an_issue_closed_only_in_the_engine(self):
        from application.context_service import _open_issues_for_artifact

        tenant, workspace, ctx = seed_workspace("cg-issue-engine")
        req = seed_requirement(tenant, workspace, title="Req", uid="REQ-ISSUE-1")
        issue_artifact, issue = _seed_issue(tenant, workspace, title="Stale issue")
        # No built-in link type has Issue on either side of a Requirement
        # pair (genuine catalog gap, see link_types/grandfathered.py); the
        # lookup below is direction- and type-agnostic, so 'references' is
        # only a placeholder to satisfy the LinkType enum, not a claim about
        # catalog-conformant direction.
        _link(tenant, req.artifact, issue_artifact, LinkType.REFERENCES.value)

        try:
            _close_via_engine(
                tenant, workspace, issue.id, "Issue", "issue_default", "closed"
            )
            result = _open_issues_for_artifact(req.artifact_id)
        finally:
            _clear()

        assert result == []


class TestSoftEdgeDeterminism:
    """APP-004: deterministic top-N for equal-confidence soft edges."""

    def test_equal_confidence_edges_use_id_as_unique_tie_breaker(self):
        from application import context_service

        artifact_id = uuid.uuid4()
        tenant_id = uuid.uuid4()
        with (
            patch("context_graph.models.ContextEdge.objects") as mock_mgr,
            patch.object(context_service, "_enrich_artifact_ids", return_value={}),
        ):
            qs = MagicMock()
            qs.filter.return_value = qs
            qs.order_by.return_value = qs
            qs.__getitem__.return_value = qs
            qs.values.return_value = []
            mock_mgr.filter.return_value = qs
            context_service._soft_edges_for_artifact(artifact_id, tenant_id, limit=5)

        qs.order_by.assert_called_once_with("-confidence", "id")


class TestReadAuthorization:
    """H-42: the context read path is tenant-scoped and authorized."""

    def test_get_context_rejects_an_artifact_of_another_tenant(self):
        from application.base import NotFoundError
        from application.context_service import get_context

        _tenant_a, _workspace_a, ctx_a = seed_workspace("cg-authz-a")
        tenant_b, workspace_b, _ctx_b = seed_workspace("cg-authz-b")
        foreign = seed_requirement(tenant_b, workspace_b, title="Foreign", uid="REQ-F")

        # seed_workspace left tenant B active: the tenant must come from the
        # caller's ctx, never from ambient thread state.
        try:
            with pytest.raises(NotFoundError):
                get_context(foreign.artifact_id, ctx_a)
        finally:
            _clear()

    def test_get_context_requires_a_read_capable_role(self):
        from application.base import PermissionDeniedError
        from application.context_service import get_context
        from auth_tenancy.context import AuthContext

        tenant, workspace, ctx = seed_workspace("cg-authz-roles")
        req = seed_requirement(tenant, workspace, title="Req", uid="REQ-RO")
        no_roles = AuthContext(
            user_id=ctx.user_id,
            tenant_id=tenant.id,
            active_roles=(),
            auth_method=ctx.auth_method,
            workspace_id=workspace.id,
        )

        try:
            with pytest.raises(PermissionDeniedError):
                get_context(req.artifact_id, no_roles)
        finally:
            _clear()


class TestSettingsAuthorization:
    """H-43: settings writes are admin-only and tenant-scoped in the service."""

    def test_update_settings_requires_admin(self):
        from application.base import PermissionDeniedError
        from application.context_service import update_settings

        _tenant, workspace, ctx = seed_workspace("cg-settings-admin")

        try:
            with pytest.raises(PermissionDeniedError):
                update_settings(workspace.id, ctx, enabled=True)
        finally:
            _clear()

    def test_update_settings_rejects_a_foreign_workspace(self):
        from application.base import NotFoundError
        from application.context_service import update_settings
        from auth_tenancy.context import AuthContext

        _tenant_a, _workspace_a, ctx_a = seed_workspace("cg-settings-a")
        _tenant_b, workspace_b, _ctx_b = seed_workspace("cg-settings-b")
        admin_a = AuthContext(
            user_id=ctx_a.user_id,
            tenant_id=ctx_a.tenant_id,
            active_roles=("admin",),
            auth_method=ctx_a.auth_method,
        )

        try:
            with pytest.raises(NotFoundError):
                update_settings(workspace_b.id, admin_a, enabled=True)
        finally:
            _clear()

    def test_trigger_manual_rebuild_rejects_a_foreign_settings_row(self):
        from application.base import NotFoundError
        from application.context_service import (
            trigger_manual_rebuild,
            update_settings,
        )
        from auth_tenancy.context import AuthContext

        _tenant_a, _workspace_a, ctx_a = seed_workspace("cg-rebuild-a")
        tenant_b, workspace_b, _ctx_b = seed_workspace("cg-rebuild-b")
        seed_context_settings(tenant_b, workspace_b)
        admin_a = AuthContext(
            user_id=ctx_a.user_id,
            tenant_id=ctx_a.tenant_id,
            active_roles=("admin",),
            auth_method=ctx_a.auth_method,
        )

        try:
            with pytest.raises(NotFoundError):
                trigger_manual_rebuild(workspace_b.id, admin_a)
        finally:
            _clear()

    def test_trigger_manual_rebuild_creates_missing_settings_row(self):
        """Issue #2725: rebuild creates safe defaults instead of dead-ending."""
        from application.context_service import trigger_manual_rebuild
        from auth_tenancy.context import AuthContext
        from context_graph.models import WorkspaceContextSettings

        tenant, workspace, ctx = seed_workspace("cg-rebuild-defaults")
        admin = AuthContext(
            user_id=ctx.user_id,
            tenant_id=ctx.tenant_id,
            active_roles=("admin",),
            auth_method=ctx.auth_method,
        )

        try:
            with patch("context_graph.tasks.rebuild_workspace_graph_task.delay") as delay:
                trigger_manual_rebuild(workspace.id, admin)
            delay.assert_called_once_with(str(workspace.id))
            row = WorkspaceContextSettings.objects.get(workspace_id=workspace.id)
            assert row.enabled is True
            assert row.enabled_generators == ["glossary"]
        finally:
            _clear()
