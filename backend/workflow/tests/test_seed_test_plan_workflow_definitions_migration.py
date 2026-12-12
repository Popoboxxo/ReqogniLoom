"""Issue #2329 -- behavioural test for ``workflow 0029``.

``0029_seed_test_plan_workflow_definitions`` is a data-only migration, so its
RunPython functions are exercised directly against live rows (same pattern as
``test_seed_document_workflow_definitions_migration.py``).
"""
from __future__ import annotations

from contextlib import contextmanager
from importlib import import_module
from uuid import uuid4

import pytest
from django.apps import apps as django_apps

from persistence.models import Tenant, Workspace
from persistence.tenancy import TenantContext

pytestmark = pytest.mark.django_db

_mig = import_module("workflow.migrations.0029_seed_test_plan_workflow_definitions")


@contextmanager
def _tenant_scope(tenant_id):
    TenantContext.set_tenant(tenant_id)
    try:
        yield
    finally:
        TenantContext.clear_tenant()


@pytest.fixture
def tenant():
    return Tenant.objects.create(name="tp-0029", slug="tp-0029")


@pytest.fixture
def workspace(tenant):
    TenantContext.set_tenant(tenant.id)
    try:
        return Workspace.objects.create(tenant=tenant, name="tp-0029-ws")
    finally:
        TenantContext.clear_tenant()


def test_seed_creates_linked_definition_for_each_workspace(tenant, workspace):
    from workflow.models import GlobalWorkflowDefinition, WorkflowEngineDefinition

    with _tenant_scope(tenant.id):
        _mig.seed_test_plan_definitions(django_apps, None)

        global_def = GlobalWorkflowDefinition.objects.get(
            tenant_id=tenant.id, item_type="TestPlan", preset="test_plan_default"
        )
        definition = WorkflowEngineDefinition.objects.get(
            workspace_id=str(workspace.id), item_type="TestPlan"
        )

        assert definition.preset == "test_plan_default"
        assert definition.is_customized is False
        assert definition.source_global_id == global_def.id
        assert definition.workflow_json["states"][0] == "Entwurf"
        assert definition.workflow_json == global_def.workflow_json


def test_seed_is_idempotent(tenant, workspace):
    from workflow.models import GlobalWorkflowDefinition, WorkflowEngineDefinition

    with _tenant_scope(tenant.id):
        _mig.seed_test_plan_definitions(django_apps, None)
        _mig.seed_test_plan_definitions(django_apps, None)

        assert (
            WorkflowEngineDefinition.objects.filter(item_type="TestPlan").count()
            == 1
        )
        assert (
            GlobalWorkflowDefinition.objects.filter(
                item_type="TestPlan", preset="test_plan_default"
            ).count()
            == 1
        )


def test_reverse_refuses_while_live_item_states_exist(tenant, workspace):
    from workflow.models import WorkflowEngineDefinition, WorkflowItemState

    with _tenant_scope(tenant.id):
        _mig.seed_test_plan_definitions(django_apps, None)
        definition = WorkflowEngineDefinition.objects.get(
            workspace_id=str(workspace.id), item_type="TestPlan"
        )
        WorkflowItemState.objects.create(
            tenant=tenant,
            workspace=workspace,
            definition=definition,
            item_id=uuid4(),
            item_type="TestPlan",
            current_state="Entwurf",
        )

        with pytest.raises(RuntimeError, match="live TestPlan workflow item states"):
            _mig.unseed_test_plan_definitions(django_apps, None)

        assert WorkflowEngineDefinition.objects.filter(item_type="TestPlan").exists()


def test_reverse_removes_seeded_rows(tenant, workspace):
    from workflow.models import GlobalWorkflowDefinition, WorkflowEngineDefinition

    with _tenant_scope(tenant.id):
        _mig.seed_test_plan_definitions(django_apps, None)
        _mig.unseed_test_plan_definitions(django_apps, None)

        assert not WorkflowEngineDefinition.objects.filter(
            item_type="TestPlan"
        ).exists()
        assert not GlobalWorkflowDefinition.objects.filter(
            item_type="TestPlan"
        ).exists()
