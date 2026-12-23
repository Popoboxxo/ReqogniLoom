"""Reaction rule administration: gates, overrides, cycles (spec 6.2)."""
from __future__ import annotations

from dataclasses import replace
from unittest.mock import patch

import pytest
from django.core.management import call_command
from django.db import DatabaseError

from application.reaction_rule_service import (
    ReactionRuleService,
    RuleValidationError,
)
from application.reaction_rules.graph import find_cycle
from auth_tenancy.context import AuthContext, AuthMethod
from auth_tenancy.models import TenantRole, UserRole
from persistence.errors import NotFoundError, PermissionDeniedError
from persistence.models import ReactionRule, Tenant, User, Workspace
from persistence.tenancy import TenantContext
from workflow.models import WorkflowEngineDefinition

service = ReactionRuleService()


def _ctx(tenant, user, roles=()):
    # Like the REST route: no workspace in the URL, roles are the union.
    return AuthContext(
        user_id=user.id,
        tenant_id=tenant.id,
        active_roles=tuple(roles),
        auth_method=AuthMethod.BEARER_TOKEN,
    )


def _user(tenant, name):
    return User.objects.create(username=name, email=f"{name}@t.test", tenant=tenant)


@pytest.fixture
def env(db):
    tenant = Tenant.objects.create(name="Rules", slug="rules", is_active=True)
    TenantContext.set_tenant(tenant.id)
    ws_a, ws_b = (
        Workspace.objects.create(tenant=tenant, name=n, preset={"name": "standard"})
        for n in ("ws-a", "ws-b")
    )
    boss, admin_a, nobody = (_user(tenant, n) for n in ("boss", "admin-a", "nobody"))
    TenantRole.objects.create(tenant=tenant, user=boss, role="admin")
    UserRole.objects.create(tenant=tenant, user=boss, workspace=ws_a, role="admin")
    UserRole.objects.create(tenant=tenant, user=admin_a, workspace=ws_a, role="admin")
    UserRole.objects.create(tenant=tenant, user=nobody, workspace=ws_a, role="editor")
    call_command("bootstrap_attribute_definitions", tenant=str(tenant.id))
    TenantContext.set_tenant(tenant.id)

    class Env:
        pass

    e = Env()
    e.tenant, e.ws_a, e.ws_b = tenant, ws_a, ws_b
    e.boss = _ctx(tenant, boss, ["admin"])
    e.admin_a = _ctx(tenant, admin_a, ["admin"])
    e.editor = _ctx(tenant, nobody, ["editor"])
    yield e
    TenantContext.clear_tenant()


def _rule(workspace, key, target="title", expression='"x"', **over):
    data = {
        "workspace_id": workspace.id if workspace else None,
        "key": key,
        "name": key,
        "item_type": "Requirement",
        "trigger": {"kind": "attributes_changed", "fields": ["description"]},
        "actions": [
            {"type": "set_value", "attribute": target, "expression": expression}
        ],
    }
    data.update(over)
    return data


def _code(ctx, **fields) -> str:
    with pytest.raises(RuleValidationError) as excinfo:
        service.create(ctx, **fields)
    return excinfo.value.code


def test_find_cycle() -> None:
    a, b, c = ("T", "a"), ("T", "b"), ("T", "c")
    assert find_cycle([(a, b), (b, c), (a, c)]) is None
    assert find_cycle([(a, b), (b, a)]) == [a, b, a]
    assert find_cycle([(a, a)]) == [a, a]


def test_cycle_on_one_type_names_the_path(env) -> None:
    service.create(env.boss, **_rule(env.ws_a, "one", "title", "description"))
    with pytest.raises(RuleValidationError) as excinfo:
        service.create(env.boss, **_rule(env.ws_a, "two", "description", "title"))
    assert excinfo.value.code == "RULE_CYCLE"
    assert "description → title → description" in str(excinfo.value)


def test_cycle_across_types_over_links(env) -> None:
    service.create(
        env.boss,
        **_rule(
            env.ws_a,
            "one",
            "description",
            'sum(linked("mitigates","incoming").probability)',
        ),
    )
    with pytest.raises(RuleValidationError) as excinfo:
        service.create(
            env.boss,
            **_rule(
                env.ws_a,
                "two",
                "probability",
                'sum(linked("mitigates","outgoing").description)',
                item_type="Risk",
            ),
        )
    assert excinfo.value.code == "RULE_CYCLE"
    assert "Requirement.description → Risk.probability" in str(excinfo.value)


def test_workspace_rule_overrides_tenant_rule_of_same_key(env) -> None:
    service.create(env.boss, **_rule(None, "shared"))
    own = service.create(env.boss, **_rule(env.ws_a, "shared"))

    effective = service.effective_rules(env.editor, env.ws_a.id, "Requirement")
    assert [r.id for r in effective] == [own.id]
    other = service.effective_rules(env.editor, env.ws_b.id, "Requirement")
    assert [r.workspace_id for r in other] == [None]


def test_second_setter_with_other_key_is_refused(env) -> None:
    service.create(env.boss, **_rule(None, "shared"))
    assert _code(env.boss, **_rule(env.ws_a, "other")) == "RULE_DUPLICATE_TARGET"
    assert _code(env.boss, **_rule(None, "shared", "description")) == (
        "RULE_DUPLICATE_KEY"
    )


def test_removing_an_override_must_not_reexpose_a_conflict(env) -> None:
    service.create(env.boss, **_rule(None, "shared"))
    override = service.create(env.boss, **_rule(env.ws_a, "shared", "description"))
    service.create(env.boss, **_rule(env.ws_a, "other", trigger={
        "kind": "attributes_changed", "fields": ["priority"]}))

    with pytest.raises(RuleValidationError) as excinfo:
        service.delete(env.boss, override.id)
    assert excinfo.value.code == "RULE_DUPLICATE_TARGET"
    with pytest.raises(RuleValidationError):
        service.update(env.boss, override.id, key="renamed")


@pytest.mark.parametrize(
    "action",
    [
        {"type": "set_value", "attribute": "title", "expression": '"x"'},
        {
            "type": "recompute_linked",
            "link_type": "mitigates",
            "direction": "incoming",
            "item_type": "Risk",
        },
    ],
)
def test_computing_actions_not_allowed_on_transition(env, action) -> None:
    fields = _rule(
        env.ws_a,
        "t",
        trigger={"kind": "transition", "to": ["approved"]},
        actions=[action],
    )
    assert _code(env.boss, **fields) == "RULE_ACTION_NOT_ALLOWED"


def test_references_are_checked(env) -> None:
    assert _code(env.boss, **_rule(env.ws_a, "f", "nope")) == "RULE_UNKNOWN_FIELD"
    assert _code(env.boss, **_rule(env.ws_a, "f", expression="nope")) == (
        "RULE_UNKNOWN_FIELD"
    )
    assert _code(
        env.boss,
        **_rule(env.ws_a, "l", expression='count(linked("nope","incoming"))'),
    ) == "RULE_UNKNOWN_LINK_TYPE"
    assert _code(
        env.boss,
        **_rule(
            env.ws_a, "l", expression='sum(linked("mitigates","incoming").nope)'
        ),
    ) == "RULE_UNKNOWN_FIELD"


@pytest.mark.parametrize(
    ("item_type", "field", "target", "expression"),
    [
        ("Diagram", "payload", "description", '"changed"'),
        ("WorkItem", "next_action", "progress", "1"),
        ("MainGoal", "content", "priority", '"high"'),
    ],
)
def test_artifact_types_without_a_definition_use_the_model_columns(
    env, item_type, field, target, expression
) -> None:
    rule = service.create(
        env.boss,
        workspace_id=env.ws_a.id,
        key=f"{item_type}-block",
        name="Block it",
        item_type=item_type,
        trigger={"kind": "attributes_changed", "fields": [field]},
        actions=[{"type": "block", "text": "No"}],
    )
    assert (rule.item_type, rule.trigger["fields"]) == (item_type, [field])
    setter = service.create(
        env.boss,
        workspace_id=env.ws_a.id,
        key=f"{item_type}-set",
        name="Set it",
        item_type=item_type,
        trigger={"kind": "attributes_changed", "fields": [field]},
        actions=[
            {"type": "set_value", "attribute": target, "expression": expression}
        ],
    )
    assert setter.actions[0]["attribute"] == target
    with pytest.raises(RuleValidationError) as excinfo:
        service.create(
            env.boss,
            workspace_id=env.ws_a.id,
            key=f"{item_type}-unknown",
            name="Unknown",
            item_type=item_type,
            trigger={"kind": "attributes_changed", "fields": ["not_a_column"]},
            actions=[{"type": "block", "text": "No"}],
        )
    assert excinfo.value.code == "RULE_UNKNOWN_FIELD"


@pytest.mark.parametrize(
    ("item_type", "trigger", "field"),
    [
        ("Diagram", "payload", "current_revision"),
        ("MainGoal", "content", "sequence_number"),
        ("MainGoal", "content", "source"),
        ("MainGoal", "content", "generated_from_goal_ids"),
        ("MainGoal", "content", "created_by_name"),
        ("WorkItem", "next_action", "uid"),
        ("WorkItem", "next_action", "last_activity_at"),
        ("WorkItem", "next_action", "last_actor"),
        ("WorkItem", "next_action", "approved_by"),
        ("WorkItem", "next_action", "approved_at"),
        ("MainGoal", "content", "status"),
    ],
)
def test_server_owned_fallback_fields_cannot_be_set_by_a_rule(
    env, item_type, trigger, field
) -> None:
    payload = {
        "workspace_id": env.ws_a.id,
        "key": f"{item_type}-{field}",
        "name": "Set server field",
        "item_type": item_type,
        "trigger": {"kind": "attributes_changed", "fields": [trigger]},
        "actions": [{"type": "set_value", "attribute": field, "expression": '"x"'}],
    }
    assert _code(env.boss, **payload) == "RULE_INVALID"


def test_fallback_capabilities_mark_server_and_workflow_fields(env) -> None:
    capabilities = service._capabilities(env.boss, "WorkItem", env.ws_a.id)
    assert capabilities.fields["approved_by"]["editable"] == "workflow"
    assert capabilities.fields["last_actor"]["editable"] == "system"
    assert capabilities.fields["status"]["editable"] == "workflow"
    assert capabilities.fields["owner"]["multiple"] is False
    assert capabilities.fields["owner"]["allow_external"] is False


def test_fallback_attributes_use_aliased_field_names() -> None:
    from application.reaction_rules.capabilities import fallback_attributes

    names = {attribute["name"] for attribute in fallback_attributes("ArchitectureElement")}
    assert "parent_id" in names
    assert "parent" not in names


def test_fallback_types_expose_the_workflow_status(env) -> None:
    rule = service.create(
        env.boss,
        workspace_id=env.ws_a.id,
        key="status-check",
        name="Status condition",
        item_type="MainGoal",
        condition='status == "Entwurf"',
        trigger={"kind": "transition", "to": ["Freigegeben"]},
        actions=[{"type": "block", "text": "No"}],
    )
    assert rule.condition == 'status == "Entwurf"'


def test_aggregation_limit_counts_the_whole_rule(env) -> None:
    count = 'count(linked("mitigates","incoming"))'
    fields = _rule(env.ws_a, "a", expression=f"{count} + {count}")
    fields["condition"] = f"{count} + {count} > 0"
    assert _code(env.boss, **fields) == "FILTER_LIMIT_EXCEEDED"


def test_tenant_wide_rules_need_a_tenant_admin(env) -> None:
    with pytest.raises(PermissionDeniedError):
        service.create(env.admin_a, **_rule(None, "k"))
    own = service.create(env.admin_a, **_rule(env.ws_a, "k"))
    with pytest.raises(PermissionDeniedError):
        service.update(env.admin_a, own.id, workspace_id=None)
    own.refresh_from_db()
    assert own.workspace_id == env.ws_a.id

    shared = service.create(env.boss, **_rule(None, "shared", "description", '"y"',
        trigger={"kind": "attributes_changed", "fields": ["priority"]}))
    with pytest.raises(PermissionDeniedError):
        service.update(env.admin_a, shared.id, active=False)
    with pytest.raises(PermissionDeniedError):
        service.delete(env.admin_a, shared.id)


def test_admin_of_one_workspace_cannot_touch_another(env) -> None:
    with pytest.raises(PermissionDeniedError):
        service.create(env.admin_a, **_rule(env.ws_b, "k"))
    with pytest.raises(PermissionDeniedError):
        service.create(env.editor, **_rule(env.ws_a, "k"))
    own = service.create(env.admin_a, **_rule(env.ws_a, "k"))
    with pytest.raises(PermissionDeniedError):
        service.update(env.admin_a, own.id, workspace_id=env.ws_b.id)
    assert service.update(env.admin_a, own.id, name="new").version == 2
    assert [r.id for r in service.list(env.editor, workspace_id=env.ws_a.id)] == [
        own.id
    ]
    with pytest.raises(PermissionDeniedError):
        service.list(env.editor, workspace_id=env.ws_b.id)
    service.delete(env.admin_a, own.id)
    assert service.list(env.boss) == []


def test_foreign_tenant_sees_nothing(env) -> None:
    rule = service.create(env.boss, **_rule(None, "k"))
    other = Tenant.objects.create(name="Other", slug="other", is_active=True)
    TenantContext.set_tenant(other.id)
    user = _user(other, "stranger")
    TenantRole.objects.create(tenant=other, user=user, role="admin")
    stranger = _ctx(other, user, ["admin"])

    assert service.list(stranger) == []
    with pytest.raises(NotFoundError):
        service.delete(stranger, rule.id)


def test_validate_reports_unknown_states_per_workspace(env) -> None:
    for workspace, states in ((env.ws_a, ["draft"]), (env.ws_b, ["draft", "done"])):
        WorkflowEngineDefinition.objects.update_or_create(
            tenant=env.tenant,
            workspace_id=workspace.id,
            item_type="Requirement",
            defaults={"workflow_json": {"states": states, "transitions": []}},
        )
    payload = _rule(
        None,
        "t",
        trigger={"kind": "transition", "to": ["done"]},
        actions=[{"type": "warn", "text": "check"}],
    )

    report = service.validate(env.boss, payload)

    assert report.errors == []
    assert [(i["workspace_name"], i["state"]) for i in report.workspace_issues] == [
        ("ws-a", "done")
    ]
    assert service.list(env.boss) == []


def test_changes_are_audited(env) -> None:
    from audit.models import AuditEntry

    rule = service.create(env.boss, **_rule(env.ws_a, "k"))
    service.update(env.boss, rule.id, name="n")
    service.delete(env.boss, rule.id)

    assert AuditEntry.objects.filter(entity_type="ReactionRule").count() == 3


# ---------- fix round 1 ----------


def _fenced(ctx, *workspaces):
    return replace(
        ctx,
        auth_method=AuthMethod.API_KEY,
        api_key_workspace_ids=tuple(str(w.id) for w in workspaces),
    )


def test_engine_sees_the_same_override_as_the_graph_check(env) -> None:
    service.create(env.boss, **_rule(None, "shared"))
    service.create(
        env.boss,
        **_rule(
            env.ws_a,
            "shared",
            item_type="Risk",
            trigger={"kind": "attributes_changed", "fields": ["impact"]},
        ),
    )

    assert service.effective_rules(env.editor, env.ws_a.id, "Requirement") == []


def _in(ctx, workspace):
    """A request scoped to *workspace* in which the caller is admin."""
    return replace(ctx, workspace_id=workspace.id)


def test_fenced_tenant_admin_key_stays_inside_its_fence(env) -> None:
    shared = service.create(env.boss, **_rule(None, "shared"))
    other = service.create(_in(env.boss, env.ws_b), **_rule(env.ws_b, "b", "description",
        trigger={"kind": "attributes_changed", "fields": ["priority"]}))
    key = _fenced(env.boss, env.ws_a)

    with pytest.raises(PermissionDeniedError):
        service.create(key, **_rule(None, "new", "priority"))
    with pytest.raises(PermissionDeniedError):
        service.update(key, shared.id, name="n")
    with pytest.raises(PermissionDeniedError):
        service.delete(key, shared.id)
    with pytest.raises(PermissionDeniedError):
        service.create(key, **_rule(env.ws_b, "new", "priority"))
    with pytest.raises(PermissionDeniedError):
        service.list(key, workspace_id=env.ws_b.id)
    assert other.id not in {r.id for r in service.list(key)}


def test_request_scoped_roles_are_used_for_their_workspace(env) -> None:
    # No UserRole in ws-b: the roles resolved for the request count.
    scoped = replace(env.admin_a, workspace_id=env.ws_b.id)
    assert service.create(scoped, **_rule(env.ws_b, "k")).workspace_id == env.ws_b.id
    # Admin in the database, but the request resolved editor only.
    downgraded = replace(
        env.admin_a, workspace_id=env.ws_a.id, active_roles=("editor",)
    )
    with pytest.raises(PermissionDeniedError):
        service.create(downgraded, **_rule(env.ws_a, "k"))


@pytest.mark.parametrize("operation", ["update", "delete"])
def test_lock_is_taken_before_the_rule_is_read(env, operation) -> None:
    rule = service.create(env.boss, **_rule(env.ws_a, "k"))
    calls: list[str] = []
    real_get = ReactionRuleService._get
    with patch(
        "application.reaction_rule_service.acquire_tenant_advisory_lock",
        lambda *a, **k: calls.append("lock"),
    ), patch.object(
        ReactionRuleService,
        "_get",
        staticmethod(lambda rule_id: calls.append("get") or real_get(rule_id)),
    ):
        getattr(service, operation)(env.boss, rule.id)

    assert calls[:2] == ["lock", "get"]


def test_update_never_resurrects_a_deleted_rule(env) -> None:
    rule = service.create(env.boss, **_rule(env.ws_a, "k"))
    with patch.object(
        ReactionRuleService,
        "_check",
        lambda *a, **k: ReactionRule.objects.filter(id=rule.id).delete(),
    ), pytest.raises(DatabaseError):
        service.update(env.boss, rule.id, name="n")

    # The patched delete rolled back together with the failed update.
    assert ReactionRule.objects.get(id=rule.id).name == "k"


@pytest.mark.parametrize(
    "bad",
    [
        {"trigger": {"kind": ["transition"]}},
        {"item_type": []},
        {"workspace_id": "abc"},
        {"order": "x"},
        {"order": None},
        {"order": 2**40},
        {"active": "x"},
        {"active": None},
        {"key": "k" * 101},
        {"name": "n" * 201},
    ],
)
def test_malformed_payloads_are_validation_errors(env, bad) -> None:
    payload = {**_rule(env.ws_a, "k"), **bad}
    assert _code(env.boss, **payload) == "RULE_INVALID"
    report = service.validate(env.boss, payload)
    assert [e["code"] for e in report.errors] == ["RULE_INVALID"]


def test_malformed_rule_id_is_a_validation_error(env) -> None:
    report = service.validate(env.boss, {"rule_id": "abc"})
    assert [e["code"] for e in report.errors] == ["RULE_INVALID"]
    with pytest.raises(RuleValidationError):
        service.update(env.boss, "abc", name="n")
    with pytest.raises(RuleValidationError):
        service.delete(env.boss, "abc")


def test_recompute_linked_closes_a_cycle(env) -> None:
    service.create(
        env.boss,
        **_rule(
            env.ws_a,
            "sum",
            "description",
            'sum(linked("mitigates","incoming").impact)',
            trigger={"kind": "attributes_changed", "fields": ["priority"]},
        ),
    )
    service.create(
        env.boss,
        **_rule(
            env.ws_a,
            "impact",
            "impact",
            item_type="Risk",
            trigger={"kind": "attributes_changed", "fields": ["title"]},
        ),
    )
    recompute = {
        "type": "recompute_linked",
        "link_type": "mitigates",
        "direction": "incoming",
        "item_type": "Risk",
    }
    assert (
        _code(env.boss, **_rule(env.ws_a, "push", actions=[recompute]))
        == "RULE_CYCLE"
    )


def test_tenant_rule_is_checked_against_workspace_rules(env) -> None:
    service.create(
        _in(env.boss, env.ws_b), **_rule(env.ws_b, "own", "title", "description")
    )

    assert (
        _code(env.boss, **_rule(None, "shared", "description", "title"))
        == "RULE_CYCLE"
    )


def test_activating_a_rule_that_closes_a_cycle_is_refused(env) -> None:
    service.create(env.boss, **_rule(env.ws_a, "one", "title", "description"))
    two = service.create(
        env.boss,
        **_rule(env.ws_a, "two", "description", "title", active=False),
    )
    with pytest.raises(RuleValidationError) as excinfo:
        service.update(env.boss, two.id, active=True)
    assert excinfo.value.code == "RULE_CYCLE"


def test_a_broken_rule_can_still_be_deactivated(env) -> None:
    rule = service.create(env.boss, **_rule(env.ws_a, "k"))
    ReactionRule.objects.filter(id=rule.id).update(
        actions=[{"type": "set_value", "attribute": "gone", "expression": '"x"'}],
        error="missing attribute",
    )

    updated = service.update(env.boss, rule.id, active=False)

    assert (updated.active, updated.error) == (False, "missing attribute")
