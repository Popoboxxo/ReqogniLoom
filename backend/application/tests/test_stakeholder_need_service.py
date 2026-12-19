"""
Tests for StakeholderNeedService change_reason policy enforcement.

Regression tests for fix: is_change_reason_required() call-site mismatch.

Coverage:
  - create: does not check change_reason (only applies to updates/deletes)
  - update: enforces change_reason when required by preset policy
  - delete: enforces change_reason when required by preset policy
"""
from __future__ import annotations

import uuid
from unittest.mock import MagicMock, PropertyMock, patch

import pytest

from application.base import NotFoundError, PermissionDeniedError, ValidationError
from application.stakeholder_need_service import StakeholderNeedService

pytestmark = pytest.mark.django_db


# Patch the DomainEventBus at module level for all tests.
#
# StakeholderNeedService emits domain events via the inherited
# ServiceBase._emit_event -> get_event_bus().publish() path (Transactional
# Outbox). Mocking the bus prevents transaction.on_commit side-effects while
# letting tests assert that the correct event was emitted.
@pytest.fixture(autouse=True)
def mock_event_bus():
    """Mock the DomainEventBus so _emit_event does not hit the outbox."""
    with patch("application.base.get_event_bus") as mock_get_bus:
        bus = MagicMock()
        mock_get_bus.return_value = bus
        yield bus


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_ctx(*, tenant_id=None, user_id=None, active_roles=("editor",)):
    """Create a mock AuthContext.

    active_roles defaults to ("editor",) — a real write-permitting role —
    since ServiceBase._assert_write_permission now does a positive RBAC-matrix
    check (fail-closed) instead of a deny-list; leaving active_roles
    unconfigured on the MagicMock would fail the check rather than pass it.
    Call sites that specifically test RBAC boundaries override this
    explicitly (see ctx.active_roles = ("viewer",) below).
    """
    ctx = MagicMock()
    ctx.tenant_id = tenant_id or uuid.uuid4()
    ctx.user_id = user_id or uuid.uuid4()
    ctx.active_roles = active_roles
    return ctx


def _make_preset(*, change_reason="optional"):
    """Create a mock PresetRules object."""
    preset = MagicMock()
    preset.change_reason = change_reason
    return preset


WS_ID = uuid.uuid4()
NEED_ID = uuid.uuid4()
TENANT_ID = uuid.uuid4()


# ---------------------------------------------------------------------------
# Create (change_reason NOT checked)
# ---------------------------------------------------------------------------


class TestCreateStakeholderNeed:
    """Create should not enforce change_reason policy."""

    def test_create_with_extended_preset_does_not_raise(self):
        """create() does not check change_reason even with extended preset."""
        svc = StakeholderNeedService(preset_policy_service=None)

        workspace = MagicMock()
        workspace.id = WS_ID
        workspace.tenant_id = TENANT_ID

        with (
            patch(
                "application.stakeholder_need_service.Workspace.objects.get",
                return_value=workspace,
            ),
            patch(
                "application.stakeholder_need_service.Artifact.objects.create"
            ) as mock_artifact_create,
            patch(
                "application.stakeholder_need_service.StakeholderNeed.objects.create"
            ) as mock_need_create,
        ):
            artifact = MagicMock()
            artifact.workspace_id = WS_ID
            mock_artifact_create.return_value = artifact

            need = MagicMock()
            need.id = NEED_ID
            need.created_at = MagicMock()
            need.modified_at = MagicMock()
            need.artifact = artifact
            need.version = 1
            mock_need_create.return_value = need

            ctx = _make_ctx(tenant_id=TENANT_ID)

            # Should not raise even if preset policy required change_reason
            result = svc.create(
                ctx=ctx,
                workspace_id=WS_ID,
                title="Test Need",
                description="A test stakeholder need",
            )

            assert result is not None


# ---------------------------------------------------------------------------
# REQ-022: RBAC gate at create() entrance (S-03)
# ---------------------------------------------------------------------------


class TestCreateRBACGate:
    """REQ-022 (S-03): RBAC gate prevents unauthorized creation."""

    def test_create_raises_for_viewer_role(self):
        """create() raises PermissionDeniedError when caller has 'viewer' role."""
        svc = StakeholderNeedService(preset_policy_service=None)
        ctx = _make_ctx(tenant_id=TENANT_ID)
        # Simulate viewer — the only role that must be rejected.
        ctx.active_roles = ("viewer",)

        with pytest.raises(PermissionDeniedError):
            svc.create(
                ctx=ctx,
                workspace_id=WS_ID,
                title="Should not be created",
            )

    def test_create_succeeds_for_editor_role(self):
        """create() proceeds past the RBAC gate when caller has 'editor' role."""
        svc = StakeholderNeedService(preset_policy_service=None)
        ctx = _make_ctx(tenant_id=TENANT_ID)
        ctx.active_roles = ("editor",)

        workspace = MagicMock()
        workspace.id = WS_ID
        workspace.tenant_id = TENANT_ID

        with (
            patch(
                "application.stakeholder_need_service.Workspace.objects.get",
                return_value=workspace,
            ),
            patch(
                "application.stakeholder_need_service.Artifact.objects.create"
            ) as mock_artifact_create,
            patch(
                "application.stakeholder_need_service.StakeholderNeed.objects.create"
            ) as mock_need_create,
        ):
            artifact = MagicMock()
            artifact.workspace_id = WS_ID
            mock_artifact_create.return_value = artifact

            need = MagicMock()
            need.id = NEED_ID
            need.title = "Editor Need"
            need.artifact = artifact
            need.version = 1
            mock_need_create.return_value = need

            result = svc.create(
                ctx=ctx,
                workspace_id=WS_ID,
                title="Editor Need",
            )

        assert result is not None


# ---------------------------------------------------------------------------
# #2518 H-184/H-185: write gates on update(), delete() and the derive dispatch
# ---------------------------------------------------------------------------


class TestWriteRBACGate:
    """#2518: update()/delete()/derive_requirements_async() run the RBAC gate.

    create() always had the gate (REQ-022); the other write-capable entry
    points trusted the REST layer alone, so a direct service caller (MCP,
    script, Celery task) bypassed the RBAC matrix entirely.
    """

    def test_update_raises_for_viewer_role(self):
        svc = StakeholderNeedService(preset_policy_service=None)
        ctx = _make_ctx(tenant_id=TENANT_ID)
        ctx.active_roles = ("viewer",)

        with pytest.raises(PermissionDeniedError):
            svc.update(ctx=ctx, need_id=NEED_ID, title="Should not be written")

    def test_delete_raises_for_viewer_role(self):
        svc = StakeholderNeedService(preset_policy_service=None)
        ctx = _make_ctx(tenant_id=TENANT_ID)
        ctx.active_roles = ("viewer",)

        with pytest.raises(PermissionDeniedError):
            svc.delete(ctx=ctx, need_id=NEED_ID)

    def test_derive_raises_for_viewer_role(self):
        svc = StakeholderNeedService()
        ctx = _make_ctx(tenant_id=TENANT_ID)
        ctx.active_roles = ("viewer",)

        with pytest.raises(PermissionDeniedError):
            svc.derive_requirements_async(ctx, NEED_ID)

    def test_derive_arms_tenant_context_before_dispatch(self):
        """H-185: the tenant-scoped read and the dispatched task need the tenant."""
        from persistence.tenancy import TenantContext

        svc = StakeholderNeedService()
        ctx = _make_ctx(tenant_id=TENANT_ID)
        seen_tenants = []

        def _fake_get(**_kwargs):
            seen_tenants.append(TenantContext.get_tenant())
            return MagicMock()

        with (
            patch(
                "application.stakeholder_need_service.StakeholderNeed.objects.get",
                side_effect=_fake_get,
            ),
            patch(
                "llm_adapter.services.derive_requirements",
                return_value={"task_id": "task-1"},
            ) as mock_derive,
        ):
            result = svc.derive_requirements_async(ctx, NEED_ID)

        assert seen_tenants == [TENANT_ID]
        mock_derive.assert_called_once_with(str(NEED_ID))
        assert result == {"task_id": "task-1"}


# ---------------------------------------------------------------------------
# Update (change_reason IS checked when required)
# ---------------------------------------------------------------------------


class TestUpdateStakeholderNeed:
    """Update enforces change_reason when required by preset policy."""

    def test_update_without_change_reason_with_mandatory_preset_raises(self):
        """update() raises when change_reason is required but not provided."""
        mock_policy_svc = MagicMock()
        mock_policy_svc.is_change_reason_required.return_value = True

        svc = StakeholderNeedService(preset_policy_service=mock_policy_svc)

        need = MagicMock()
        artifact = MagicMock()
        artifact.workspace_id = WS_ID
        need.artifact = artifact
        need.id = NEED_ID
        need.version = 1

        ctx = _make_ctx(tenant_id=TENANT_ID)

        with patch(
            "application.stakeholder_need_service.StakeholderNeed.objects.select_related"
        ) as mock_select:
            mock_query = MagicMock()
            mock_query.get.return_value = need
            mock_select.return_value = mock_query

            # Call update with empty change_reason
            with pytest.raises(ValidationError, match="change_reason is required"):
                svc.update(
                    ctx=ctx,
                    need_id=NEED_ID,
                    title="Updated Title",
                    change_reason="",  # Empty — should trigger validation
                )

            # Verify the policy service was called with correct arguments
            mock_policy_svc.is_change_reason_required.assert_called_once_with(
                str(WS_ID)
            )

    def test_update_with_change_reason_and_mandatory_preset_succeeds(self):
        """update() succeeds when change_reason is provided and required."""
        mock_policy_svc = MagicMock()
        mock_policy_svc.is_change_reason_required.return_value = True

        svc = StakeholderNeedService(preset_policy_service=mock_policy_svc)

        need = MagicMock()
        artifact = MagicMock()
        artifact.workspace_id = WS_ID
        artifact.id = uuid.uuid4()
        need.artifact = artifact
        need.id = NEED_ID
        need.title = "Old Title"
        need.description = ""
        need.category = ""
        need.status = "draft"
        need.moscow_priority = None
        need.version = 1
        need.created_by_id = uuid.uuid4()

        ctx = _make_ctx(tenant_id=TENANT_ID)
        # REQ-159: AuthContext exposes user_id, not user.
        ctx.user_id = uuid.UUID("00000000-0000-0000-0000-000000000001")

        with patch(
            "application.stakeholder_need_service.StakeholderNeed.objects.select_related"
        ) as mock_select:
            mock_query = MagicMock()
            mock_query.get.return_value = need
            mock_select.return_value = mock_query

            # Call update WITH change_reason
            result = svc.update(
                ctx=ctx,
                need_id=NEED_ID,
                title="Updated Title",
                change_reason="Bug fix",  # Provided — should succeed
            )

            assert result is not None
            mock_policy_svc.is_change_reason_required.assert_called_once_with(
                str(WS_ID)
            )

    def test_update_with_optional_preset_ignores_change_reason_policy(self):
        """update() does not enforce change_reason when preset is optional."""
        mock_policy_svc = MagicMock()
        mock_policy_svc.is_change_reason_required.return_value = False

        svc = StakeholderNeedService(preset_policy_service=mock_policy_svc)

        need = MagicMock()
        artifact = MagicMock()
        artifact.workspace_id = WS_ID
        artifact.id = uuid.uuid4()
        need.artifact = artifact
        need.id = NEED_ID
        need.title = "Old Title"
        need.description = ""
        need.category = ""
        need.status = "draft"
        need.moscow_priority = None
        need.version = 1
        need.created_by_id = uuid.uuid4()

        ctx = _make_ctx(tenant_id=TENANT_ID)
        # REQ-159: AuthContext exposes user_id, not user.
        ctx.user_id = uuid.UUID("00000000-0000-0000-0000-000000000001")

        with patch(
            "application.stakeholder_need_service.StakeholderNeed.objects.select_related"
        ) as mock_select:
            mock_query = MagicMock()
            mock_query.get.return_value = need
            mock_select.return_value = mock_query

            # Call update WITHOUT change_reason (should succeed for optional preset)
            result = svc.update(
                ctx=ctx,
                need_id=NEED_ID,
                title="Updated Title",
                change_reason="",  # Empty, but preset is optional
            )

            assert result is not None


# ---------------------------------------------------------------------------
# Delete (change_reason IS checked when required)
# ---------------------------------------------------------------------------


class TestDeleteStakeholderNeed:
    """Delete enforces change_reason when required by preset policy."""

    def test_delete_without_change_reason_with_mandatory_preset_raises(self):
        """delete() raises when change_reason is required but not provided."""
        mock_policy_svc = MagicMock()
        mock_policy_svc.is_change_reason_required.return_value = True

        svc = StakeholderNeedService(preset_policy_service=mock_policy_svc)

        need = MagicMock()
        artifact = MagicMock()
        artifact.workspace_id = WS_ID
        need.artifact = artifact
        need.id = NEED_ID

        ctx = _make_ctx(tenant_id=TENANT_ID)

        with patch(
            "application.stakeholder_need_service.StakeholderNeed.objects.select_related"
        ) as mock_select:
            mock_query = MagicMock()
            mock_query.get.return_value = need
            mock_select.return_value = mock_query

            # Call delete with empty change_reason
            with pytest.raises(ValidationError, match="change_reason is required"):
                svc.delete(
                    ctx=ctx,
                    need_id=NEED_ID,
                    change_reason="",  # Empty — should trigger validation
                )

            # Verify the policy service was called with correct arguments
            mock_policy_svc.is_change_reason_required.assert_called_once_with(
                str(WS_ID)
            )

    def test_delete_with_change_reason_and_mandatory_preset_succeeds(self):
        """delete() succeeds when change_reason is provided and required."""
        mock_policy_svc = MagicMock()
        mock_policy_svc.is_change_reason_required.return_value = True

        svc = StakeholderNeedService(preset_policy_service=mock_policy_svc)

        need = MagicMock()
        artifact = MagicMock()
        artifact.workspace_id = WS_ID
        need.artifact = artifact
        need.id = NEED_ID

        ctx = _make_ctx(tenant_id=TENANT_ID)

        with patch(
            "application.stakeholder_need_service.StakeholderNeed.objects.select_related"
        ) as mock_select:
            mock_query = MagicMock()
            mock_query.get.return_value = need
            mock_select.return_value = mock_query

            # Call delete WITH change_reason
            # #1483: delete() now writes a delete AuditEntry, which needs an
            # active tenant context this mock-only test does not set.
            with (
                patch("workflow.services.outdate") as mock_outdate,
                patch.object(svc, "_audit"),
            ):
                svc.delete(
                    ctx=ctx,
                    need_id=NEED_ID,
                    change_reason="Duplicate entry",  # Provided — should succeed
                )

            mock_policy_svc.is_change_reason_required.assert_called_once_with(
                str(WS_ID)
            )
            mock_outdate.assert_called_once_with(
                item_id=need.id,
                item_type="StakeholderNeed",
                workspace_id=WS_ID,
                ctx=ctx,
                reason="deleted via needs.delete",
            )

    def test_delete_with_optional_preset_ignores_change_reason_policy(self):
        """delete() does not enforce change_reason when preset is optional."""
        mock_policy_svc = MagicMock()
        mock_policy_svc.is_change_reason_required.return_value = False

        svc = StakeholderNeedService(preset_policy_service=mock_policy_svc)

        need = MagicMock()
        artifact = MagicMock()
        artifact.workspace_id = WS_ID
        need.artifact = artifact
        need.id = NEED_ID

        ctx = _make_ctx(tenant_id=TENANT_ID)

        with patch(
            "application.stakeholder_need_service.StakeholderNeed.objects.select_related"
        ) as mock_select:
            mock_query = MagicMock()
            mock_query.get.return_value = need
            mock_select.return_value = mock_query

            # Call delete WITHOUT change_reason (should succeed for optional preset)
            with (
                patch("workflow.services.outdate") as mock_outdate,
                patch.object(svc, "_audit"),
            ):
                svc.delete(
                    ctx=ctx,
                    need_id=NEED_ID,
                    change_reason="",  # Empty, but preset is optional
                )

            mock_outdate.assert_called_once()


# ---------------------------------------------------------------------------
# Soft-delete (REQ-006)
# ---------------------------------------------------------------------------


class TestSoftDeleteStakeholderNeed:
    """REQ-006/Phase 0: Soft-delete path tests — delete() routes through
    workflow.services.outdate() instead of writing lifecycle_status directly."""

    def test_delete_calls_outdate_not_hard_delete(self):
        """delete() calls workflow.services.outdate() instead of hard-deleting."""
        svc = StakeholderNeedService(preset_policy_service=None)
        need = MagicMock()
        artifact = MagicMock()
        artifact.workspace_id = WS_ID
        need.artifact = artifact
        need.id = NEED_ID

        ctx = _make_ctx(tenant_id=TENANT_ID)

        with patch(
            "application.stakeholder_need_service.StakeholderNeed.objects.select_related"
        ) as mock_select:
            mock_query = MagicMock()
            mock_query.get.return_value = need
            mock_select.return_value = mock_query

            # #1483: patch the new delete AuditEntry write — it needs an
            # active tenant context this mock-only test does not set.
            with (
                patch("workflow.services.outdate") as mock_outdate,
                patch.object(svc, "_audit"),
            ):
                svc.delete(ctx=ctx, need_id=NEED_ID)

        mock_outdate.assert_called_once_with(
            item_id=need.id,
            item_type="StakeholderNeed",
            workspace_id=WS_ID,
            ctx=ctx,
            reason="deleted via needs.delete",
        )
        artifact.delete.assert_not_called()

    def test_delete_does_not_hard_delete_artifact(self):
        """delete() must NOT call artifact.delete() — audit trail must be preserved."""
        svc = StakeholderNeedService(preset_policy_service=None)
        need = MagicMock()
        artifact = MagicMock()
        artifact.workspace_id = WS_ID
        need.artifact = artifact
        need.id = NEED_ID

        ctx = _make_ctx(tenant_id=TENANT_ID)

        with patch(
            "application.stakeholder_need_service.StakeholderNeed.objects.select_related"
        ) as mock_select:
            mock_query = MagicMock()
            mock_query.get.return_value = need
            mock_select.return_value = mock_query

            with (
                patch("workflow.services.outdate"),
                patch.object(svc, "_audit"),
            ):
                svc.delete(ctx=ctx, need_id=NEED_ID)

        artifact.delete.assert_not_called()

    def test_list_by_workspace_excludes_deleted_by_default(self):
        """list_by_workspace() excludes outdated needs by default.

        Datenmodell-Konsolidierung Phase 1: the exclusion is now expressed as
        an ``id__in=state_reader.item_ids_in_state(...)`` subquery rather than
        a direct ``status="outdated"`` filter, so this only asserts that
        ``.exclude()`` was called once, not its exact kwargs (mirrors
        AdrService.list_adrs' equivalent test).
        """
        svc = StakeholderNeedService(preset_policy_service=None)
        ctx = _make_ctx(tenant_id=TENANT_ID)

        with patch(
            "application.stakeholder_need_service.StakeholderNeed.objects.select_related"
        ) as mock_select:
            mock_qs = MagicMock()
            mock_qs.filter.return_value = mock_qs
            # #1390: the queryset is ordered before it is materialised, so the
            # order_by() link sits between exclude() and list().
            mock_qs.exclude.return_value = mock_qs
            mock_qs.order_by.return_value = []
            mock_select.return_value = mock_qs

            result = svc.list_by_workspace(ctx=ctx, workspace_id=WS_ID)

        mock_qs.exclude.assert_called_once()
        # #1390: (created_at, id) — a deterministic order is required because
        # the ViewSet paginates this in-memory list.
        mock_qs.order_by.assert_called_once_with("created_at", "id")
        assert result == []

    def test_list_by_workspace_include_deleted_returns_all(self):
        """list_by_workspace(include_deleted=True) returns soft-deleted items too."""
        svc = StakeholderNeedService(preset_policy_service=None)
        ctx = _make_ctx(tenant_id=TENANT_ID)

        with patch(
            "application.stakeholder_need_service.StakeholderNeed.objects.select_related"
        ) as mock_select:
            mock_qs = MagicMock()
            mock_qs.filter.return_value = mock_qs
            mock_qs.order_by.return_value = []
            mock_select.return_value = mock_qs

            result = svc.list_by_workspace(ctx=ctx, workspace_id=WS_ID, include_deleted=True)

        mock_qs.exclude.assert_not_called()
        # #1390: ordering applies on this branch too.
        mock_qs.order_by.assert_called_once_with("created_at", "id")
        assert result == []


# ---------------------------------------------------------------------------
# Integration: delete() end-to-end via the real WorkflowEngine (Phase 0/Task 1)
# ---------------------------------------------------------------------------


@pytest.fixture
def need_tenant():
    from persistence.models import Tenant

    return Tenant.objects.create(name="need-outdate-tenant", slug="need-outdate-tenant")


@pytest.fixture
def need_user(need_tenant):
    from persistence.models import User

    return User.objects.create(
        username="need-outdate-user",
        email="need-outdate@example.com",
        tenant=need_tenant,
    )


@pytest.fixture
def need_workspace(need_tenant):
    from persistence.models import Workspace
    from persistence.tenancy import TenantContext

    TenantContext.set_tenant(need_tenant.id)
    try:
        return Workspace.objects.create(tenant=need_tenant, name="need-outdate-workspace")
    finally:
        TenantContext.clear_tenant()


@pytest.fixture
def need_ctx(need_user):
    from auth_tenancy.context import AuthContext

    return AuthContext(
        user_id=need_user.id,
        tenant_id=need_user.tenant.id,
        active_roles=("editor",),
        auth_method="test",
        api_key_id=None,
        tenant_name="need-outdate-tenant",
    )


@pytest.fixture
def need_with_workflow(need_ctx, need_workspace):
    """Create a default StakeholderNeed workflow + a persisted StakeholderNeed.

    Returns (need_id, workspace_id).
    """
    from persistence.tenancy import TenantContext
    from workflow.services import create_default_workflow

    TenantContext.set_tenant(need_workspace.tenant_id)
    try:
        create_default_workflow(
            workspace_id=need_workspace.id,
            preset="need_default",
            item_type="StakeholderNeed",
            tenant_id=need_workspace.tenant_id,
        )
    finally:
        TenantContext.clear_tenant()

    svc = StakeholderNeedService(preset_policy_service=None)
    need = svc.create(
        ctx=need_ctx,
        workspace_id=need_workspace.id,
        title="Outdate Target",
    )
    return need.id, need_workspace.id


class TestDeleteCallsRealOutdate:
    """Task 1 (Phase 1 prerequisite cleanup): delete() must transition the
    item to "outdated" via the real WorkflowEngine, not a direct field write."""

    def test_delete_calls_outdate_not_lifecycle_status(self, need_with_workflow, need_ctx):
        """Phase 4 (D-3): delete() still routes through the workflow engine's
        outdate(), which now flags the backing Artifact and leaves the
        workflow state alone."""
        from persistence.models import Artifact, StakeholderNeed
        from workflow.models import WorkflowItemState

        item_id, workspace_id = need_with_workflow
        svc = StakeholderNeedService(preset_policy_service=None)
        # #1483: delete() now writes a delete AuditEntry. Its tenant context is
        # not active here (the fixture clears it after provisioning), and this
        # test is about outdate(), so the audit write is mocked out.
        with patch.object(svc, "_audit"):
            svc.delete(ctx=need_ctx, need_id=item_id)

        artifact_id = StakeholderNeed.objects.values_list(
            "artifact_id", flat=True
        ).get(pk=item_id)
        assert Artifact.objects.get(pk=artifact_id).lifecycle_status == "outdated"
        item_state = WorkflowItemState.objects.get(
            item_id=item_id, item_type="StakeholderNeed"
        )
        assert item_state.current_state != "outdated"

    def test_deleted_need_excluded_from_default_list(self, need_with_workflow, need_ctx):
        item_id, workspace_id = need_with_workflow
        svc = StakeholderNeedService(preset_policy_service=None)

        # #1483: see test_delete_calls_outdate_not_lifecycle_status.
        with patch.object(svc, "_audit"):
            svc.delete(ctx=need_ctx, need_id=item_id)

        results = svc.list_by_workspace(ctx=need_ctx, workspace_id=workspace_id)
        assert item_id not in [n.id for n in results]

        results_incl = svc.list_by_workspace(
            ctx=need_ctx, workspace_id=workspace_id, include_deleted=True
        )
        assert item_id in [n.id for n in results_incl]


class TestListByWorkspaceSearchFilter:
    """Issue #267 (same root cause as RequirementService.list_requirements):
    GET /api/v1/needs/?search=<term> must filter on title/description/uid
    instead of being silently ignored."""

    def test_search_filters_by_title_case_insensitive(self, need_ctx, need_workspace):
        svc = StakeholderNeedService(preset_policy_service=None)
        matching = svc.create(
            ctx=need_ctx,
            workspace_id=need_workspace.id,
            title="Payment Gateway Need",
        )
        other = svc.create(
            ctx=need_ctx,
            workspace_id=need_workspace.id,
            title="Unrelated Need",
        )

        results = svc.list_by_workspace(
            ctx=need_ctx, workspace_id=need_workspace.id, search="payment gateway"
        )
        ids = {n.id for n in results}

        assert ids == {matching.id}
        assert other.id not in ids


# ---------------------------------------------------------------------------
# DomainEvent emission (regression: DomainEventOutbox.publish() misuse)
# ---------------------------------------------------------------------------


class TestStakeholderNeedEventEmission:
    """Regression tests for the DomainEventOutbox.publish() misuse.

    DomainEventOutbox is a Django ORM model (Transactional Outbox record), NOT
    a service — it has no publish() method. The service must emit events via the
    inherited ServiceBase._emit_event(self._make_event(...)) path (the same
    pattern used by RequirementService).

    Each test drives the REAL service method (create/update/delete). If the bug
    is reintroduced (a direct DomainEventOutbox.publish(...) call), the ORM model
    raises AttributeError and these tests fail.
    """

    def _emitted_event_types(self, mock_event_bus):
        """Return the list of event_type values passed to bus.publish()."""
        return [call.args[0].event_type for call in mock_event_bus.publish.call_args_list]

    def test_create_emits_stakeholder_need_created_event(self, mock_event_bus):
        """create() emits a StakeholderNeedCreated event via the event bus."""
        svc = StakeholderNeedService(preset_policy_service=None)

        workspace = MagicMock()
        workspace.id = WS_ID
        workspace.tenant_id = TENANT_ID

        with (
            patch(
                "application.stakeholder_need_service.Workspace.objects.get",
                return_value=workspace,
            ),
            patch(
                "application.stakeholder_need_service.Artifact.objects.create"
            ) as mock_artifact_create,
            patch(
                "application.stakeholder_need_service.StakeholderNeed.objects.create"
            ) as mock_need_create,
        ):
            artifact = MagicMock()
            artifact.workspace_id = WS_ID
            mock_artifact_create.return_value = artifact

            need = MagicMock()
            need.id = NEED_ID
            need.title = "Test Need"
            need.artifact = artifact
            need.version = 1
            mock_need_create.return_value = need

            ctx = _make_ctx(tenant_id=TENANT_ID)

            # Must not raise AttributeError (the DomainEventOutbox bug).
            svc.create(
                ctx=ctx,
                workspace_id=WS_ID,
                title="Test Need",
                description="A test stakeholder need",
            )

        mock_event_bus.publish.assert_called_once()
        assert self._emitted_event_types(mock_event_bus) == ["StakeholderNeedCreated"]

    def test_update_emits_stakeholder_need_updated_event(self, mock_event_bus):
        """update() emits a StakeholderNeedUpdated event when fields change."""
        svc = StakeholderNeedService(preset_policy_service=None)

        need = MagicMock()
        artifact = MagicMock()
        artifact.workspace_id = WS_ID
        artifact.id = uuid.uuid4()
        need.artifact = artifact
        need.id = NEED_ID
        need.title = "Old Title"
        need.description = ""
        need.category = ""
        need.status = "draft"
        need.moscow_priority = None
        need.version = 1

        ctx = _make_ctx(tenant_id=TENANT_ID)
        # REQ-159: AuthContext exposes user_id, not user.
        ctx.user_id = uuid.UUID("00000000-0000-0000-0000-000000000001")

        with patch(
            "application.stakeholder_need_service.StakeholderNeed.objects.select_related"
        ) as mock_select:
            mock_query = MagicMock()
            mock_query.get.return_value = need
            mock_select.return_value = mock_query

            # Must not raise AttributeError (the DomainEventOutbox bug).
            svc.update(ctx=ctx, need_id=NEED_ID, title="New Title")

        mock_event_bus.publish.assert_called_once()
        assert self._emitted_event_types(mock_event_bus) == ["StakeholderNeedUpdated"]

    def test_update_without_changes_emits_no_event(self, mock_event_bus):
        """update() with no field changes emits no event."""
        svc = StakeholderNeedService(preset_policy_service=None)

        need = MagicMock()
        artifact = MagicMock()
        artifact.workspace_id = WS_ID
        need.artifact = artifact
        need.id = NEED_ID
        need.version = 1

        ctx = _make_ctx(tenant_id=TENANT_ID)
        # REQ-159: AuthContext exposes user_id, not user.
        ctx.user_id = uuid.UUID("00000000-0000-0000-0000-000000000001")

        with patch(
            "application.stakeholder_need_service.StakeholderNeed.objects.select_related"
        ) as mock_select:
            mock_query = MagicMock()
            mock_query.get.return_value = need
            mock_select.return_value = mock_query

            svc.update(ctx=ctx, need_id=NEED_ID)  # no fields provided

        mock_event_bus.publish.assert_not_called()

    def test_delete_emits_stakeholder_need_deleted_event(self, mock_event_bus):
        """delete() emits a StakeholderNeedDeleted event via the event bus (soft-delete, REQ-006)."""
        svc = StakeholderNeedService(preset_policy_service=None)

        need = MagicMock()
        artifact = MagicMock()
        artifact.workspace_id = WS_ID
        need.artifact = artifact
        need.id = NEED_ID

        ctx = _make_ctx(tenant_id=TENANT_ID)

        with patch(
            "application.stakeholder_need_service.StakeholderNeed.objects.select_related"
        ) as mock_select:
            mock_query = MagicMock()
            mock_query.get.return_value = need
            mock_select.return_value = mock_query

            # Must not raise AttributeError (the DomainEventOutbox bug).
            with (
                patch("workflow.services.outdate"),
                patch.object(svc, "_audit"),
            ):
                svc.delete(ctx=ctx, need_id=NEED_ID)

        mock_event_bus.publish.assert_called_once()
        assert self._emitted_event_types(mock_event_bus) == ["StakeholderNeedDeleted"]
