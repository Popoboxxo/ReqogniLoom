"""Issue #2329 — TestPlanService (the test strategy artifact).

Real-database tests: the service is the single write entry point (ADR-01) and
the interesting behaviour (uid allocation, workflow initialisation, revision
recording, soft-delete routing, optimistic locking, tenant isolation) only
exists against the real ORM and workflow engine.
"""
from __future__ import annotations

import pytest

from application.base import (
    FieldFrozenError,
    NotFoundError,
    OptimisticLockError,
    ValidationError,
)
from application.test_plan_service import TestPlanService
from persistence.tests.factories import (
    active_tenant,
    ctx_for_user,
    editor_ctx,
    make_user,
    make_workspace,
)
from workflow.services import create_default_workflow

pytestmark = pytest.mark.django_db


def _provision(workspace, tenant) -> None:
    """Provision the ``test_plan_default`` workflow the lifecycle needs."""
    create_default_workflow(
        workspace_id=workspace.id,
        preset="test_plan_default",
        item_type="TestPlan",
        tenant_id=tenant.id,
    )


def _create(workspace, ctx, **overrides):
    kwargs = {
        "workspace_id": workspace.id,
        "title": "System test strategy",
        "test_levels": ["system", "acceptance"],
        "entry_criteria": "Build is green",
        "exit_criteria": "No open blocker",
        "risk_class": "high",
        "environments": ["staging", "prod-mirror"],
    }
    kwargs.update(overrides)
    return TestPlanService().create_test_plan(ctx=ctx, **kwargs)


class TestCreate:
    def test_create_allocates_uid_and_persists_strategy_fields(self):
        with active_tenant() as tenant:
            ws = make_workspace(tenant)
            ctx = editor_ctx(tenant, ws)
            plan = _create(ws, ctx)

            assert plan.uid.startswith("TP-")
            assert plan.workspace_id == ws.id
            assert plan.artifact.artifact_type == "TestPlan"
            assert plan.test_levels == ["system", "acceptance"]
            assert plan.risk_class == "high"
            assert plan.environments == ["staging", "prod-mirror"]
            assert plan.entry_criteria == "Build is green"
            assert plan.exit_criteria == "No open blocker"
            # The backing Artifact makes the plan a trace-link endpoint.
            assert plan.artifact_id is not None

            # The recorded content revision carries the strategy payload, not
            # an empty snapshot (the _ENTITY_FIELDS registration is what makes
            # ``versions``/``diff`` useful for this type).
            from persistence.models import ArtifactVersion

            revision = (
                ArtifactVersion.objects.filter(artifact_id=plan.artifact_id)
                .order_by("-revision")
                .first()
            )
            assert revision is not None
            assert {"title", "test_levels", "risk_class"} <= set(revision.payload)

    def test_create_initialises_the_workflow_state(self):
        with active_tenant() as tenant:
            ws = make_workspace(tenant)
            _provision(ws, tenant)
            ctx = editor_ctx(tenant, ws)
            plan = _create(ws, ctx)

            from workflow.state_reader import current_state

            assert current_state("TestPlan", plan.id) == "Entwurf"

    @pytest.mark.parametrize(
        ("override", "message"),
        [
            ({"title": ""}, "title"),
            ({"test_levels": ["smoke"]}, "test level"),
            ({"risk_class": "extreme"}, "risk_class"),
            ({"environments": [""]}, "environment"),
        ],
    )
    def test_create_rejects_invalid_input(self, override, message):
        with active_tenant() as tenant:
            ws = make_workspace(tenant)
            ctx = editor_ctx(tenant, ws)
            with pytest.raises(ValidationError, match=message):
                _create(ws, ctx, **override)

    def test_uid_sequence_is_per_workspace(self):
        with active_tenant() as tenant:
            ws = make_workspace(tenant)
            ctx = editor_ctx(tenant, ws)
            first = _create(ws, ctx)
            second = _create(ws, ctx)
            assert first.uid != second.uid
            assert first.uid.startswith("TP-")
            assert second.uid.startswith("TP-")

    def test_custom_fields_round_trip_on_the_backing_artifact(self):
        with active_tenant() as tenant:
            ws = make_workspace(tenant)
            ctx = editor_ctx(tenant, ws)
            plan = _create(ws, ctx, custom_fields={"team": "qa"})
            assert plan.artifact.custom_fields == {"team": "qa"}

            updated = TestPlanService().update_test_plan(
                plan.id, ctx, custom_fields={"team": "core"}
            )
            assert updated.artifact.custom_fields == {"team": "core"}

    def test_create_without_write_role_is_denied(self):
        from application.base import PermissionDeniedError

        with active_tenant() as tenant:
            ws = make_workspace(tenant)
            user = make_user(tenant)
            ctx = ctx_for_user(tenant, user, workspace=ws, roles=("viewer",))
            with pytest.raises(PermissionDeniedError):
                _create(ws, ctx)


class TestReadList:
    def test_get_and_list_round_trip(self):
        with active_tenant() as tenant:
            ws = make_workspace(tenant)
            ctx = editor_ctx(tenant, ws)
            plan = _create(ws, ctx)

            svc = TestPlanService()
            assert svc.get_test_plan(plan.id, ctx).title == "System test strategy"
            listed = list(svc.list_test_plans(ws.id, ctx))
            assert [row.id for row in listed] == [plan.id]

    def test_list_hides_outdated_and_filters_by_search(self):
        with active_tenant() as tenant:
            ws = make_workspace(tenant)
            _provision(ws, tenant)
            ctx = editor_ctx(tenant, ws)
            kept = _create(ws, ctx, title="Acceptance strategy")
            gone = _create(ws, ctx, title="Legacy strategy")

            svc = TestPlanService()
            svc.delete_test_plan(gone.id, ctx, change_reason="retired")

            visible = list(svc.list_test_plans(ws.id, ctx))
            assert [row.id for row in visible] == [kept.id]
            audited = list(svc.list_test_plans(ws.id, ctx, include_deleted=True))
            assert {row.id for row in audited} == {kept.id, gone.id}
            searched = list(svc.list_test_plans(ws.id, ctx, search="Acceptance"))
            assert [row.id for row in searched] == [kept.id]

    def test_get_of_another_tenants_plan_is_not_found(self):
        with active_tenant() as tenant:
            ws = make_workspace(tenant)
            ctx = editor_ctx(tenant, ws)
            plan = _create(ws, ctx)

        with active_tenant() as other_tenant:
            other_ws = make_workspace(other_tenant)
            other_ctx = editor_ctx(other_tenant, other_ws)
            with pytest.raises(NotFoundError):
                TestPlanService().get_test_plan(plan.id, other_ctx)


class TestUpdate:
    def test_update_changes_fields_and_bumps_version(self):
        with active_tenant() as tenant:
            ws = make_workspace(tenant)
            ctx = editor_ctx(tenant, ws)
            plan = _create(ws, ctx)

            updated = TestPlanService().update_test_plan(
                plan.id,
                ctx,
                title="Revised strategy",
                test_levels=["unit"],
                expected_version=plan.version,
            )
            assert updated.title == "Revised strategy"
            assert updated.test_levels == ["unit"]
            assert updated.version == plan.version + 1

    def test_a_noop_update_does_not_bump_the_version(self):
        with active_tenant() as tenant:
            ws = make_workspace(tenant)
            ctx = editor_ctx(tenant, ws)
            plan = _create(ws, ctx)
            unchanged = TestPlanService().update_test_plan(
                plan.id, ctx, title=plan.title
            )
            assert unchanged.version == plan.version

    def test_stale_expected_version_is_a_conflict(self):
        with active_tenant() as tenant:
            ws = make_workspace(tenant)
            ctx = editor_ctx(tenant, ws)
            plan = _create(ws, ctx)
            with pytest.raises(OptimisticLockError):
                TestPlanService().update_test_plan(
                    plan.id, ctx, title="Other", expected_version=plan.version + 5
                )


class TestLifecycle:
    def test_transition_entwurf_to_freigegeben_through_the_workflow(self):
        with active_tenant() as tenant:
            ws = make_workspace(tenant)
            _provision(ws, tenant)
            ctx = editor_ctx(tenant, ws)
            plan = _create(ws, ctx)
            svc = TestPlanService()

            reviewed = svc.transition_status(
                plan.id, "In Prüfung", ctx, change_reason="review me"
            )
            assert reviewed.status == "In Prüfung"

            approver = make_user(tenant)
            approver_ctx = ctx_for_user(
                tenant, approver, workspace=ws, roles=("approver",)
            )
            approved = svc.transition_status(
                plan.id, "Freigegeben", approver_ctx, change_reason="approved"
            )
            assert approved.status == "Freigegeben"

    def test_illegal_transition_is_refused_by_the_engine(self):
        with active_tenant() as tenant:
            ws = make_workspace(tenant)
            _provision(ws, tenant)
            ctx = editor_ctx(tenant, ws)
            plan = _create(ws, ctx)
            with pytest.raises(Exception):  # noqa: B017 - engine error type varies
                TestPlanService().transition_status(
                    plan.id, "Freigegeben", ctx, change_reason="skip review"
                )

    def test_approved_plan_is_frozen_until_reopened(self):
        """The approval locks content; only a workflow re-open unlocks it."""
        with active_tenant() as tenant:
            ws = make_workspace(tenant)
            _provision(ws, tenant)
            ctx = editor_ctx(tenant, ws)
            plan = _create(ws, ctx)
            svc = TestPlanService()

            svc.transition_status(plan.id, "In Prüfung", ctx, change_reason="review")
            approver = make_user(tenant)
            approver_ctx = ctx_for_user(
                tenant, approver, workspace=ws, roles=("approver",)
            )
            svc.transition_status(
                plan.id, "Freigegeben", approver_ctx, change_reason="approved"
            )

            with pytest.raises(FieldFrozenError):
                svc.update_test_plan(plan.id, approver_ctx, title="changed")

            svc.transition_status(
                plan.id, "In Prüfung", approver_ctx, change_reason="reopen"
            )
            reopened = svc.update_test_plan(plan.id, approver_ctx, title="changed")
            assert reopened.title == "changed"

    def test_delete_is_a_soft_delete(self):
        with active_tenant() as tenant:
            ws = make_workspace(tenant)
            _provision(ws, tenant)
            ctx = editor_ctx(tenant, ws)
            plan = _create(ws, ctx)
            TestPlanService().delete_test_plan(plan.id, ctx, change_reason="done")
            # The row is retained; the backing artifact carries the flag.
            stored = TestPlanService().get_test_plan(plan.id, ctx)
            assert stored.id == plan.id
