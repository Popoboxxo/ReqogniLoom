"""
Tests for COMP-AS-014 RiskService.

leaf_id : COMP-AS-014
req_id  : REQ-L1-029, REQ-L3-RISK-001..010

Static tests (no DB): CRUD, score calculation, severity derivation,
query_risks_by_severity (SeMetrics contract), workflow init, TraceLink,
audit entry, event emission, tenant isolation.
"""
from __future__ import annotations

import uuid
from unittest.mock import MagicMock, patch

import pytest

from application.base import NotFoundError, PermissionDeniedError, ValidationError
from application.models import Risk
from application.risk_service import RiskDTO, RiskService, RiskValidator

pytestmark = pytest.mark.django_db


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
RISK_ID = uuid.uuid4()
TENANT_ID = uuid.uuid4()


# ---------------------------------------------------------------------------
# DB-backed fixtures (Task 1 / Phase 1 prerequisite cleanup: outdate() e2e)
# ---------------------------------------------------------------------------


@pytest.fixture
def risk_tenant():
    from persistence.models import Tenant

    return Tenant.objects.create(name="risk-outdate-tenant", slug="risk-outdate-tenant")


@pytest.fixture
def risk_user(risk_tenant):
    from persistence.models import User

    return User.objects.create(
        username="risk-outdate-user",
        email="risk-outdate@example.com",
        tenant=risk_tenant,
    )


@pytest.fixture
def risk_workspace(risk_tenant):
    from persistence.models import Workspace
    from persistence.tenancy import TenantContext

    TenantContext.set_tenant(risk_tenant.id)
    try:
        return Workspace.objects.create(tenant=risk_tenant, name="risk-outdate-workspace")
    finally:
        TenantContext.clear_tenant()


@pytest.fixture
def auth_ctx(risk_user):
    from auth_tenancy.context import AuthContext

    return AuthContext(
        user_id=risk_user.id,
        tenant_id=risk_user.tenant.id,
        active_roles=("editor",),
        auth_method="test",
        api_key_id=None,
        tenant_name="risk-outdate-tenant",
    )


@pytest.fixture
def risk(auth_ctx, risk_workspace):
    """Persisted Risk with a default workflow, for outdate()-based delete tests."""
    from persistence.tenancy import TenantContext
    from workflow.services import create_default_workflow

    TenantContext.set_tenant(risk_workspace.tenant_id)
    try:
        create_default_workflow(
            workspace_id=risk_workspace.id,
            preset="risk_default",
            item_type="Risk",
            tenant_id=risk_workspace.tenant_id,
        )
    finally:
        TenantContext.clear_tenant()

    svc = RiskService()
    return svc.create_risk(
        workspace_id=risk_workspace.id,
        title="Outdate Target Risk",
        probability="low",
        impact="low",
        ctx=auth_ctx,
    )


def _make_risk(**kwargs):
    """Task 12: no longer ``spec=Risk`` -- the `status` column is dropped,
    but `.status` here stands in for the engine-resolved, in-memory-only
    value RiskService sets on real instances, which a real spec would now
    reject."""
    risk = MagicMock()
    risk.id = kwargs.get("id", RISK_ID)
    risk.workspace_id = kwargs.get("workspace_id", WS_ID)
    risk.tenant_id = kwargs.get("tenant_id", TENANT_ID)
    risk.title = kwargs.get("title", "Data breach")
    risk.description = kwargs.get("description", "Sensitive data exposure")
    risk.category = kwargs.get("category", "technical")
    risk.probability = kwargs.get("probability", "high")
    risk.impact = kwargs.get("impact", "high")
    risk.risk_score = kwargs.get("risk_score", 9)
    risk.severity = kwargs.get("severity", "high")
    # Attribut v3 WS7 (#940): Risk.owner -> Risk.owner_name (same DB column).
    risk.owner_name = kwargs.get("owner", "")
    risk.mitigation_strategy = kwargs.get("mitigation_strategy", "")
    risk.status = kwargs.get("status", "Identified")
    risk.version = kwargs.get("version", 1)
    # Real compute_score / score_to_severity from model class
    risk.compute_score = lambda: risk.risk_score
    return risk


# ---------------------------------------------------------------------------
# Risk model helpers (pure unit tests — no DB)
# ---------------------------------------------------------------------------


class TestRiskScoreCalculation:
    """Tests for Risk.compute_score and Risk.score_to_severity (REQ-L3-RISK-007)."""

    def test_low_low_score_is_1(self):
        r = Risk()
        r.probability = "low"
        r.impact = "low"
        assert r.compute_score() == 1

    def test_high_high_score_is_9(self):
        r = Risk()
        r.probability = "high"
        r.impact = "high"
        assert r.compute_score() == 9

    def test_medium_medium_score_is_4(self):
        r = Risk()
        r.probability = "medium"
        r.impact = "medium"
        assert r.compute_score() == 4

    def test_score_to_severity_low(self):
        assert Risk.score_to_severity(1) == "low"
        assert Risk.score_to_severity(3) == "low"

    def test_score_to_severity_medium(self):
        assert Risk.score_to_severity(4) == "medium"
        assert Risk.score_to_severity(8) == "medium"

    def test_score_to_severity_high(self):
        assert Risk.score_to_severity(9) == "high"


# ---------------------------------------------------------------------------
# RiskValidator
# ---------------------------------------------------------------------------


class TestRiskValidator:
    def test_valid_create_passes(self):
        RiskValidator.validate_create(
            title="DB failure risk", probability="high", impact="medium"
        )

    def test_empty_title_raises(self):
        with pytest.raises(ValidationError, match="required"):
            RiskValidator.validate_create(title="", probability="low", impact="low")

    def test_invalid_probability_raises(self):
        with pytest.raises(ValidationError, match="probability"):
            RiskValidator.validate_create(
                title="Risk", probability="extreme", impact="low"
            )

    def test_invalid_impact_raises(self):
        with pytest.raises(ValidationError, match="impact"):
            RiskValidator.validate_create(
                title="Risk", probability="low", impact="catastrophic"
            )

    def test_invalid_category_raises(self):
        with pytest.raises(ValidationError, match="category"):
            RiskValidator.validate_create(
                title="Risk", probability="low", impact="low", category="unknown"
            )

    def test_all_probability_values_valid(self):
        for p in Risk.Probability.values:
            RiskValidator.validate_create(title="Risk", probability=p, impact="low")

    def test_all_impact_values_valid(self):
        for i in Risk.Impact.values:
            RiskValidator.validate_create(title="Risk", probability="low", impact=i)


# ---------------------------------------------------------------------------
# RiskDTO
# ---------------------------------------------------------------------------


class TestRiskDTO:
    def test_from_orm_maps_all_fields(self):
        risk = _make_risk()
        dto = RiskDTO.from_orm(risk)
        assert dto.id == risk.id
        assert dto.risk_score == risk.risk_score
        assert dto.severity == risk.severity
        assert dto.probability == risk.probability
        assert dto.impact == risk.impact


# ---------------------------------------------------------------------------
# create_risk
# ---------------------------------------------------------------------------


class TestCreateRisk:
    def test_creates_risk_with_correct_score(self):
        """create_risk sets risk_score and a client-supplied severity before save.

        Without a client severity the service leaves the column untouched --
        the shipped ``risk_severity`` rule computes it afterwards
        (SPEC-reaction-rules 7.4).
        """
        svc = RiskService()
        ctx = _make_ctx(tenant_id=TENANT_ID)

        # Real Risk instance to test score calculation path
        real_risk = Risk()
        real_risk.probability = "high"
        real_risk.impact = "high"
        real_risk.id = RISK_ID
        real_risk.workspace_id = WS_ID

        with (
            patch("application.risk_service.Risk") as mock_risk_cls,
            patch("persistence.models.Tenant.objects") as mock_tenant,
            patch("persistence.models.Workspace.objects") as mock_ws,
            patch("persistence.models.Artifact.objects") as mock_artifact,
            patch("application.risk_service.RiskService._set_tenant_context"),
            patch("application.risk_service.RiskService._assert_write_permission"),
            patch("application.risk_service.RiskService._audit"),
            patch("application.risk_service.RiskService._emit_event"),
            patch("application.risk_service.RiskService._make_event", return_value=MagicMock()),
            patch("workflow.services.initialize_workflow_states"),
        ):
            mock_tenant.filter.return_value.first.return_value = MagicMock()
            mock_ws.filter.return_value.first.return_value = MagicMock()
            mock_artifact.create.return_value = MagicMock()
            mock_instance = MagicMock()
            mock_instance.probability = "high"
            mock_instance.impact = "high"
            mock_instance.id = RISK_ID
            mock_instance.workspace_id = WS_ID
            mock_instance.compute_score.return_value = 9
            mock_risk_cls.return_value = mock_instance

            svc.create_risk(
                workspace_id=WS_ID,
                title="Critical infrastructure risk",
                probability="high",
                impact="high",
                ctx=ctx,
                severity="high",
            )

        # score and severity should be set
        assert mock_instance.risk_score == 9
        assert mock_instance.severity == "high"
        mock_instance.save.assert_called_once()

    def test_viewer_cannot_create(self):
        svc = RiskService()
        ctx = _make_ctx(roles=("viewer",))
        with pytest.raises(PermissionDeniedError):
            svc.create_risk(
                workspace_id=WS_ID,
                title="Risk",
                probability="low",
                impact="low",
                ctx=ctx,
            )

    def test_detection_and_owner_user_id_passed_to_risk(self):
        """REQ-L1-029: detection and owner_user_id are forwarded to the Risk row."""
        svc = RiskService()
        ctx = _make_ctx(tenant_id=TENANT_ID)
        owner_user_id = uuid.uuid4()

        with (
            patch("application.risk_service.Risk") as mock_risk_cls,
            patch("persistence.models.Tenant.objects") as mock_tenant,
            patch("persistence.models.Workspace.objects") as mock_ws,
            patch("persistence.models.Artifact.objects") as mock_artifact,
            patch("application.risk_service.RiskService._set_tenant_context"),
            patch("application.risk_service.RiskService._assert_write_permission"),
            patch("application.risk_service.RiskService._audit"),
            patch("application.risk_service.RiskService._emit_event"),
            patch("application.risk_service.RiskService._make_event", return_value=MagicMock()),
            patch("workflow.services.initialize_workflow_states"),
        ):
            mock_tenant.filter.return_value.first.return_value = MagicMock()
            mock_ws.filter.return_value.first.return_value = MagicMock()
            mock_artifact.create.return_value = MagicMock()
            mock_instance = MagicMock()
            mock_instance.probability = "high"
            mock_instance.impact = "high"
            mock_instance.id = RISK_ID
            mock_instance.workspace_id = WS_ID
            mock_instance.compute_score.return_value = 9
            mock_risk_cls.return_value = mock_instance

            svc.create_risk(
                workspace_id=WS_ID,
                title="Sensor drift",
                probability="high",
                impact="high",
                ctx=ctx,
                detection=8,
                owner_user_id=owner_user_id,
            )

        _, kwargs = mock_risk_cls.call_args
        assert kwargs["detection"] == 8
        assert kwargs["owner_user_id"] == owner_user_id

    def test_detection_out_of_range_raises(self):
        svc = RiskService()
        ctx = _make_ctx(tenant_id=TENANT_ID)
        with pytest.raises(ValidationError, match="detection"):
            svc.create_risk(
                workspace_id=WS_ID,
                title="Risk",
                probability="low",
                impact="low",
                ctx=ctx,
                detection=11,
            )

    def test_workflow_init_failure_does_not_abort(self):
        svc = RiskService()
        ctx = _make_ctx(tenant_id=TENANT_ID)

        with (
            patch("application.risk_service.Risk") as mock_risk_cls,
            patch("application.risk_service.RiskService._set_tenant_context"),
            patch("application.risk_service.RiskService._assert_write_permission"),
            patch("application.risk_service.RiskService._audit"),
            patch("application.risk_service.RiskService._emit_event"),
            patch("application.risk_service.RiskService._make_event", return_value=MagicMock()),
            patch("persistence.models.Tenant.objects") as mock_tenant,
            patch("persistence.models.Workspace.objects") as mock_ws,
            patch("persistence.models.Artifact.objects") as mock_artifact,
            patch(
                "workflow.services.initialize_workflow_states",
                side_effect=RuntimeError("no workflow"),
            ),
        ):
            mock_tenant.filter.return_value.first.return_value = MagicMock()
            mock_ws.filter.return_value.first.return_value = MagicMock()
            mock_artifact.create.return_value = MagicMock()
            mock_instance = MagicMock()
            mock_instance.probability = "low"
            mock_instance.impact = "low"
            mock_instance.id = RISK_ID
            mock_instance.workspace_id = WS_ID
            mock_instance.compute_score.return_value = 1
            mock_risk_cls.return_value = mock_instance

            result = svc.create_risk(
                workspace_id=WS_ID,
                title="Risk",
                probability="low",
                impact="low",
                ctx=ctx,
            )

        assert result is mock_instance

    def test_audit_entry_written_on_create(self):
        svc = RiskService()
        ctx = _make_ctx(tenant_id=TENANT_ID)

        with (
            patch("application.risk_service.Risk") as mock_risk_cls,
            patch("application.risk_service.RiskService._set_tenant_context"),
            patch("application.risk_service.RiskService._assert_write_permission"),
            patch("application.risk_service.RiskService._audit") as mock_audit,
            patch("application.risk_service.RiskService._emit_event"),
            patch("application.risk_service.RiskService._make_event", return_value=MagicMock()),
            patch("persistence.models.Tenant.objects") as mock_tenant,
            patch("persistence.models.Workspace.objects") as mock_ws,
            patch("persistence.models.Artifact.objects") as mock_artifact,
            patch("workflow.services.initialize_workflow_states"),
        ):
            mock_tenant.filter.return_value.first.return_value = MagicMock()
            mock_ws.filter.return_value.first.return_value = MagicMock()
            mock_artifact.create.return_value = MagicMock()
            mock_instance = MagicMock()
            mock_instance.probability = "low"
            mock_instance.impact = "low"
            mock_instance.id = RISK_ID
            mock_instance.workspace_id = WS_ID
            mock_instance.compute_score.return_value = 1
            mock_risk_cls.return_value = mock_instance

            svc.create_risk(
                workspace_id=WS_ID,
                title="Audit test risk",
                probability="low",
                impact="low",
                ctx=ctx,
            )

        mock_audit.assert_called_once()
        assert mock_audit.call_args.kwargs["operation"] == "create"
        assert mock_audit.call_args.kwargs["entity_type"] == "Risk"

    def test_workspace_lookup_is_tenant_scoped_and_write_gated(self):
        """H-101: the workspace is resolved inside the caller's tenant and the
        workspace-wide item-level write rule is enforced before the write."""
        svc = RiskService()
        ctx = _make_ctx(tenant_id=TENANT_ID)

        with (
            patch("application.risk_service.Risk") as mock_risk_cls,
            patch("persistence.models.Tenant.objects") as mock_tenant,
            patch("persistence.models.Workspace.objects") as mock_ws,
            patch("persistence.models.Artifact.objects") as mock_artifact,
            patch("application.risk_service.RiskService._set_tenant_context"),
            patch("application.risk_service.RiskService._assert_write_permission"),
            patch(
                "application.risk_service.RiskService._assert_item_write_permission"
            ) as mock_item_gate,
            patch("application.risk_service.RiskService._audit"),
            patch("application.risk_service.RiskService._emit_event"),
            patch("application.risk_service.RiskService._make_event", return_value=MagicMock()),
            patch("workflow.services.initialize_workflow_states"),
        ):
            mock_tenant.filter.return_value.first.return_value = MagicMock()
            mock_ws.filter.return_value.first.return_value = MagicMock()
            mock_artifact.create.return_value = MagicMock()
            mock_instance = MagicMock()
            mock_instance.probability = "low"
            mock_instance.impact = "low"
            mock_instance.id = RISK_ID
            mock_instance.workspace_id = WS_ID
            mock_instance.compute_score.return_value = 1
            mock_risk_cls.return_value = mock_instance

            svc.create_risk(
                workspace_id=WS_ID,
                title="Tenant-scoped risk",
                probability="low",
                impact="low",
                ctx=ctx,
            )

        mock_ws.filter.assert_called_once_with(id=WS_ID, tenant_id=TENANT_ID)
        mock_item_gate.assert_called_once_with(ctx, None, workspace_id=WS_ID)

    def test_workspace_of_another_tenant_is_not_found(self):
        """H-101: a workspace outside the caller's tenant answers NotFound."""
        svc = RiskService()
        ctx = _make_ctx(tenant_id=TENANT_ID)

        with (
            patch("persistence.models.Tenant.objects") as mock_tenant,
            patch("persistence.models.Workspace.objects") as mock_ws,
            patch("application.risk_service.RiskService._set_tenant_context"),
            patch("application.risk_service.RiskService._assert_write_permission"),
        ):
            mock_tenant.filter.return_value.first.return_value = MagicMock()
            mock_ws.filter.return_value.first.return_value = None

            with pytest.raises(NotFoundError, match="Workspace"):
                svc.create_risk(
                    workspace_id=WS_ID,
                    title="Foreign workspace risk",
                    probability="low",
                    impact="low",
                    ctx=ctx,
                )


# ---------------------------------------------------------------------------
# update_risk
# ---------------------------------------------------------------------------


class TestUpdateRisk:
    def test_score_recalculated_on_probability_change(self):
        """Updating probability recomputes the score; severity belongs to the rule."""
        svc = RiskService()
        ctx = _make_ctx(tenant_id=TENANT_ID)
        existing = _make_risk(probability="low", impact="low", risk_score=1, severity="low", version=1)
        existing.save = MagicMock()
        # Make compute_score delegate to actual logic
        existing.compute_score = lambda: Risk._PROB_NUMERIC.get(existing.probability, 1) * Risk._IMPACT_NUMERIC.get(existing.impact, 1)

        with (
            patch("application.risk_service.Risk.objects") as mock_mgr,
            patch("application.risk_service.RiskService._set_tenant_context"),
            patch("application.risk_service.RiskService._assert_write_permission"),
            patch("application.risk_service.RiskService._audit"),
            patch("application.risk_service.RiskService._emit_event"),
            patch("application.risk_service.RiskService._make_event", return_value=MagicMock()),
        ):
            mock_mgr.filter.return_value.first.return_value = existing
            result = svc.update_risk(risk_id=RISK_ID, ctx=ctx, probability="high")

        assert result.probability == "high"
        assert result.risk_score == 3  # high(3) × low(1)
        # The service no longer derives it -- the shipped rule does, on the
        # write path (SPEC-reaction-rules 7.4).
        assert result.severity == "low"

    def test_omitted_severity_keeps_the_stored_value(self):
        svc = RiskService()
        ctx = _make_ctx(tenant_id=TENANT_ID)
        existing = _make_risk(severity="medium")
        existing.save = MagicMock()

        with (
            patch("application.risk_service.Risk.objects") as mock_mgr,
            patch("application.risk_service.RiskService._set_tenant_context"),
            patch("application.risk_service.RiskService._assert_write_permission"),
            patch("application.risk_service.RiskService._audit"),
            patch("application.risk_service.RiskService._emit_event"),
            patch("application.risk_service.RiskService._make_event", return_value=MagicMock()),
        ):
            mock_mgr.filter.return_value.first.return_value = existing
            result = svc.update_risk(risk_id=RISK_ID, ctx=ctx, title="New title")

        assert result.severity == "medium"

    def test_severity_none_clears_the_value(self):
        """"Nicht bewertet" is an explicit clear, not "keep" (None sentinel)."""
        svc = RiskService()
        ctx = _make_ctx(tenant_id=TENANT_ID)
        existing = _make_risk(severity="medium")
        existing.save = MagicMock()

        with (
            patch("application.risk_service.Risk.objects") as mock_mgr,
            patch("application.risk_service.RiskService._set_tenant_context"),
            patch("application.risk_service.RiskService._assert_write_permission"),
            patch("application.risk_service.RiskService._audit"),
            patch("application.risk_service.RiskService._emit_event"),
            patch("application.risk_service.RiskService._make_event", return_value=MagicMock()),
        ):
            mock_mgr.filter.return_value.first.return_value = existing
            result = svc.update_risk(risk_id=RISK_ID, ctx=ctx, severity=None)

        assert result.severity is None

    def test_not_found_raises(self):
        svc = RiskService()
        ctx = _make_ctx(tenant_id=TENANT_ID)

        with (
            patch("application.risk_service.Risk.objects") as mock_mgr,
            patch("application.risk_service.RiskService._set_tenant_context"),
            patch("application.risk_service.RiskService._assert_write_permission"),
        ):
            mock_mgr.filter.return_value.first.return_value = None
            with pytest.raises(NotFoundError):
                svc.update_risk(risk_id=RISK_ID, ctx=ctx)

    def test_detection_and_owner_user_id_updated(self):
        """REQ-L1-029: detection and owner_user_id can be updated independently."""
        svc = RiskService()
        ctx = _make_ctx(tenant_id=TENANT_ID)
        owner_user_id = uuid.uuid4()
        existing = _make_risk(probability="low", impact="low", risk_score=1, severity="low", version=1)
        existing.detection = 5
        existing.owner_user_id = None
        existing.save = MagicMock()
        existing.compute_score = lambda: Risk._PROB_NUMERIC.get(existing.probability, 1) * Risk._IMPACT_NUMERIC.get(existing.impact, 1)

        with (
            patch("application.risk_service.Risk.objects") as mock_mgr,
            patch("application.risk_service.RiskService._set_tenant_context"),
            patch("application.risk_service.RiskService._assert_write_permission"),
            patch("application.risk_service.RiskService._audit"),
            patch("application.risk_service.RiskService._emit_event"),
            patch("application.risk_service.RiskService._make_event", return_value=MagicMock()),
        ):
            mock_mgr.filter.return_value.first.return_value = existing
            result = svc.update_risk(
                risk_id=RISK_ID, ctx=ctx, detection=9, owner_user_id=owner_user_id
            )

        assert result.detection == 9
        assert result.owner_user_id == owner_user_id

    def test_detection_out_of_range_raises(self):
        svc = RiskService()
        ctx = _make_ctx(tenant_id=TENANT_ID)
        existing = _make_risk()

        with (
            patch("application.risk_service.Risk.objects") as mock_mgr,
            patch("application.risk_service.RiskService._set_tenant_context"),
            patch("application.risk_service.RiskService._assert_write_permission"),
        ):
            mock_mgr.filter.return_value.first.return_value = existing
            with pytest.raises(ValidationError, match="detection"):
                svc.update_risk(risk_id=RISK_ID, ctx=ctx, detection=0)


# ---------------------------------------------------------------------------
# delete_risk
# ---------------------------------------------------------------------------


class TestDeleteRisk:
    def test_does_not_cascade_tracelinks_and_calls_outdate_not_hard_delete(self):
        """GH-484: delete_risk() no longer cascades TraceLinks — it only
        routes the soft-delete through workflow.services.outdate() instead
        of a hard Risk.delete(), so TraceLinks survive and reactivate()
        (GH-443) restores them intact."""
        mock_tls = MagicMock()
        svc = RiskService(trace_link_service=mock_tls)
        ctx = _make_ctx(tenant_id=TENANT_ID)
        existing = _make_risk()

        with (
            patch("application.risk_service.Risk.objects") as mock_mgr,
            patch("application.risk_service.RiskService._set_tenant_context"),
            patch("application.risk_service.RiskService._assert_write_permission"),
            patch("application.risk_service.RiskService._audit"),
            patch("application.risk_service.RiskService._emit_event"),
            patch("application.risk_service.RiskService._make_event", return_value=MagicMock()),
            patch("workflow.services.outdate") as mock_outdate,
        ):
            mock_mgr.filter.return_value.first.return_value = existing
            svc.delete_risk(risk_id=RISK_ID, ctx=ctx)

        mock_tls.cascade_delete_trace_links.assert_not_called()
        mock_outdate.assert_called_once_with(
            item_id=existing.id,
            item_type="Risk",
            workspace_id=existing.workspace_id,
            ctx=ctx,
            reason="deleted via risk.delete",
        )
        existing.delete.assert_not_called()


# ---------------------------------------------------------------------------
# list_risks (REQ-006/Phase 0: outdated-filtering)
# ---------------------------------------------------------------------------


class TestListRisksExcludesOutdated:
    """REQ-006/Phase 0: list_risks() excludes Risks soft-deleted via
    workflow.services.outdate() by default."""

    def test_list_risks_excludes_outdated_by_default(self):
        """Phase 4 (D-3): the exclusion filters on
        ``id__in=outdated_item_ids(...)`` — the ``Artifact.lifecycle_status``
        seam. ``state_reader.item_ids_in_state(..., "outdated")`` no longer
        matches anything, since ``outdate()`` writes the flag, not the state."""
        svc = RiskService()
        ctx = _make_ctx(tenant_id=TENANT_ID)

        with (
            patch("application.risk_service.Risk.objects") as mock_mgr,
            patch("application.risk_service.RiskService._set_tenant_context"),
            patch(
                "workflow.services.outdated_item_ids",
                return_value="OUTDATED_IDS",
            ) as mock_seam,
        ):
            qs_mock = MagicMock()
            qs_mock.exclude.return_value = qs_mock
            qs_mock.select_related.return_value = qs_mock
            qs_mock.order_by.return_value = []
            mock_mgr.filter.return_value = qs_mock

            svc.list_risks(workspace_id=WS_ID, ctx=ctx)

        mock_seam.assert_called_once_with("Risk", tenant_id=ctx.tenant_id)
        qs_mock.exclude.assert_called_once_with(id__in="OUTDATED_IDS")

    def test_list_risks_include_deleted_skips_exclude(self):
        svc = RiskService()
        ctx = _make_ctx(tenant_id=TENANT_ID)

        with (
            patch("application.risk_service.Risk.objects") as mock_mgr,
            patch("application.risk_service.RiskService._set_tenant_context"),
        ):
            qs_mock = MagicMock()
            qs_mock.select_related.return_value = qs_mock
            qs_mock.order_by.return_value = []
            mock_mgr.filter.return_value = qs_mock

            svc.list_risks(workspace_id=WS_ID, ctx=ctx, include_deleted=True)

        qs_mock.exclude.assert_not_called()

    def test_delete_then_list_excludes_end_to_end(self, risk, auth_ctx):
        """DB-backed: delete_risk() (outdate()) removes the risk from the
        default list_risks() result; include_deleted=True still returns it."""
        svc = RiskService()

        svc.delete_risk(risk_id=risk.id, ctx=auth_ctx)

        results = list(svc.list_risks(workspace_id=risk.workspace_id, ctx=auth_ctx))
        assert risk.id not in [r.id for r in results]

        results_incl = list(
            svc.list_risks(
                workspace_id=risk.workspace_id, ctx=auth_ctx, include_deleted=True
            )
        )
        assert risk.id in [r.id for r in results_incl]


# ---------------------------------------------------------------------------
# transition_status (I8/1: in-memory status staleness fix)
# ---------------------------------------------------------------------------


class TestTransitionStatus:
    def test_returned_instance_reports_the_new_state_not_the_frozen_column(
        self, risk, auth_ctx
    ):
        """Datenmodell-Konsolidierung Phase 1: the engine no longer writes a
        ``status`` mirror, so ``risk.refresh_from_db()`` alone would leave
        the returned instance's ``.status`` at its stale, pre-transition
        column value. Must be corrected in memory before returning (same
        fix as IssueService.transition_status)."""
        svc = RiskService()

        updated = svc.transition_status(
            risk_id=risk.id,
            target_status="Monitored",
            ctx=auth_ctx,
        )

        assert updated.status == "Monitored"
        # Task 12: the `status` column is dropped entirely -- there is no
        # frozen creation-time column value left to also check.


# ---------------------------------------------------------------------------
# query_risks_by_severity — SeMetrics contract
# ---------------------------------------------------------------------------


class TestQueryRisksBySeverity:
    """Tests for the SeMetrics integration contract (ADR-L3-RISK-03).

    Stable signature: query_risks_by_severity(workspace_id, severity, ctx) -> List[Risk]
    """

    def test_filters_by_severity_high(self):
        svc = RiskService()
        ctx = _make_ctx(tenant_id=TENANT_ID)
        high_risks = [_make_risk(severity="high"), _make_risk(severity="high")]

        with (
            patch("application.risk_service.Risk.objects") as mock_mgr,
            patch("application.risk_service.RiskService._set_tenant_context"),
        ):
            mock_mgr.filter.return_value.order_by.return_value = high_risks
            result = svc.query_risks_by_severity(WS_ID, "high", ctx)

        mock_mgr.filter.assert_called_once_with(
            workspace_id=WS_ID,
            tenant_id=ctx.tenant_id,
            severity="high",
        )
        assert result == high_risks

    def test_filters_by_severity_medium(self):
        svc = RiskService()
        ctx = _make_ctx(tenant_id=TENANT_ID)

        with (
            patch("application.risk_service.Risk.objects") as mock_mgr,
            patch("application.risk_service.RiskService._set_tenant_context"),
        ):
            mock_mgr.filter.return_value.order_by.return_value = []
            result = svc.query_risks_by_severity(WS_ID, "medium", ctx)

        mock_mgr.filter.assert_called_once_with(
            workspace_id=WS_ID,
            tenant_id=ctx.tenant_id,
            severity="medium",
        )
        assert result == []

    def test_empty_severity_selects_unassessed_risks(self):
        """"Nicht bewertet" is reachable: it belongs to no label bucket."""
        svc = RiskService()
        ctx = _make_ctx(tenant_id=TENANT_ID)

        with (
            patch("application.risk_service.Risk.objects") as mock_mgr,
            patch("application.risk_service.RiskService._set_tenant_context"),
        ):
            mock_mgr.filter.return_value.order_by.return_value = []
            for empty in (None, ""):
                svc.query_risks_by_severity(WS_ID, empty, ctx)

        for call in mock_mgr.filter.call_args_list:
            assert call.kwargs == {
                "workspace_id": WS_ID,
                "tenant_id": ctx.tenant_id,
                "severity__isnull": True,
            }

    def test_invalid_severity_raises_validation_error(self):
        """Non-enum severity value raises ValidationError."""
        svc = RiskService()
        ctx = _make_ctx()

        with (
            patch("application.risk_service.RiskService._set_tenant_context"),
        ):
            with pytest.raises(ValidationError, match="Invalid severity"):
                svc.query_risks_by_severity(WS_ID, "critical", ctx)

    def test_all_valid_severity_values_pass(self):
        svc = RiskService()
        ctx = _make_ctx(tenant_id=TENANT_ID)

        for severity in Risk.Severity.values:
            with (
                patch("application.risk_service.Risk.objects") as mock_mgr,
                patch("application.risk_service.RiskService._set_tenant_context"),
            ):
                mock_mgr.filter.return_value.order_by.return_value = []
                result = svc.query_risks_by_severity(WS_ID, severity, ctx)
                assert isinstance(result, list)

    def test_tenant_isolation_in_severity_query(self):
        """query_risks_by_severity always filters by tenant_id (REQ-L3-RISK-008)."""
        svc = RiskService()
        tenant_a = uuid.uuid4()
        tenant_b = uuid.uuid4()
        ctx_a = _make_ctx(tenant_id=tenant_a)
        ctx_b = _make_ctx(tenant_id=tenant_b)

        with (
            patch("application.risk_service.Risk.objects") as mock_mgr,
            patch("application.risk_service.RiskService._set_tenant_context"),
        ):
            mock_mgr.filter.return_value.order_by.return_value = []
            svc.query_risks_by_severity(WS_ID, "high", ctx_a)
            svc.query_risks_by_severity(WS_ID, "high", ctx_b)

        calls = mock_mgr.filter.call_args_list
        assert calls[0].kwargs["tenant_id"] == tenant_a
        assert calls[1].kwargs["tenant_id"] == tenant_b


# ---------------------------------------------------------------------------
# APP-006 — deterministic score ordering (unique -id tie-breaker)
# ---------------------------------------------------------------------------


class TestScoreOrderingTieBreaker:
    """Every risk_score-ordered query must include ``-id`` so tied scores
    (a small-range product, #1390/F2) yield a stable order across pages."""

    def test_list_risks_by_status_uses_id_tie_breaker(self):
        svc = RiskService()
        ctx = _make_ctx(tenant_id=TENANT_ID)
        with (
            patch("application.risk_service.Risk.objects") as mock_mgr,
            patch("application.risk_service.RiskService._set_tenant_context"),
            patch("workflow.services.item_ids_with_status", return_value=[]),
        ):
            mock_mgr.filter.return_value.filter.return_value.order_by.return_value = []
            svc.list_risks_by_status(WS_ID, "Identified", ctx)
        mock_mgr.filter.return_value.filter.return_value.order_by.assert_called_once_with(
            "-risk_score", "-id"
        )

    def test_query_risks_by_severity_uses_id_tie_breaker(self):
        svc = RiskService()
        ctx = _make_ctx(tenant_id=TENANT_ID)
        with (
            patch("application.risk_service.Risk.objects") as mock_mgr,
            patch("application.risk_service.RiskService._set_tenant_context"),
        ):
            mock_mgr.filter.return_value.order_by.return_value = []
            svc.query_risks_by_severity(WS_ID, "high", ctx)
        mock_mgr.filter.return_value.order_by.assert_called_once_with("-risk_score", "-id")

    def test_query_risks_by_score_range_uses_id_tie_breaker(self):
        svc = RiskService()
        ctx = _make_ctx(tenant_id=TENANT_ID)
        with (
            patch("application.risk_service.Risk.objects") as mock_mgr,
            patch("application.risk_service.RiskService._set_tenant_context"),
        ):
            mock_mgr.filter.return_value.order_by.return_value = []
            svc.query_risks_by_score_range(WS_ID, 1, 25, ctx)
        mock_mgr.filter.return_value.order_by.assert_called_once_with("-risk_score", "-id")


# ---------------------------------------------------------------------------
# H-102 / SEC-01: item-level read rules apply to the status/severity/score queries
# ---------------------------------------------------------------------------


class TestItemLevelReadFilterOnRiskQueries:
    """H-102: an explicit item-level ``none`` rule must hide a Risk from every
    query surface, not only from ``list_risks``."""

    @pytest.fixture
    def deny_workspace_read(self, auth_ctx, risk_workspace):
        from auth_tenancy.models import ITEM_PERMISSION_NONE, ItemPermission
        from persistence.tenancy import TenantContext

        TenantContext.set_tenant(auth_ctx.tenant_id)
        try:
            return ItemPermission.objects.create(
                user_id=auth_ctx.user_id,
                workspace_id=risk_workspace.id,
                permission_level=ITEM_PERMISSION_NONE,
            )
        finally:
            TenantContext.clear_tenant()

    @staticmethod
    def _query_ids(risk, auth_ctx) -> set:
        from persistence.tenancy import TenantContext
        from workflow import state_reader

        svc = RiskService()
        TenantContext.set_tenant(auth_ctx.tenant_id)
        try:
            status = state_reader.current_state("Risk", risk.id)
            assert status, "the risk fixture has a workflow state"
            ids = {
                r.id
                for r in svc.list_risks_by_status(risk.workspace_id, status, auth_ctx)
            }
            ids |= {
                r.id
                for r in svc.query_risks_by_severity(
                    risk.workspace_id, risk.severity, auth_ctx
                )
            }
            ids |= {
                r.id
                for r in svc.query_risks_by_score_range(
                    risk.workspace_id, 1, 25, auth_ctx
                )
            }
        finally:
            TenantContext.clear_tenant()
        return ids

    def test_queries_see_the_risk_without_a_rule(self, risk, auth_ctx):
        assert risk.id in self._query_ids(risk, auth_ctx)

    def test_queries_hide_the_risk_with_a_workspace_wide_none_rule(
        self, risk, auth_ctx, deny_workspace_read
    ):
        assert self._query_ids(risk, auth_ctx) == set()

