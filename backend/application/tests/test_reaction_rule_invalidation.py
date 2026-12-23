"""Invalidation of reaction rules on attribute and workflow changes.

Covers SPEC-reaction-rules 4.8, 6.2 and AC-16: rules whose attribute reference
was renamed/hidden/deleted (or changed through a migration) are marked with
``error`` while item saves keep working; execution checks faulty rules lazily
and warns ``RULE_INVALID``; renamed workflow states surface as
``workspace_issues`` from ``validate``.
"""
from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import patch

import pytest
from django.core.management import call_command

from application.attribute_definition_service import AttributeDefinitionService
from application.attribute_migration_service import AttributeMigrationService
from application.reaction_rule_service import ReactionRuleService
from application.reaction_rules import engine
from application.reaction_rules.engine import apply_on_transition, apply_on_write
from application.requirement_service import RequirementService
from auth_tenancy.context import AuthContext, AuthMethod
from auth_tenancy.models import TenantRole, UserRole
from persistence.models import (
    Artifact,
    ReactionRule,
    Requirement,
    Tenant,
    User,
    Workspace,
)
from persistence.tenancy import TenantContext
from workflow import services as workflow_services
from workflow.models import WorkflowEngineDefinition

service = ReactionRuleService()
definitions = AttributeDefinitionService()


def _ctx(tenant, user, roles=("admin",), workspace=None):
    return AuthContext(
        user_id=user.id,
        tenant_id=tenant.id,
        workspace_id=workspace.id if workspace else None,
        active_roles=roles,
        auth_method=AuthMethod.BEARER_TOKEN,
    )


@pytest.fixture
def env(db):
    tenant = Tenant.objects.create(name="Invalidation", slug="inv", is_active=True)
    TenantContext.set_tenant(tenant.id)
    ws_a, ws_b = (
        Workspace.objects.create(tenant=tenant, name=name, preset={"name": "standard"})
        for name in ("ws-a", "ws-b")
    )
    boss = User.objects.create(username="inv-boss", email="boss@t.test", tenant=tenant)
    admin = User.objects.create(username="inv-admin", email="admin@t.test", tenant=tenant)
    TenantRole.objects.create(tenant=tenant, user=boss, role="admin")
    UserRole.objects.create(tenant=tenant, user=boss, workspace=ws_a, role="admin")
    UserRole.objects.create(tenant=tenant, user=admin, workspace=ws_a, role="admin")
    call_command("bootstrap_attribute_definitions", tenant=str(tenant.id))
    TenantContext.set_tenant(tenant.id)

    e = SimpleNamespace()
    e.tenant, e.ws_a, e.ws_b = tenant, ws_a, ws_b
    e.boss_ctx = _ctx(tenant, boss, ("admin",))
    e.admin_ctx = _ctx(tenant, admin, ("admin",), ws_a)
    yield e
    TenantContext.clear_tenant()


def _add_attribute(ctx, item_type, workspace, name, type_="number", **over):
    service_def = AttributeDefinitionService()
    service_def.create_workspace(
        ctx,
        item_type,
        workspace.id,
        {"name": name, "kind": "extended", "type": type_, **over},
    )


def _workspace_attributes(ctx, item_type, workspace):
    return AttributeDefinitionService().resolve(ctx, item_type, workspace.id)["attributes"]


def _rename_attribute(ctx, item_type, workspace, old, new):
    attributes = _workspace_attributes(ctx, item_type, workspace)
    updated = [
        {**attribute, "name": new} if attribute["name"] == old else attribute
        for attribute in attributes
    ]
    return AttributeDefinitionService().update_workspace(
        ctx, item_type, workspace.id, updated
    )


def _rule(ctx, workspace, key, **over):
    fields = {
        "workspace_id": workspace.id if workspace else None,
        "key": key,
        "name": key,
        "item_type": "Requirement",
        "trigger": {"kind": "attributes_changed", "fields": ["title"]},
        "actions": [{"type": "warn", "text": "Look"}],
    }
    fields.update(over)
    return service.create(ctx, **fields)


def _requirement(env, **custom):
    artifact = Artifact.objects.create(
        tenant=env.tenant,
        workspace=env.ws_a,
        artifact_type="Requirement",
        custom_fields=custom,
    )
    return Requirement.objects.create(
        tenant=env.tenant,
        artifact=artifact,
        workspace_id=env.ws_a.id,
        title="Item",
    )


def _setup_workflow(env, workspace, states):
    WorkflowEngineDefinition.objects.update_or_create(
        tenant=env.tenant,
        workspace_id=workspace.id,
        item_type="Requirement",
        defaults={"workflow_json": {"states": states, "transitions": []}},
    )


# ---------- attribute definition / migration invalidation ----------


def test_renamed_attribute_marks_rule_and_item_save_succeeds(env) -> None:
    _add_attribute(env.admin_ctx, "Requirement", env.ws_a, "cost")
    rule = _rule(
        env.admin_ctx,
        env.ws_a,
        "reads-cost",
        condition="cost > 0",
    )

    _rename_attribute(env.admin_ctx, "Requirement", env.ws_a, "cost", "price")

    rule.refresh_from_db()
    assert "cost" in rule.error
    # The affected item save still succeeds and runs the invalid rule safely.
    saved = RequirementService().create_requirement(
        workspace_id=env.ws_a.id, title="After rename", ctx=env.admin_ctx
    )
    assert saved.title == "After rename"
    assert Requirement.objects.filter(id=saved.id, title="After rename").exists()


def test_tenant_wide_and_workspace_rules_are_both_marked(env) -> None:
    _add_attribute(env.admin_ctx, "Requirement", env.ws_a, "cost")
    workspace_rule = _rule(env.admin_ctx, env.ws_a, "ws", condition="cost > 0")
    shared_rule = _rule(env.boss_ctx, None, "tenant", condition="cost > 0")

    _rename_attribute(env.admin_ctx, "Requirement", env.ws_a, "cost", "price")

    workspace_rule.refresh_from_db()
    shared_rule.refresh_from_db()
    assert "cost" in workspace_rule.error
    assert "cost" in shared_rule.error


def test_deleted_attribute_marks_rule_and_item_save_succeeds(env) -> None:
    _add_attribute(env.admin_ctx, "Requirement", env.ws_a, "budget")
    rule = _rule(
        env.admin_ctx,
        env.ws_a,
        "trigger-budget",
        trigger={"kind": "attributes_changed", "fields": ["budget"]},
    )

    AttributeDefinitionService().delete_workspace(
        env.admin_ctx, "Requirement", env.ws_a.id, "budget"
    )

    rule.refresh_from_db()
    assert "budget" in rule.error
    requirement = RequirementService().create_requirement(
        workspace_id=env.ws_a.id, title="Still saves", ctx=env.admin_ctx
    )
    assert requirement.title == "Still saves"


def test_hidden_attribute_marks_rule_and_item_save_succeeds(env) -> None:
    """Hiding an attribute marks affected rules, while item saves continue."""
    _add_attribute(env.admin_ctx, "Requirement", env.ws_a, "cost")
    rule = _rule(env.admin_ctx, env.ws_a, "hidden-cost", condition="cost > 0")
    attributes = _workspace_attributes(env.admin_ctx, "Requirement", env.ws_a)
    updated = [
        {**attribute, "visible": False} if attribute["name"] == "cost" else attribute
        for attribute in attributes
    ]

    AttributeDefinitionService().update_workspace(
        env.admin_ctx, "Requirement", env.ws_a.id, updated
    )

    rule.refresh_from_db()
    assert "cost" in rule.error
    assert "hidden" in rule.error
    affected = service.revalidate_for_attribute(env.admin_ctx, "Requirement", "cost")
    assert [r.id for r in affected] == [rule.id]
    saved = RequirementService().create_requirement(
        workspace_id=env.ws_a.id, title="Still saves", ctx=env.admin_ctx
    )
    assert saved.title == "Still saves"


def test_unhiding_attribute_clears_the_stale_error(env) -> None:
    _add_attribute(env.admin_ctx, "Requirement", env.ws_a, "cost")
    rule = _rule(env.admin_ctx, env.ws_a, "unhide-cost", condition="cost > 0")
    attributes = _workspace_attributes(env.admin_ctx, "Requirement", env.ws_a)
    hidden = [
        {**attribute, "visible": False} if attribute["name"] == "cost" else attribute
        for attribute in attributes
    ]
    AttributeDefinitionService().update_workspace(
        env.admin_ctx, "Requirement", env.ws_a.id, hidden
    )
    rule.refresh_from_db()
    assert "hidden" in rule.error

    # Restoring visibility revalidates the rule and clears the stale error.
    visible = [
        {**attribute, "visible": True} if attribute["name"] == "cost" else attribute
        for attribute in attributes
    ]
    AttributeDefinitionService().update_workspace(
        env.admin_ctx, "Requirement", env.ws_a.id, visible
    )

    rule.refresh_from_db()
    assert rule.error == ""


def test_hidden_linked_attribute_marks_rule_and_unhide_clears(env) -> None:
    """Hiding an attribute on a ``linked(...)`` target type invalidates too."""
    _add_attribute(env.admin_ctx, "TestCase", env.ws_a, "weight")
    rule = _rule(
        env.admin_ctx,
        env.ws_a,
        "linked-weight",
        condition='sum(linked("verifies", "incoming").weight) > 0',
    )
    attributes = _workspace_attributes(env.admin_ctx, "TestCase", env.ws_a)
    hidden = [
        {**attribute, "visible": False}
        if attribute["name"] == "weight"
        else attribute
        for attribute in attributes
    ]

    AttributeDefinitionService().update_workspace(
        env.admin_ctx, "TestCase", env.ws_a.id, hidden
    )

    rule.refresh_from_db()
    assert "TestCase.weight" in rule.error
    assert "hidden" in rule.error

    # Unhiding clears it again: the problem is truly gone.
    visible = [
        {**attribute, "visible": True}
        if attribute["name"] == "weight"
        else attribute
        for attribute in attributes
    ]
    AttributeDefinitionService().update_workspace(
        env.admin_ctx, "TestCase", env.ws_a.id, visible
    )

    rule.refresh_from_db()
    assert rule.error == ""


def test_revalidate_identifies_trigger_condition_and_target_references(env) -> None:
    _add_attribute(env.admin_ctx, "Requirement", env.ws_a, "cost")
    trigger_rule = _rule(
        env.admin_ctx,
        env.ws_a,
        "trigger-ref",
        trigger={"kind": "attributes_changed", "fields": ["cost"]},
    )
    condition_rule = _rule(env.admin_ctx, env.ws_a, "condition-ref", condition="cost > 0")
    target_rule = _rule(
        env.admin_ctx,
        env.ws_a,
        "target-ref",
        actions=[{"type": "set_value", "attribute": "cost", "expression": "1"}],
    )
    unrelated = _rule(env.admin_ctx, env.ws_a, "unrelated", condition="title != ''")

    AttributeDefinitionService().delete_workspace(
        env.admin_ctx, "Requirement", env.ws_a.id, "cost"
    )
    affected = service.revalidate_for_attribute(env.admin_ctx, "Requirement", "cost")

    assert {r.id for r in affected} == {
        trigger_rule.id,
        condition_rule.id,
        target_rule.id,
    }
    for rule in (trigger_rule, condition_rule, target_rule):
        rule.refresh_from_db()
        assert rule.error and "cost" in rule.error
    unrelated.refresh_from_db()
    assert unrelated.error == ""


def test_attribute_migration_rename_marks_rule_and_item_save_succeeds(env) -> None:
    _add_attribute(env.admin_ctx, "Requirement", env.ws_a, "cost")
    rule = _rule(env.admin_ctx, env.ws_a, "migrated", condition="cost > 0")
    requirement = _requirement(env, cost=1)
    plan = {
        "id": "rename-cost-to-price",
        "scope": {"item_type": "Requirement", "preset": ["standard"]},
        "steps": [
            {
                "op": "rename_attribute",
                "from": {"source": "custom_field", "name": "cost"},
                "to": {"target": "custom_field", "name": "price"},
            }
        ],
    }

    report = AttributeMigrationService().apply(env.admin_ctx, plan)

    assert report["status"] == "applied", report
    rule.refresh_from_db()
    assert "cost" in rule.error
    saved = RequirementService().create_requirement(
        workspace_id=env.ws_a.id, title="After migration", ctx=env.admin_ctx
    )
    assert saved.title == "After migration"
    requirement.refresh_from_db()
    assert requirement.title == "Item"


def test_attribute_migration_drop_marks_rule(env) -> None:
    _add_attribute(env.admin_ctx, "Requirement", env.ws_a, "cost")
    rule = _rule(env.admin_ctx, env.ws_a, "dropped", condition="cost > 0")
    plan = {
        "id": "drop-cost",
        "scope": {"item_type": "Requirement", "preset": ["standard"]},
        "steps": [{"op": "drop_attribute", "name": "cost", "confirm": "cost"}],
    }

    report = AttributeMigrationService().apply(env.admin_ctx, plan)

    assert report["status"] == "applied", report
    rule.refresh_from_db()
    assert "cost" in rule.error


def _rename_plan(old: str, new: str) -> dict:
    return {
        "id": f"rename-{old}-to-{new}",
        "scope": {"item_type": "Requirement", "preset": ["standard"]},
        "steps": [
            {
                "op": "rename_attribute",
                "from": {"source": "custom_field", "name": old},
                "to": {"target": "custom_field", "name": new},
            }
        ],
    }


def test_migration_rollback_clears_the_stale_rule_error(env) -> None:
    """A rollback is an attribute change: it must revalidate the rules."""
    _add_attribute(env.admin_ctx, "Requirement", env.ws_a, "cost")
    rule = _rule(env.admin_ctx, env.ws_a, "rollback-clears", condition="cost > 0")
    report = AttributeMigrationService().apply(
        env.admin_ctx, _rename_plan("cost", "price")
    )
    assert report["status"] == "applied", report
    rule.refresh_from_db()
    assert "cost" in rule.error

    rollback = AttributeMigrationService().rollback(env.admin_ctx, report["run_id"])

    assert rollback["status"] == "rolled_back", rollback
    rule.refresh_from_db()
    assert rule.error == ""


def test_migration_rollback_marks_rule_when_definition_loses_attribute(env) -> None:
    """Restoring an older definition removes the attribute the rule reads."""
    _add_attribute(env.admin_ctx, "Requirement", env.ws_a, "cost")
    report = AttributeMigrationService().apply(
        env.admin_ctx, _rename_plan("cost", "price")
    )
    assert report["status"] == "applied", report
    rule = _rule(env.admin_ctx, env.ws_a, "reads-price", condition="price > 0")

    rollback = AttributeMigrationService().rollback(env.admin_ctx, report["run_id"])

    assert rollback["status"] == "rolled_back", rollback
    rule.refresh_from_db()
    assert "price" in rule.error


def test_revalidation_failure_never_aborts_the_attribute_change(env) -> None:
    _add_attribute(env.admin_ctx, "Requirement", env.ws_a, "cost")
    with patch.object(
        ReactionRuleService,
        "revalidate_for_attribute",
        side_effect=RuntimeError("lookup failed"),
    ):
        out = _rename_attribute(env.admin_ctx, "Requirement", env.ws_a, "cost", "price")
    assert "price" in [a["name"] for a in out["attributes"]]


# ---------- lazy execution ----------


def test_executing_invalid_write_rule_warns_and_marks_error_lazily(env) -> None:
    entity = _requirement(env)
    rule = ReactionRule.objects.create(
        tenant=env.tenant,
        workspace=env.ws_a,
        key="lazy-write",
        name="Lazy write",
        item_type="Requirement",
        trigger={"kind": "attributes_changed", "fields": ["title"]},
        condition="missing > 0",
        actions=[{"type": "warn", "text": "Look"}],
    )

    outcome = apply_on_write(
        env.admin_ctx, entity, "Requirement", {"title"}, {"title"}
    )

    assert [w.code for w in outcome.warnings] == ["RULE_INVALID"]
    rule.refresh_from_db()
    assert rule.error and "missing" in rule.error


def test_executing_invalid_transition_rule_warns_and_marks_error_lazily(env) -> None:
    entity = _requirement(env)
    rule = ReactionRule.objects.create(
        tenant=env.tenant,
        workspace=env.ws_a,
        key="lazy-transition",
        name="Lazy transition",
        item_type="Requirement",
        trigger={"kind": "transition", "to": ["approved"]},
        condition="missing > 0",
        actions=[{"type": "warn", "text": "Look"}],
    )

    outcome = apply_on_transition(env.admin_ctx, entity, "Requirement", "draft", "approved")

    assert [w.code for w in outcome.warnings] == ["RULE_INVALID"]
    rule.refresh_from_db()
    assert rule.error and "missing" in rule.error


def test_missing_trigger_field_is_invalid_during_execution(env) -> None:
    entity = _requirement(env)
    rule = ReactionRule.objects.create(
        tenant=env.tenant,
        workspace=env.ws_a,
        key="lazy-trigger",
        name="Lazy trigger",
        item_type="Requirement",
        trigger={"kind": "attributes_changed", "fields": ["gone"]},
        actions=[{"type": "warn", "text": "Look"}],
    )

    outcome = engine.apply_on_write(
        env.admin_ctx, entity, "Requirement", {"gone"}, {"gone"}
    )

    assert "RULE_INVALID" in [w.code for w in outcome.warnings]
    rule.refresh_from_db()
    assert rule.error and "gone" in rule.error


# ---------- workflow state names (spec 4.8, AC-16) ----------


def test_workflow_state_rename_returns_workspace_issues_end_to_end(env) -> None:
    workflow_services.create_default_workflow(
        workspace_id=env.ws_a.id,
        preset="standard",
        item_type="Requirement",
        tenant_id=env.tenant.id,
    )
    _setup_workflow(env, env.ws_b, ["draft", "approved"])
    payload = {
        "workspace_id": None,
        "key": "to-approved",
        "name": "To approved",
        "item_type": "Requirement",
        "trigger": {"kind": "transition", "to": ["approved"]},
        "actions": [{"type": "warn", "text": "check"}],
    }
    rule = service.create(env.boss_ctx, **payload)

    with patch("workflow.definition_store.get_workflow_configurability", return_value="full"):
        workflow_services.rename_definition_state(
            env.ws_a.id, "Requirement", "approved", "accepted"
        )

    report = service.validate(env.boss_ctx, {**payload, "rule_id": str(rule.id)})
    assert report.errors == []
    assert [(i["workspace_id"], i["state"]) for i in report.workspace_issues] == [
        (str(env.ws_a.id), "approved")
    ]


def test_tenant_wide_transition_rule_reports_unknown_state_in_workspace(env) -> None:
    _setup_workflow(env, env.ws_a, ["draft", "done"])
    _setup_workflow(env, env.ws_b, ["draft", "review"])
    payload = {
        "workspace_id": None,
        "key": "to-done",
        "name": "To done",
        "item_type": "Requirement",
        "trigger": {"kind": "transition", "to": ["done"]},
        "actions": [{"type": "warn", "text": "check"}],
    }

    report = service.validate(env.boss_ctx, payload)

    assert report.errors == []
    assert [(i["workspace_name"], i["state"]) for i in report.workspace_issues] == [
        ("ws-b", "done")
    ]
    assert service.list(env.boss_ctx) == []
