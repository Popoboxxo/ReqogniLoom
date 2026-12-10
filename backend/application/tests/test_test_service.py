"""
Tests for COMP-AS-004 TestService.

leaf_id : COMP-AS-004
req_id  : REQ-L2-AS-005 (TestCase CRUD), REQ-L2-AS-025 (Coverage)

Coverage:
  - create_test_case: success, viewer denied, invalid test_type, tenant/workspace
                      not found, audit and event emission
  - update_test_case: success, not found
  - update_test_status: valid status accepted, invalid status raises ValidationError
  - delete_test_case: success, trace links preserved (GH-484), not found
  - get_test_case / list_test_cases: delegation
  - VALID_TEST_TYPES / VALID_EXECUTION_STATUSES constants
  - Tenant isolation: _set_tenant_context called
"""
from __future__ import annotations

import uuid
from unittest.mock import MagicMock, patch

import pytest

from application.base import NotFoundError, PermissionDeniedError, ValidationError
from application.test_service import (
    DEFAULT_TEST_TYPE,
    EXECUTION_STATUS_FIELD,
    VALID_EXECUTION_STATUSES,
    VALID_TEST_TYPES,
    TestService,
    normalize_test_type,
    read_execution_status,
    strip_legacy_execution_status,
)
from auth_tenancy.context import AuthContext
from persistence.models import TestCase

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_ctx(*, roles=("editor",), tenant_id=None, user_id=None):
    ctx = MagicMock()
    ctx.active_roles = roles
    ctx.tenant_id = tenant_id or uuid.uuid4()
    ctx.user_id = user_id or uuid.uuid4()
    ctx.has_role = lambda role: role in roles
    return ctx


WS_ID = uuid.uuid4()
TC_ID = uuid.uuid4()
TENANT_ID = uuid.uuid4()


def _make_test_case(**kwargs):
    """Return a MagicMock shaped like a TestCase ORM instance."""
    tc = MagicMock()
    tc.id = kwargs.get("id", TC_ID)
    tc.title = kwargs.get("title", "Test Login Flow")
    tc.description = kwargs.get("description", "")
    tc.steps = kwargs.get("steps", [])
    artifact = MagicMock()
    artifact.id = uuid.uuid4()
    artifact.workspace_id = kwargs.get("workspace_id", WS_ID)
    artifact.custom_fields = dict(kwargs.get("custom_fields", {}))
    tc.artifact = artifact
    tc.artifact_id = artifact.id
    return tc


# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------


class TestConstants:
    """REQ-L2-AS-005: valid type/status sets."""

    def test_valid_test_types_is_the_canonical_vocabulary(self):
        """#816: one vocabulary — the lowercase ``TestCaseType`` values.

        The historical Title-case set ("Unit", "Integration", "System",
        "Acceptance") was the second, competing representation; it is accepted
        on input as an alias, but the constant no longer advertises it (and
        "Acceptance" has no ``TestCaseType`` counterpart at all).
        """
        assert VALID_TEST_TYPES == {
            "system",
            "integration",
            "unit",
            "inspection",
            "analysis",
            "demonstration",
        }

    def test_valid_execution_statuses_contains_expected(self):
        """VALID_EXECUTION_STATUSES contains Passed, Failed, Not Run."""
        assert {"Passed", "Failed", "Not Run"}.issubset(VALID_EXECUTION_STATUSES)


class TestNormalizeTestType:
    """#816: the canonical test-type read/write contract."""

    def test_none_stays_none(self):
        """NULL is the documented "type not derivable" value."""
        assert normalize_test_type(None) is None

    def test_canonical_value_is_returned_unchanged(self):
        assert normalize_test_type("unit") == "unit"

    def test_legacy_title_case_alias_is_folded_onto_canonical(self):
        """The deprecated vocabulary differs only in case."""
        assert normalize_test_type("Unit") == "unit"
        assert normalize_test_type(" System ") == "system"

    def test_retired_acceptance_value_is_rejected(self):
        """``Acceptance`` never existed in ``TestCaseType`` — no silent drop."""
        with pytest.raises(ValidationError, match="Invalid test_type"):
            normalize_test_type("Acceptance")

    def test_unknown_value_is_rejected_without_leaking_internals(self):
        with pytest.raises(ValidationError, match="Invalid test_type"):
            normalize_test_type("BogusType")


# ---------------------------------------------------------------------------
# create_test_case
# ---------------------------------------------------------------------------


@pytest.mark.django_db
class TestCreateTestCase:
    """REQ-L2-AS-005."""

    def test_viewer_cannot_create(self):
        """PermissionDeniedError for viewer context."""
        svc = TestService()
        ctx = _make_ctx(roles=("viewer",))

        with patch("application.test_service.ServiceBase._set_tenant_context"):
            with pytest.raises(PermissionDeniedError):
                svc.create_test_case(workspace_id=WS_ID, title="T", ctx=ctx)

    def test_invalid_test_type_raises_validation_error(self):
        """ValidationError when test_type is not in VALID_TEST_TYPES."""
        svc = TestService()
        ctx = _make_ctx()

        with (
            patch("application.test_service.ServiceBase._set_tenant_context"),
            patch(
                "application.test_service.ServiceBase._assert_write_permission"
            ),
        ):
            with pytest.raises(ValidationError, match="Invalid test_type"):
                svc.create_test_case(
                    workspace_id=WS_ID, title="T", ctx=ctx, test_type="BogusType"
                )

    def test_tenant_not_found_raises(self):
        """NotFoundError when tenant does not exist."""
        svc = TestService()
        ctx = _make_ctx()

        with (
            patch("application.test_service.ServiceBase._set_tenant_context"),
            patch(
                "application.test_service.ServiceBase._assert_write_permission"
            ),
            patch(
                "application.test_service.Tenant",
                **{"objects.filter.return_value.first.return_value": None},
            ),
        ):
            with pytest.raises(NotFoundError, match="Tenant"):
                svc.create_test_case(workspace_id=WS_ID, title="T", ctx=ctx)

    def test_workspace_not_found_raises(self):
        """NotFoundError when workspace does not exist."""
        svc = TestService()
        ctx = _make_ctx()

        with (
            patch("application.test_service.ServiceBase._set_tenant_context"),
            patch(
                "application.test_service.ServiceBase._assert_write_permission"
            ),
            patch(
                "application.test_service.Tenant",
                **{"objects.filter.return_value.first.return_value": MagicMock()},
            ),
            patch(
                "application.test_service.Workspace",
                **{"objects.filter.return_value.first.return_value": None},
            ),
        ):
            with pytest.raises(NotFoundError, match="Workspace"):
                svc.create_test_case(workspace_id=WS_ID, title="T", ctx=ctx)

    def test_create_success_returns_test_case(self):
        """create_test_case returns the ORM TestCase instance."""
        svc = TestService()
        ctx = _make_ctx()
        mock_tc = _make_test_case()
        mock_artifact = MagicMock()

        with (
            patch("application.test_service.ServiceBase._set_tenant_context"),
            patch(
                "application.test_service.ServiceBase._assert_write_permission"
            ),
            patch(
                "application.test_service.Tenant",
                **{"objects.filter.return_value.first.return_value": MagicMock()},
            ),
            patch(
                "application.test_service.Workspace",
                **{"objects.filter.return_value.first.return_value": MagicMock()},
            ),
            patch(
                "application.test_service.Artifact.objects.create",
                return_value=mock_artifact,
            ),
            patch(
                "application.test_service.TestCase.objects.create",
                return_value=mock_tc,
            ),
            patch.object(svc, "_audit"),
            patch.object(svc, "_emit_event"),
        ):
            result = svc.create_test_case(
                workspace_id=WS_ID, title="T", ctx=ctx, test_type="Integration"
            )

        assert result is mock_tc

    def test_audit_called_on_create(self):
        """_audit invoked with operation='create', entity_type='TestCase'."""
        svc = TestService()
        ctx = _make_ctx()
        mock_tc = _make_test_case()
        mock_artifact = MagicMock()

        with (
            patch("application.test_service.ServiceBase._set_tenant_context"),
            patch(
                "application.test_service.ServiceBase._assert_write_permission"
            ),
            patch(
                "application.test_service.Tenant",
                **{"objects.filter.return_value.first.return_value": MagicMock()},
            ),
            patch(
                "application.test_service.Workspace",
                **{"objects.filter.return_value.first.return_value": MagicMock()},
            ),
            patch(
                "application.test_service.Artifact.objects.create",
                return_value=mock_artifact,
            ),
            patch(
                "application.test_service.TestCase.objects.create",
                return_value=mock_tc,
            ),
            patch.object(svc, "_audit") as mock_audit,
            patch.object(svc, "_emit_event"),
        ):
            svc.create_test_case(workspace_id=WS_ID, title="T", ctx=ctx)

        mock_audit.assert_called_once()
        kw = mock_audit.call_args.kwargs
        assert kw["operation"] == "create"
        assert kw["entity_type"] == "TestCase"

    def test_create_strips_legacy_marker_and_migrates_status_to_custom_fields(self):
        """#1975 follow-up: create never persists the text carrier."""
        from persistence.models import TestCase as TestCaseModel
        from persistence.tenancy import TenantContext

        _tenant, workspace, ctx = _real_setup("ts-create-legacy-marker")
        tc = TestService().create_test_case(
            workspace_id=workspace.id,
            title="TC-legacy-create",
            ctx=ctx,
            description="[execution_status:Passed] original body",
        )

        assert tc.description == "original body"
        assert tc.artifact.custom_fields[EXECUTION_STATUS_FIELD] == "Passed"

        TenantContext.set_tenant(ctx.tenant_id)
        try:
            stored = TestCaseModel.objects.select_related("artifact").get(id=tc.id)
            assert stored.description == "original body"
            assert "[execution_status:" not in stored.description
            assert stored.artifact.custom_fields[EXECUTION_STATUS_FIELD] == "Passed"
            assert read_execution_status(stored) == "Passed"
        finally:
            TenantContext.clear_tenant()

    def test_create_explicit_status_in_custom_fields_wins_over_legacy_marker(self):
        """#1975 follow-up: an explicit carrier wins over a stray marker."""
        from persistence.models import TestCase as TestCaseModel
        from persistence.tenancy import TenantContext

        _tenant, workspace, ctx = _real_setup("ts-create-status-precedence")
        tc = TestService().create_test_case(
            workspace_id=workspace.id,
            title="TC-precedence",
            ctx=ctx,
            description="[execution_status:Passed] original body",
            custom_fields={EXECUTION_STATUS_FIELD: "Failed"},
        )

        assert tc.description == "original body"
        assert tc.artifact.custom_fields[EXECUTION_STATUS_FIELD] == "Failed"
        TenantContext.set_tenant(ctx.tenant_id)
        try:
            assert read_execution_status(
                TestCaseModel.objects.select_related("artifact").get(id=tc.id)
            ) == "Failed"
        finally:
            TenantContext.clear_tenant()


# ---------------------------------------------------------------------------
# #816 / #953 — one canonical test_type representation, end to end
# ---------------------------------------------------------------------------


def _real_setup(name: str):
    """Tenant + workspace + AuthContext for a real-DB TestService round-trip."""
    from persistence.models import Tenant, User
    from persistence.models import Workspace as PersistenceWorkspace

    tenant = Tenant.objects.create(name=name, slug=name)
    user = User.objects.create(
        username=f"{name}-user", email=f"{name}@example.com", tenant=tenant
    )
    from persistence.tenancy import TenantContext

    TenantContext.set_tenant(tenant.id)
    try:
        workspace = PersistenceWorkspace.objects.create(
            tenant=tenant, name=f"{name}-ws"
        )
    finally:
        TenantContext.clear_tenant()

    ctx = AuthContext(
        user_id=user.id,
        tenant_id=tenant.id,
        active_roles=("editor", "approver", "admin"),
        auth_method="test",
        api_key_id=None,
        tenant_name=name,
    )
    return tenant, workspace, ctx


@pytest.mark.django_db
class TestCanonicalTestTypeContract:
    """#816/#953: ``TestCase.test_type`` is the single representation.
    ``Artifact.artifact_type`` stays the plain ``"TestCase"``; the write and
    read paths share one vocabulary (canonical lowercase, legacy Title-case
    accepted as an alias on input only).
    """

    def test_create_applies_the_documented_default_without_a_test_type(self):
        """#953: an untyped create gets the documented default, not NULL."""
        _tenant, workspace, ctx = _real_setup("ts-default-unit")
        tc = TestService().create_test_case(
            workspace_id=workspace.id, title="TC-default", ctx=ctx
        )

        assert tc.test_type == DEFAULT_TEST_TYPE == "unit"
        assert tc.artifact.artifact_type == "TestCase", (
            "the redundant 'TestCase:<Type>' artifact_type tag is gone (#816)"
        )

    def test_create_accepts_the_legacy_title_case_alias(self):
        """The deprecated vocabulary is folded onto the canonical column."""
        _tenant, workspace, ctx = _real_setup("ts-legacy-alias")
        tc = TestService().create_test_case(
            workspace_id=workspace.id, title="TC-alias", ctx=ctx, test_type="System"
        )

        assert tc.test_type == "system"

    def test_create_honours_an_explicit_canonical_value(self):
        _tenant, workspace, ctx = _real_setup("ts-explicit-canonical")
        tc = TestService().create_test_case(
            workspace_id=workspace.id,
            title="TC-explicit",
            ctx=ctx,
            test_type_value="integration",
        )

        assert tc.test_type == "integration"

    def test_explicit_none_alias_leaves_the_column_untyped(self):
        """The REST create contract: an explicit ``None`` means "unspecified"."""
        _tenant, workspace, ctx = _real_setup("ts-explicit-none")
        tc = TestService().create_test_case(
            workspace_id=workspace.id,
            title="TC-null",
            ctx=ctx,
            test_type_value=None,
        )

        assert tc.test_type is None

    def test_list_filters_the_canonical_column_with_either_vocabulary(self):
        """Querying looks at the column, not at a derived artifact_type tag."""
        _tenant, workspace, ctx = _real_setup("ts-list-filter")
        svc = TestService()
        svc.create_test_case(
            workspace_id=workspace.id, title="unit-one", ctx=ctx, test_type="Unit"
        )
        svc.create_test_case(
            workspace_id=workspace.id, title="system-one", ctx=ctx, test_type="system"
        )

        unit = [tc.title for tc in svc.list_test_cases(workspace.id, ctx, test_type="Unit")]
        system = [
            tc.title for tc in svc.list_test_cases(workspace.id, ctx, test_type="system")
        ]

        assert unit == ["unit-one"]
        assert system == ["system-one"]

    def test_update_normalises_the_legacy_vocabulary(self):
        from persistence.tenancy import TenantContext

        _tenant, workspace, ctx = _real_setup("ts-update-normalise")
        svc = TestService()
        tc = svc.create_test_case(
            workspace_id=workspace.id, title="TC-update", ctx=ctx
        )

        TenantContext.set_tenant(ctx.tenant_id)
        try:
            svc.update_test_case(tc.id, ctx, test_type="Integration")
        finally:
            TenantContext.clear_tenant()

        TenantContext.set_tenant(ctx.tenant_id)
        try:
            stored = TestCase.objects.get(id=tc.id).test_type
        finally:
            TenantContext.clear_tenant()
        assert stored == "integration"

    def test_update_rejects_an_unknown_test_type(self):
        from persistence.tenancy import TenantContext

        _tenant, workspace, ctx = _real_setup("ts-update-invalid")
        svc = TestService()
        tc = svc.create_test_case(
            workspace_id=workspace.id, title="TC-bogus", ctx=ctx
        )

        TenantContext.set_tenant(ctx.tenant_id)
        try:
            with pytest.raises(ValidationError, match="Invalid test_type"):
                svc.update_test_case(tc.id, ctx, test_type="BogusType")
        finally:
            TenantContext.clear_tenant()


# ---------------------------------------------------------------------------
# update_test_case
# ---------------------------------------------------------------------------


@pytest.mark.django_db
class TestUpdateTestCase:
    """REQ-L2-AS-005."""

    def test_not_found_raises(self):
        """NotFoundError when test case does not exist."""
        svc = TestService()
        ctx = _make_ctx()

        with (
            patch("application.test_service.ServiceBase._set_tenant_context"),
            patch(
                "application.test_service.ServiceBase._assert_write_permission"
            ),
            patch(
                "application.test_service.TestCase.objects.select_related",
                return_value=MagicMock(
                    filter=MagicMock(
                        return_value=MagicMock(first=MagicMock(return_value=None))
                    )
                ),
            ),
        ):
            with pytest.raises(NotFoundError, match="TestCase"):
                svc.update_test_case(test_case_id=TC_ID, ctx=ctx)

    def test_update_title_success(self):
        """update_test_case changes title and saves."""
        svc = TestService()
        ctx = _make_ctx()
        mock_tc = _make_test_case()

        with (
            patch("application.test_service.ServiceBase._set_tenant_context"),
            patch(
                "application.test_service.ServiceBase._assert_write_permission"
            ),
            patch(
                "application.test_service.TestCase.objects.select_related",
                return_value=MagicMock(
                    filter=MagicMock(
                        return_value=MagicMock(
                            first=MagicMock(return_value=mock_tc)
                        )
                    )
                ),
            ),
            # #269 finding 5 / REQ-L3-PL001-002 added an atomic version bump
            # via TestCase.objects.filter(...).update(...) — a second, real
            # query path that select_related() above does not cover. Mirrors
            # the equivalent patch in test_requirement_service.py.
            patch("application.test_service.TestCase.objects.filter"),
            # #2351: update_test_case reports the current links; the mocked
            # row has none.
            patch.object(svc, "_verifies_requirement_ids", return_value=[]),
            patch.object(svc, "_audit"),
            patch.object(svc, "_emit_event"),
        ):
            result = svc.update_test_case(
                test_case_id=TC_ID, ctx=ctx, title="New Title"
            )

        assert mock_tc.title == "New Title"
        mock_tc.save.assert_called_once()
        assert result is mock_tc


# ---------------------------------------------------------------------------
# update_test_status
# ---------------------------------------------------------------------------


@pytest.mark.django_db
class TestUpdateTestStatus:
    """REQ-L2-AS-005: execution_status validation."""

    def test_invalid_status_raises_validation_error(self):
        """ValidationError when execution_status is not in VALID_EXECUTION_STATUSES."""
        svc = TestService()
        ctx = _make_ctx()

        with (
            patch("application.test_service.ServiceBase._set_tenant_context"),
            patch(
                "application.test_service.ServiceBase._assert_write_permission"
            ),
        ):
            with pytest.raises(ValidationError, match="Invalid execution_status"):
                svc.update_test_status(
                    test_case_id=TC_ID, execution_status="Pending", ctx=ctx
                )

    def test_valid_status_passed_accepted(self):
        """update_test_status accepts 'Passed' and saves with tag in description."""
        svc = TestService()
        ctx = _make_ctx()
        mock_tc = _make_test_case(description="original desc")

        with (
            patch("application.test_service.ServiceBase._set_tenant_context"),
            patch(
                "application.test_service.ServiceBase._assert_write_permission"
            ),
            patch(
                "application.test_service.TestCase.objects.select_related",
                return_value=MagicMock(
                    filter=MagicMock(
                        return_value=MagicMock(
                            first=MagicMock(return_value=mock_tc)
                        )
                    )
                ),
            ),
            # #1975: a status write now bumps version and appends a revision.
            patch("application.test_service.TestCase.objects.filter"),
            patch("application.test_service.ArtifactVersionService"),
            patch.object(svc, "_audit"),
        ):
            svc.update_test_status(
                test_case_id=TC_ID, execution_status="Passed", ctx=ctx
            )

        # #1975: status is state in the real carrier, never description text.
        assert mock_tc.artifact.custom_fields[EXECUTION_STATUS_FIELD] == "Passed"
        assert "[execution_status:" not in mock_tc.description
        mock_tc.artifact.save.assert_called_once()

    def test_valid_status_failed_accepted(self):
        """update_test_status accepts 'Failed'."""
        svc = TestService()
        ctx = _make_ctx()
        mock_tc = _make_test_case()

        with (
            patch("application.test_service.ServiceBase._set_tenant_context"),
            patch(
                "application.test_service.ServiceBase._assert_write_permission"
            ),
            patch(
                "application.test_service.TestCase.objects.select_related",
                return_value=MagicMock(
                    filter=MagicMock(
                        return_value=MagicMock(
                            first=MagicMock(return_value=mock_tc)
                        )
                    )
                ),
            ),
            patch("application.test_service.TestCase.objects.filter"),
            patch("application.test_service.ArtifactVersionService"),
            patch.object(svc, "_audit"),
        ):
            svc.update_test_status(
                test_case_id=TC_ID, execution_status="Failed", ctx=ctx
            )

        assert mock_tc.artifact.custom_fields[EXECUTION_STATUS_FIELD] == "Failed"
        assert "[execution_status:" not in mock_tc.description

    def test_not_found_raises(self):
        """NotFoundError when test case is absent during status update."""
        svc = TestService()
        ctx = _make_ctx()

        with (
            patch("application.test_service.ServiceBase._set_tenant_context"),
            patch(
                "application.test_service.ServiceBase._assert_write_permission"
            ),
            patch(
                "application.test_service.TestCase.objects.select_related",
                return_value=MagicMock(
                    filter=MagicMock(
                        return_value=MagicMock(first=MagicMock(return_value=None))
                    )
                ),
            ),
        ):
            with pytest.raises(NotFoundError, match="TestCase"):
                svc.update_test_status(
                    test_case_id=TC_ID, execution_status="Passed", ctx=ctx
                )

    def test_legacy_description_marker_is_stripped_on_status_write(self):
        """#1975: an old text carrier is migrated, not duplicated."""
        svc = TestService()
        ctx = _make_ctx()
        mock_tc = _make_test_case(
            description="[execution_status:Failed] keep this text"
        )

        with (
            patch("application.test_service.ServiceBase._set_tenant_context"),
            patch("application.test_service.ServiceBase._assert_write_permission"),
            patch(
                "application.test_service.TestCase.objects.select_related",
                return_value=MagicMock(
                    filter=MagicMock(
                        return_value=MagicMock(first=MagicMock(return_value=mock_tc))
                    )
                ),
            ),
            patch("application.test_service.TestCase.objects.filter"),
            patch("application.test_service.ArtifactVersionService"),
            patch.object(svc, "_audit"),
        ):
            svc.update_test_status(
                test_case_id=TC_ID, execution_status="Passed", ctx=ctx
            )

        assert mock_tc.description == "keep this text"
        assert mock_tc.artifact.custom_fields[EXECUTION_STATUS_FIELD] == "Passed"
        mock_tc.save.assert_called_once()

    def test_status_write_bumps_version_and_records_revision(self):
        """#1975: status is a content change — revision + version bump."""
        from persistence.tenancy import TenantContext

        _tenant, workspace, ctx = _real_setup("ts-status-version")
        svc = TestService()
        tc = svc.create_test_case(
            workspace_id=workspace.id, title="Status version", ctx=ctx
        )
        assert tc.version == 1

        TenantContext.set_tenant(ctx.tenant_id)
        try:
            updated = svc.update_test_status(
                test_case_id=tc.id, execution_status="Passed", ctx=ctx
            )
        finally:
            TenantContext.clear_tenant()

        assert updated.version == 2
        from persistence.models import ArtifactVersion, TestCase as TestCaseModel

        TenantContext.set_tenant(ctx.tenant_id)
        try:
            stored = TestCaseModel.objects.get(id=tc.id)
            assert stored.artifact.custom_fields[EXECUTION_STATUS_FIELD] == "Passed"
            assert "[execution_status:" not in stored.description
            assert ArtifactVersion.objects.filter(artifact_id=tc.artifact_id).count() == 2
        finally:
            TenantContext.clear_tenant()

    def test_read_helpers_handle_real_carrier_and_legacy_fallback(self):
        """#1975: read exposes the real carrier and never the marker text."""
        tc = _make_test_case(description="[execution_status:Failed] legacy body")
        # No real carrier yet: the legacy tag is recognised, but stripped.
        assert read_execution_status(tc) == "Failed"
        assert strip_legacy_execution_status(tc.description) == "legacy body"

        tc.artifact.custom_fields = {EXECUTION_STATUS_FIELD: "Passed"}
        assert read_execution_status(tc) == "Passed"
        assert strip_legacy_execution_status(tc.description) == "legacy body"
        assert strip_legacy_execution_status(None) == ""


# ---------------------------------------------------------------------------
# delete_test_case
# ---------------------------------------------------------------------------


@pytest.mark.django_db
class TestDeleteTestCase:
    """REQ-L2-AS-005."""

    def test_delete_not_found_raises(self):
        """NotFoundError when test case to delete does not exist."""
        svc = TestService()
        ctx = _make_ctx()

        with (
            patch("application.test_service.ServiceBase._set_tenant_context"),
            patch(
                "application.test_service.ServiceBase._assert_write_permission"
            ),
            patch(
                "application.test_service.TestCase.objects.select_related",
                return_value=MagicMock(
                    filter=MagicMock(
                        return_value=MagicMock(first=MagicMock(return_value=None))
                    )
                ),
            ),
        ):
            with pytest.raises(NotFoundError, match="TestCase"):
                svc.delete_test_case(test_case_id=TC_ID, ctx=ctx)

    def test_delete_does_not_cascade_trace_links_and_calls_outdate_not_hard_delete(
        self,
    ):
        """GH-484: cascade_delete_trace_links is NOT called anymore — the
        soft-delete only routes through workflow.services.outdate() instead
        of test_case.delete() (REQ-006/Phase 0), and TraceLinks survive so
        reactivate() (GH-443) restores them."""
        svc = TestService()
        ctx = _make_ctx()
        mock_tc = _make_test_case()

        with (
            patch("application.test_service.ServiceBase._set_tenant_context"),
            patch(
                "application.test_service.ServiceBase._assert_write_permission"
            ),
            patch(
                "application.test_service.TestCase.objects.select_related",
                return_value=MagicMock(
                    filter=MagicMock(
                        return_value=MagicMock(
                            first=MagicMock(return_value=mock_tc)
                        )
                    )
                ),
            ),
            patch.object(
                svc._trace_link_service, "cascade_delete_trace_links"
            ) as mock_cascade,
            patch.object(svc, "_audit"),
            patch.object(svc, "_emit_event"),
            patch("workflow.services.outdate") as mock_outdate,
        ):
            svc.delete_test_case(test_case_id=TC_ID, ctx=ctx)

        mock_cascade.assert_not_called()
        mock_outdate.assert_called_once_with(
            item_id=mock_tc.id,
            item_type="TestCase",
            workspace_id=mock_tc.artifact.workspace_id,
            ctx=ctx,
            reason="deleted via test.delete",
        )
        mock_tc.delete.assert_not_called()


# ---------------------------------------------------------------------------
# get_test_case / list_test_cases
# ---------------------------------------------------------------------------


class TestGetTestCase:
    def test_get_returns_test_case(self):
        """get_test_case returns the ORM instance."""
        svc = TestService()
        ctx = _make_ctx()
        mock_tc = _make_test_case()

        with (
            patch("application.test_service.ServiceBase._set_tenant_context"),
            # #2351: get_test_case annotates the queryset; keep the mocked
            # chain shape by making the annotation a pass-through.
            patch(
                "application.test_service._with_linked_requirement_ids",
                side_effect=lambda qs: qs,
            ),
            patch(
                "application.test_service.TestCase.objects.select_related",
                return_value=MagicMock(
                    filter=MagicMock(
                        return_value=MagicMock(
                            first=MagicMock(return_value=mock_tc)
                        )
                    )
                ),
            ),
        ):
            result = svc.get_test_case(TC_ID, ctx)

        assert result is mock_tc

    def test_get_not_found_raises(self):
        """NotFoundError when test case is absent."""
        svc = TestService()
        ctx = _make_ctx()

        with (
            patch("application.test_service.ServiceBase._set_tenant_context"),
            # #2351: annotation pass-through (see test_get_returns_test_case).
            patch(
                "application.test_service._with_linked_requirement_ids",
                side_effect=lambda qs: qs,
            ),
            patch(
                "application.test_service.TestCase.objects.select_related",
                return_value=MagicMock(
                    filter=MagicMock(
                        return_value=MagicMock(first=MagicMock(return_value=None))
                    )
                ),
            ),
        ):
            with pytest.raises(NotFoundError):
                svc.get_test_case(TC_ID, ctx)

    def test_list_returns_all(self):
        """list_test_cases returns all test cases for the workspace."""
        svc = TestService()
        ctx = _make_ctx()
        mock_list = [_make_test_case(), _make_test_case()]
        mock_filtered_qs = MagicMock()
        mock_filtered_qs.exclude.return_value = mock_filtered_qs
        # #1390: the list queryset is explicitly ordered before it reaches the
        # paginator, so the mocked chain has to keep returning itself.
        mock_filtered_qs.order_by.return_value = mock_list

        with (
            patch("application.test_service.ServiceBase._set_tenant_context"),
            # #2351: annotation pass-through (see test_get_returns_test_case).
            patch(
                "application.test_service._with_linked_requirement_ids",
                side_effect=lambda qs: qs,
            ),
            patch(
                "application.test_service.TestCase.objects.select_related",
                return_value=MagicMock(
                    filter=MagicMock(return_value=mock_filtered_qs)
                ),
            ),
        ):
            result = svc.list_test_cases(WS_ID, ctx)

        assert result == mock_list


# ---------------------------------------------------------------------------
# Tenant isolation
# ---------------------------------------------------------------------------


class TestTenantIsolation:
    """REQ-L2-AS-022."""

    def test_set_tenant_context_called_on_get(self):
        """_set_tenant_context is called before every ORM access."""
        svc = TestService()
        ctx = _make_ctx(tenant_id=uuid.uuid4())
        mock_tc = _make_test_case()

        with (
            patch(
                "application.test_service.ServiceBase._set_tenant_context"
            ) as mock_stc,
            # #2351: annotation pass-through (see test_get_returns_test_case).
            patch(
                "application.test_service._with_linked_requirement_ids",
                side_effect=lambda qs: qs,
            ),
            patch(
                "application.test_service.TestCase.objects.select_related",
                return_value=MagicMock(
                    filter=MagicMock(
                        return_value=MagicMock(
                            first=MagicMock(return_value=mock_tc)
                        )
                    )
                ),
            ),
        ):
            svc.get_test_case(TC_ID, ctx)

        mock_stc.assert_called_once_with(ctx)


# ---------------------------------------------------------------------------
# Regression (Issue #267, same root cause as RequirementService.list_requirements):
# GET /api/v1/test-cases/?search=<term> must filter on title/description/uid
# instead of being silently ignored.
# ---------------------------------------------------------------------------


@pytest.fixture
def tc_search_tenant():
    from persistence.models import Tenant

    return Tenant.objects.create(name="tc-search-tenant", slug="tc-search-tenant")


@pytest.fixture
def tc_search_user(tc_search_tenant):
    from persistence.models import User

    return User.objects.create(
        username="tc-search-user",
        email="tc-search@example.com",
        tenant=tc_search_tenant,
    )


@pytest.fixture
def tc_search_workspace(tc_search_tenant):
    from persistence.models import Workspace
    from persistence.tenancy import TenantContext

    TenantContext.set_tenant(tc_search_tenant.id)
    try:
        return Workspace.objects.create(
            tenant=tc_search_tenant, name="tc-search-workspace"
        )
    finally:
        TenantContext.clear_tenant()


@pytest.fixture
def tc_search_ctx(tc_search_user):
    from auth_tenancy.context import AuthContext

    return AuthContext(
        user_id=tc_search_user.id,
        tenant_id=tc_search_user.tenant.id,
        active_roles=("editor",),
        auth_method="test",
        api_key_id=None,
        tenant_name="tc-search-tenant",
    )


@pytest.mark.django_db
class TestListTestCasesSearchFilter:
    def test_search_filters_by_title_case_insensitive(
        self, tc_search_ctx, tc_search_workspace
    ):
        svc = TestService()
        matching = svc.create_test_case(
            workspace_id=tc_search_workspace.id,
            title="Payment Gateway Test",
            ctx=tc_search_ctx,
        )
        other = svc.create_test_case(
            workspace_id=tc_search_workspace.id,
            title="Unrelated Test",
            ctx=tc_search_ctx,
        )

        results = svc.list_test_cases(
            tc_search_workspace.id, tc_search_ctx, search="payment gateway"
        )
        ids = {tc.id for tc in results}

        assert ids == {matching.id}
        assert other.id not in ids


# ---------------------------------------------------------------------------
# #2351 — linked_requirement_id owns the Requirement side of 'verifies'
# ---------------------------------------------------------------------------


def _link_setup(name: str):
    """Tenant + workspace (link catalog provisioned) + AuthContext."""
    from link_types.workspace_store import provision_workspace_link_types

    tenant, workspace, ctx = _real_setup(name)
    provision_workspace_link_types(workspace_id=workspace.id, tenant_id=tenant.id)
    return tenant, workspace, ctx


def _second_workspace(tenant, name: str):
    from persistence.models import Workspace as PersistenceWorkspace
    from persistence.tenancy import TenantContext

    TenantContext.set_tenant(tenant.id)
    try:
        return PersistenceWorkspace.objects.create(tenant=tenant, name=name)
    finally:
        TenantContext.clear_tenant()


def _requirement(workspace, ctx, title: str = "Linked requirement"):
    from application.requirement_service import RequirementService

    return RequirementService().create_requirement(
        workspace_id=workspace.id, title=title, ctx=ctx
    )


def _linked_targets(test_case, ctx) -> set:
    """Requirement ids the stored test case verifies (real DB, tenant-scoped)."""
    from persistence.models import TraceLink
    from persistence.tenancy import TenantContext

    TenantContext.set_tenant(ctx.tenant_id)
    try:
        return set(
            TraceLink.objects.filter(
                source_id=test_case.artifact_id,
                link_type="verifies",
                target__requirement__isnull=False,
            ).values_list("target__requirement__id", flat=True)
        )
    finally:
        TenantContext.clear_tenant()


def _stored_test_case_title_count(title, ctx) -> int:
    from persistence.models import TestCase as TestCaseModel
    from persistence.tenancy import TenantContext

    TenantContext.set_tenant(ctx.tenant_id)
    try:
        return TestCaseModel.objects.filter(title=title).count()
    finally:
        TenantContext.clear_tenant()


@pytest.mark.django_db
class TestLinkedRequirementSync:
    """#2351: ``linked_requirement_id`` reconciles ``verifies`` TraceLinks.

    The link is written in the same transaction as the TestCase: an invalid
    target rolls the row back instead of answering success with no edge (the
    pre-fix behaviour of the REST view block).
    """

    def test_create_links_the_requirement(self):
        _tenant, workspace, ctx = _link_setup("ts-link-create")
        req = _requirement(workspace, ctx)

        tc = TestService().create_test_case(
            workspace_id=workspace.id,
            title="Linked test",
            ctx=ctx,
            linked_requirement_id=req.id,
        )

        assert tc.linked_requirement_ids == [req.id]
        assert _linked_targets(tc, ctx) == {req.id}

    def test_create_accepts_the_requirement_artifact_id(self):
        """#2351 review: the pre-#2351 view consumed the backing Artifact id.

        ``linked_requirement_id`` used to be forwarded verbatim as
        ``create_trace_link(target_id=...)``, so existing clients send
        ``Requirement.artifact_id``. Both id spaces resolve to the same
        Requirement; the response reports the entity id.
        """
        _tenant, workspace, ctx = _link_setup("ts-link-create-artifact-id")
        req = _requirement(workspace, ctx)

        tc = TestService().create_test_case(
            workspace_id=workspace.id,
            title="Artifact id target",
            ctx=ctx,
            linked_requirement_id=req.artifact_id,
        )

        assert tc.linked_requirement_ids == [req.id]
        assert _linked_targets(tc, ctx) == {req.id}

    def test_create_without_the_field_creates_no_link(self):
        _tenant, workspace, ctx = _link_setup("ts-link-create-none")

        tc = TestService().create_test_case(
            workspace_id=workspace.id, title="Unlinked test", ctx=ctx
        )

        assert tc.linked_requirement_ids == []
        assert _linked_targets(tc, ctx) == set()

    def test_create_unknown_requirement_rolls_back(self):
        _tenant, workspace, ctx = _link_setup("ts-link-create-unknown")

        with pytest.raises(ValidationError) as excinfo:
            TestService().create_test_case(
                workspace_id=workspace.id,
                title="Rolled back test",
                ctx=ctx,
                linked_requirement_id=uuid.uuid4(),
            )

        assert excinfo.value.details[0]["field"] == "linked_requirement_id"
        assert _stored_test_case_title_count("Rolled back test", ctx) == 0

    def test_create_architecture_element_target_is_rejected(self):
        from application.architecture_service import ArchitectureService

        _tenant, workspace, ctx = _link_setup("ts-link-create-arch")
        element = ArchitectureService().create_architecture_element(
            workspace_id=workspace.id, title="Element", ctx=ctx
        )

        with pytest.raises(ValidationError) as excinfo:
            TestService().create_test_case(
                workspace_id=workspace.id,
                title="Arch target test",
                ctx=ctx,
                linked_requirement_id=element.id,
            )

        assert excinfo.value.details[0]["field"] == "linked_requirement_id"

    def test_create_cross_workspace_requirement_is_rejected(self):
        tenant, workspace, ctx = _link_setup("ts-link-create-cross")
        other_workspace = _second_workspace(tenant, "ts-link-create-cross-other")
        foreign = _requirement(other_workspace, ctx, title="Foreign requirement")

        with pytest.raises(ValidationError) as excinfo:
            TestService().create_test_case(
                workspace_id=workspace.id,
                title="Cross workspace test",
                ctx=ctx,
                linked_requirement_id=foreign.id,
            )

        assert excinfo.value.details[0]["field"] == "linked_requirement_id"

    def test_create_outdated_requirement_is_rejected(self):
        from persistence.tenancy import TenantContext

        _tenant, workspace, ctx = _link_setup("ts-link-create-outdated")
        req = _requirement(workspace, ctx, title="Outdated requirement")
        TenantContext.set_tenant(ctx.tenant_id)
        try:
            req.artifact.lifecycle_status = "outdated"
            req.artifact.save(update_fields=["lifecycle_status", "modified_at"])
        finally:
            TenantContext.clear_tenant()

        with pytest.raises(ValidationError) as excinfo:
            TestService().create_test_case(
                workspace_id=workspace.id,
                title="Outdated target test",
                ctx=ctx,
                linked_requirement_id=req.id,
            )

        assert excinfo.value.details[0]["field"] == "linked_requirement_id"
        assert "outdated" in excinfo.value.details[0]["errors"][0].lower()

    def test_update_replaces_the_target(self):
        _tenant, workspace, ctx = _link_setup("ts-link-update-replace")
        req1 = _requirement(workspace, ctx, title="Req one")
        req2 = _requirement(workspace, ctx, title="Req two")
        svc = TestService()
        tc = svc.create_test_case(
            workspace_id=workspace.id,
            title="Replace test",
            ctx=ctx,
            linked_requirement_id=req1.id,
        )

        updated = svc.update_test_case(
            test_case_id=tc.id, ctx=ctx, linked_requirement_id=req2.id
        )

        assert updated.linked_requirement_ids == [req2.id]
        assert _linked_targets(tc, ctx) == {req2.id}
        # A link-only change is not a content revision: no version/ETag bump.
        assert updated.version == tc.version

    def test_update_same_target_is_a_noop_without_version_bump(self):
        _tenant, workspace, ctx = _link_setup("ts-link-update-same")
        req = _requirement(workspace, ctx)
        svc = TestService()
        tc = svc.create_test_case(
            workspace_id=workspace.id,
            title="Same test",
            ctx=ctx,
            linked_requirement_id=req.id,
        )
        assert tc.version == 1

        updated = svc.update_test_case(
            test_case_id=tc.id, ctx=ctx, linked_requirement_id=req.id
        )

        assert updated.version == 1
        assert updated.linked_requirement_ids == [req.id]
        assert _linked_targets(tc, ctx) == {req.id}

    def test_update_null_removes_the_edges(self):
        _tenant, workspace, ctx = _link_setup("ts-link-update-null")
        req = _requirement(workspace, ctx)
        svc = TestService()
        tc = svc.create_test_case(
            workspace_id=workspace.id,
            title="Clear test",
            ctx=ctx,
            linked_requirement_id=req.id,
        )

        updated = svc.update_test_case(
            test_case_id=tc.id, ctx=ctx, linked_requirement_id=None
        )

        assert updated.linked_requirement_ids == []
        assert _linked_targets(tc, ctx) == set()

    def test_update_omitted_field_keeps_the_edges(self):
        _tenant, workspace, ctx = _link_setup("ts-link-update-omit")
        req = _requirement(workspace, ctx)
        svc = TestService()
        tc = svc.create_test_case(
            workspace_id=workspace.id,
            title="Keep test",
            ctx=ctx,
            linked_requirement_id=req.id,
        )

        updated = svc.update_test_case(
            test_case_id=tc.id, ctx=ctx, title="Renamed test"
        )

        assert updated.title == "Renamed test"
        assert updated.linked_requirement_ids == [req.id]
        assert _linked_targets(tc, ctx) == {req.id}

    def test_detail_and_list_report_the_links(self):
        _tenant, workspace, ctx = _link_setup("ts-link-read")
        req = _requirement(workspace, ctx)
        svc = TestService()
        linked = svc.create_test_case(
            workspace_id=workspace.id,
            title="Linked read",
            ctx=ctx,
            linked_requirement_id=req.id,
        )
        unlinked = svc.create_test_case(
            workspace_id=workspace.id, title="Unlinked read", ctx=ctx
        )

        detail = svc.get_test_case(linked.id, ctx)
        assert detail.linked_requirement_ids == [req.id]
        # The raw annotation is None for "no rows"; the response builder
        # normalises it to [] (covered by the REST tests).
        assert not svc.get_test_case(unlinked.id, ctx).linked_requirement_ids

        rows = {row.id: row for row in svc.list_test_cases(workspace.id, ctx)}
        assert rows[linked.id].linked_requirement_ids == [req.id]
        assert not rows[unlinked.id].linked_requirement_ids
