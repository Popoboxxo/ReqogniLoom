"""Reaction engine (SPEC-reaction-rules 4.1, 4.3, 4.5, 4.7 and 6.3)."""
from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import patch
from uuid import UUID

import pytest
from django.db import DatabaseError, connection
from django.test.utils import CaptureQueriesContext

from application.artifact_freeze import ArtifactFreezeLookupError, FreezeInfo
from application.attribute_definition_service import AttributeDefinitionService
from application.comment_service import CommentService
from application.models import Comment
from application.reaction_rules import engine, runner
from application.reaction_rules.engine import (
    RuleBlocked,
    RuleOutcome,
    apply_on_transition,
    apply_on_write,
    reset_override,
)
from application.reaction_rules.writes import WrittenItem
from attribute_definitions._schema_vocabulary import ATTRIBUTE_DEFAULTS
from attribute_definitions.field_validation import FieldValidationError
from audit.models import AuditEntry
from audit.services import mcp_audit_handoff
from auth_tenancy.context import AuthContext, AuthMethod
from persistence.errors import NotFoundError, ValidationError
from persistence.models import (
    Artifact,
    ReactionRule,
    Requirement,
    Risk,
    Tenant,
    TraceLink,
    User,
    Workspace,
)
from persistence.tenancy import TenantContext

LINKED_COST = 'sum(linked("mitigates","incoming").cost)'


def _attribute(name, kind="extended", type_="number", **over):
    return {
        **ATTRIBUTE_DEFAULTS,
        "name": name,
        "kind": kind,
        "type": type_,
        "section": "general",
        **over,
    }


DEFINITION = {
    "attributes": [
        *(_attribute(n) for n in ("a", "b", "c", "x")),
        _attribute("note", type_="text"),
        _attribute(
            "level", type_="enum", options=[{"value": "low"}, {"value": "high"}]
        ),
        _attribute("title", "core", "text", required=True),
        _attribute("status", "core", "text", editable="workflow"),
        _attribute("uid", "core", "text", editable="system"),
    ],
    "sections": [],
}


@pytest.fixture
def env(db, monkeypatch):
    tenant = Tenant.objects.create(name="Eng", slug="engine", is_active=True)
    TenantContext.set_tenant(tenant.id)
    user = User.objects.create(username="eng", email="eng@t.test", tenant=tenant)
    workspace = Workspace.objects.create(tenant=tenant, name="ws")
    monkeypatch.setattr(
        AttributeDefinitionService, "resolve", lambda *args, **kwargs: DEFINITION
    )
    ctx = AuthContext(
        user_id=user.id,
        tenant_id=tenant.id,
        active_roles=("editor",),
        auth_method=AuthMethod.BEARER_TOKEN,
    )
    yield SimpleNamespace(tenant=tenant, workspace=workspace, ctx=ctx)
    TenantContext.clear_tenant()


def _item(env, model=Requirement, **custom):
    artifact = Artifact.objects.create(
        tenant=env.tenant,
        workspace=env.workspace,
        artifact_type=model.__name__,
        custom_fields=custom,
    )
    return model.objects.create(
        tenant=env.tenant,
        artifact=artifact,
        workspace_id=env.workspace.id,
        title="Item",
    )


def _rule(env, key, actions, fields=("a",), **over):
    return ReactionRule.objects.create(
        **{
            "tenant": env.tenant,
            "workspace": env.workspace,
            "key": key,
            "name": f"Rule {key}",
            "item_type": "Requirement",
            "trigger": {"kind": "attributes_changed", "fields": list(fields)},
            "actions": actions,
            **over,
        }
    )


def _set(attribute, expression, overridable=False):
    return {
        "type": "set_value",
        "attribute": attribute,
        "expression": expression,
        "overridable": overridable,
    }


def _text(kind, text="Look here"):
    return {"type": kind, "text": text}


def _write(env, entity, changed=("a",), explicit=None, **kwargs) -> RuleOutcome:
    changed = set(changed)
    return apply_on_write(
        env.ctx,
        entity,
        "Requirement",
        changed,
        changed if explicit is None else set(explicit),
        **kwargs,
    )


def _codes(outcome):
    return [w.code for w in outcome.warnings]


def _protocol(entity):
    # Ordered: an unordered filter returns rows in whatever order the database
    # likes, so the last entry was not reliably the last write (CI flake in
    # test_too_many_linked_rows_give_no_value). ``id`` breaks timestamp ties.
    return [
        line
        for entry in AuditEntry.objects.filter(entity_id=entity.id).order_by(
            "timestamp", "id"
        )
        for line in (entry.details or {}).get("reaction_rules", [])
    ]


# ---------- set_value ----------


def test_status_condition_on_fallback_entity_reads_workflow_state(
    env, monkeypatch
) -> None:
    """runner._load's SimpleNamespace holder has no model class of its own."""
    artifact = Artifact.objects.create(
        tenant=env.tenant,
        workspace=env.workspace,
        artifact_type="Requirement",
    )
    _rule(
        env,
        "status",
        [{"type": "block", "text": "No"}],
        condition='status == "draft"',
    )
    calls: list[tuple[str, UUID]] = []

    def current_state(item_type, item_id):
        calls.append((item_type, item_id))
        return "draft"

    monkeypatch.setattr(engine.state_reader, "current_state", current_state)
    entity = SimpleNamespace(
        id=artifact.id, artifact=artifact, version=None, _meta=Artifact._meta
    )
    written = WrittenItem(env.ctx, "Requirement", None, changed={"a"}, explicit=set())
    written.instances = [entity]
    with pytest.raises(RuleBlocked):
        runner.run_rules(artifact.id, written)
    assert calls == [("Requirement", artifact.id)]


def test_changed_attribute_sets_dependents(env) -> None:
    _rule(env, "one", [_set("b", "a + 1")])
    _rule(env, "two", [_set("x", "a * 2")])
    assert _write(env, _item(env, a=3)).changes == {"b": 4, "x": 6}


def test_chain_runs_in_dependency_order(env) -> None:
    # "order" says c first; the dependency a -> b -> c wins.
    _rule(env, "c", [_set("c", "b * 10")], fields=("b",), order=1)
    _rule(env, "b", [_set("b", "a + 1")], order=2)
    outcome = _write(env, _item(env, a=1, b=0, c=0))
    assert outcome.changes == {"b": 2, "c": 20}
    assert list(outcome.changes) == ["b", "c"]


def test_untriggered_and_unmet_rules_do_nothing(env) -> None:
    _rule(env, "other", [_set("b", "1")], fields=("x",))
    _rule(env, "unmet", [_set("c", "1")], condition="a > 100")
    assert _write(env, _item(env, a=1)) == RuleOutcome()


def test_equal_value_stops_the_chain(env) -> None:
    _rule(env, "b", [_set("b", "a + 1")])
    _rule(env, "warn", [_text("warn")], fields=("b",))
    assert _write(env, _item(env, a=1, b=2)) == RuleOutcome()


def test_trigger_only_cycle_terminates(env) -> None:
    _rule(env, "one", [_set("b", "1")], fields=("a",))
    _rule(env, "two", [_set("a", "2")], fields=("b",))
    outcome = _write(env, _item(env, a=0), explicit=())
    assert outcome.changes == {"b": 1, "a": 2}


@pytest.mark.parametrize("reverse", [False, True])
def test_block_behind_a_trigger_cycle_still_runs(env, reverse) -> None:
    """The reader comes first in order, but waits for the whole cycle."""
    _rule(env, "stop", [_text("block")], fields=("b",), order=0)
    first, second = (2, 1) if reverse else (1, 2)
    _rule(env, "one", [_set("b", "1")], fields=("a",), order=first)
    _rule(env, "two", [_set("a", "2")], fields=("b",), order=second)
    with pytest.raises(RuleBlocked):
        _write(env, _item(env, a=0), explicit=())


@pytest.mark.parametrize("order", [1, 9])
def test_cycle_starts_at_the_triggered_rule(env, order) -> None:
    """A block inside the cycle must not be passed over before it triggers."""
    _rule(env, "two", [_set("a", "2"), _text("block")], fields=("b",), order=order)
    _rule(env, "one", [_set("b", "1")], fields=("a",), order=5)
    with pytest.raises(RuleBlocked):
        _write(env, _item(env, a=0), explicit=())


def test_upstream_cycle_runs_before_a_downstream_one(env) -> None:
    _rule(env, "c1", [_set("c", "x + 1")], fields=("b", "x"), order=1)
    _rule(env, "c2", [_set("x", "5"), _text("block")], fields=("c",), order=2)
    _rule(env, "u1", [_set("b", "1")], fields=("a",), order=3)
    _rule(env, "u2", [_set("a", "2")], fields=("b",), order=4)
    with pytest.raises(RuleBlocked):
        _write(env, _item(env, a=0, x=1), explicit=())


@pytest.mark.parametrize("name", ["status", "uid"])
def test_server_owned_target_makes_the_rule_invalid(env, name) -> None:
    _rule(env, "own", [_set(name, '"approved"')])
    outcome = _write(env, _item(env, a=1))
    assert outcome.changes == {}
    assert _codes(outcome) == ["RULE_INVALID"]


@pytest.mark.parametrize(
    ("target", "expression"),
    [
        ("b", "a / 0"),
        ("b", "note + 1"),
        ("level", '"medium"'),
        ("title", '""'),
        ("title", "note"),
        ("title", '"<script>alert(1)</script>"'),
    ],
)
def test_unusable_result_warns_and_keeps_the_value(env, target, expression) -> None:
    _rule(env, "bad", [_set(target, expression)])
    outcome = _write(env, _item(env, a=1, b=7, note="t" * 5000))
    assert outcome.changes == {}
    assert _codes(outcome) == ["RULE_EVALUATION_FAILED"]


def test_empty_input_clears_the_stale_value_with_a_warning(env) -> None:
    _rule(env, "sum", [_set("b", "a + 1")])
    outcome = _write(env, _item(env, a=None, b=7))
    assert outcome.changes == {"b": None}
    assert _codes(outcome) == ["RULE_NO_VALUE"]


# ---------- computed attributes ----------


def test_not_overridable_rejects_a_differing_value(env) -> None:
    _rule(env, "b", [_set("b", "a + 1")])
    with pytest.raises(FieldValidationError) as excinfo:
        _write(env, _item(env, a=1, b=99), changed=("b",))
    assert "is derived automatically and cannot be set" in excinfo.value.errors["b"][0]
    # The computed value itself and an unchanged echo are fine.
    assert _write(env, _item(env, a=1, b=2), changed=("a", "b")).changes == {}
    echo = _write(env, _item(env, a=1, b=5), changed=("a",), explicit=("a", "b"))
    assert echo.changes == {"b": 2}


def test_overridable_value_is_kept_until_reset(env) -> None:
    _rule(env, "b", [_set("b", "a + 1", overridable=True)])
    _rule(env, "c", [_set("c", "b * 10")], fields=("b",))
    entity = _item(env, a=1, b=50)

    outcome = _write(env, entity, changed=("b",))
    assert outcome.changes == {"c": 500}
    assert outcome.manual_overrides == ["b"]
    assert entity.artifact.manual_overrides == []  # the caller persists

    entity.artifact.manual_overrides = outcome.manual_overrides
    kept = _write(env, entity, changed=("a",))
    assert (kept.changes, kept.manual_overrides) == ({}, None)

    reset = reset_override(env.ctx, entity, "b")
    assert reset.changes == {"b": 2, "c": 20}
    assert reset.manual_overrides == []


def test_reset_keeps_the_override_when_nothing_can_be_computed(env) -> None:
    _rule(env, "b", [_set("b", "a / 0", overridable=True)])
    entity = _item(env, a=1, b=50)
    entity.artifact.manual_overrides = ["b"]
    outcome = reset_override(env.ctx, entity, "b")
    assert (outcome.changes, outcome.manual_overrides) == ({}, None)


# ---------- warn, block, comment ----------


def test_warn_has_the_envelope_shape(env) -> None:
    _rule(env, "w", [_text("warn")])
    (warning,) = _write(env, _item(env, a=1)).warnings
    assert vars(warning) == {
        "code": "RULE_WARNING",
        "detail": "Look here",
        "rule": "Rule w",
    }


def test_block_sees_computed_values_and_names_the_rule(env) -> None:
    _rule(env, "stop", [_text("block")], fields=("b",), condition="b > 5", order=1)
    _rule(env, "b", [_set("b", "a + 1")], order=2)
    assert _write(env, _item(env, a=1)).changes == {"b": 2}
    with pytest.raises(RuleBlocked) as excinfo:
        _write(env, _item(env, a=9))
    assert isinstance(excinfo.value, ValidationError)
    assert excinfo.value.rule_name == "Rule stop"
    assert excinfo.value.code == "RULE_BLOCKED"


def test_comment_is_created_once_while_open(env) -> None:
    _rule(env, "note", [_text("add_comment")])
    entity = _item(env, a=1)
    with patch.object(engine, "is_released", return_value=FreezeInfo("done")):
        for _ in range(2):
            for text in _write(env, entity).comments:
                CommentService().create_system_comment(
                    entity.artifact_id, text, text.rule_key, env.ctx
                )
    comment = Comment.objects.get(artifact_id=entity.artifact_id)
    assert (comment.author, comment.rule_key) == (None, "note")
    assert comment.text == "Look here"

    comment.resolved = True
    comment.save()
    CommentService().create_system_comment(entity.artifact_id, "Again", "note", env.ctx)
    assert Comment.objects.filter(artifact_id=entity.artifact_id).count() == 2


def test_system_comment_stays_in_the_tenant(env) -> None:
    other = Tenant.objects.create(name="Other", slug="other", is_active=True)
    workspace = Workspace.unscoped.create(tenant=other, name="o")
    foreign = Artifact.unscoped.create(
        tenant=other, workspace=workspace, artifact_type="Requirement"
    )
    with pytest.raises(NotFoundError):
        CommentService().create_system_comment(foreign.id, "x", "k", env.ctx)


# ---------- transitions ----------


def test_transition_matches_target_and_source_state(env) -> None:
    trigger = {"kind": "transition", "to": ["approved"], "from": ["review"]}
    _rule(env, "t", [_text("warn")], trigger=trigger, condition='status == "approved"')
    _rule(env, "write", [_text("warn")])
    entity = _item(env, a=1)

    def run(source, target):
        return apply_on_transition(env.ctx, entity, "Requirement", source, target)

    assert [w.rule for w in run("review", "approved").warnings] == ["Rule t"]
    assert run("draft", "approved") == RuleOutcome()
    assert run("review", "rejected") == RuleOutcome()


# ---------- faulty rules, lookups, switch ----------


def test_invalid_rule_warns_and_is_marked(env) -> None:
    rule = _rule(env, "gone", [_set("b", "missing + 1")])
    shared = _rule(env, "shared", [_set("c", "missing")], workspace=None)
    _rule(env, "fine", [_set("x", "a")])
    outcome = _write(env, _item(env, a=1))
    assert outcome.changes == {"x": 1}
    assert _codes(outcome) == ["RULE_INVALID", "RULE_INVALID"]
    rule.refresh_from_db()
    shared.refresh_from_db()
    assert "missing" in rule.error
    # Another workspace may well know the field.
    assert shared.error == ""


def test_dry_run_changes_nothing(env) -> None:
    rule = _rule(env, "gone", [_set("b", "missing")])
    _rule(env, "x", [_set("x", "a", overridable=True), _text("add_comment")])
    entity = _item(env, a=1)
    outcome = _write(env, entity, dry_run=True)
    assert outcome.changes == {"x": 1}
    assert outcome.comments == ["Look here"]
    rule.refresh_from_db()
    assert rule.error == ""
    assert entity.artifact.custom_fields == {"a": 1}
    assert not AuditEntry.objects.exists() and not Comment.objects.exists()


def test_released_item_is_not_computed(env) -> None:
    _rule(env, "b", [_set("b", "a + 1"), _text("warn")])
    entity = _item(env, a=1)
    with patch.object(engine, "is_released", return_value=FreezeInfo("done")) as check:
        outcome = _write(env, entity)
    check.assert_called_once_with(entity.artifact)
    assert outcome.changes == {}
    assert _codes(outcome) == ["RULE_SKIPPED_RELEASED", "RULE_WARNING"]


def test_outdated_item_is_not_computed(env) -> None:
    """Outdating hides the released state from the freeze lookup."""
    _rule(env, "b", [_set("b", "a + 1")])
    entity = _item(env, a=1)
    entity.artifact.lifecycle_status = "outdated"
    outcome = _write(env, entity)
    assert outcome.changes == {}
    assert _codes(outcome) == ["RULE_SKIPPED_OUTDATED"]


@pytest.mark.parametrize("enabled", [True, False])
def test_item_without_artifact_runs_no_rules(env, settings, monkeypatch, enabled) -> None:
    monkeypatch.setattr(engine, "_reported_disabled", set())
    settings.REACTION_RULES_ENABLED = enabled
    _rule(env, "stop", [_text("block")], item_type="Risk")
    risk = Risk.objects.create(
        tenant=env.tenant, workspace_id=env.workspace.id, title="Bare"
    )
    assert apply_on_write(env.ctx, risk, "Risk", {"a"}, {"a"}) == RuleOutcome()
    assert apply_on_transition(env.ctx, risk, "Risk", "x", "y") == RuleOutcome()
    engine._reported_disabled.clear()  # the report itself must work, too
    assert reset_override(env.ctx, risk, "b") == RuleOutcome()


def test_freeze_lookup_error_never_writes(env) -> None:
    _rule(env, "b", [_set("b", "a + 1")])
    with patch.object(
        engine, "is_released", side_effect=ArtifactFreezeLookupError("down")
    ):
        outcome = _write(env, _item(env, a=1))
    assert outcome.changes == {}
    assert _codes(outcome) == ["RULE_FREEZE_LOOKUP_FAILED"]


def test_rule_lookup_fails_open(env) -> None:
    def broken(*args, **kwargs):
        with connection.cursor() as cursor:
            cursor.execute("SELECT * FROM no_such_table")

    entity = _item(env, a=1)
    with patch.object(engine.ReactionRuleService, "effective_rules", broken):
        outcome = _write(env, entity)
    assert _codes(outcome) == ["RULE_LOOKUP_FAILED"]
    # The caller's transaction is still usable.
    entity.refresh_from_db()


def test_switch_off_is_silent_but_visible(env, settings, caplog, monkeypatch) -> None:
    monkeypatch.setattr(engine, "_reported_disabled", set())
    settings.REACTION_RULES_ENABLED = False
    _rule(env, "stop", [_text("block")])
    entity = _item(env, a=1)
    assert _write(env, entity) == RuleOutcome()
    assert _write(env, entity) == RuleOutcome()
    assert caplog.text.count("REACTION_RULES_ENABLED") == 1
    assert [line["code"] for line in _protocol(entity)] == ["RULES_DISABLED"]


def test_protocol_names_rule_and_change_even_over_mcp(env) -> None:
    rule = _rule(env, "b", [_set("b", "a + 1")])
    entity = _item(env, a=1, b=0)
    with mcp_audit_handoff():
        _write(env, entity)
    assert _protocol(entity) == [
        {
            "rule": "Rule b",
            "rule_id": str(rule.id),
            "attribute": "b",
            "old": 0,
            "new": 2,
            # Item/workspace context on every line (SPEC-reaction-rules 6.7).
            "workspace_id": str(env.workspace.id),
            "artifact_id": str(entity.artifact.id),
            "item_id": str(entity.id),
        }
    ]


# ---------- aggregations and budget ----------


def _link(env, target, count, **custom):
    artifacts = Artifact.objects.bulk_create(
        Artifact(
            tenant=env.tenant,
            workspace=env.workspace,
            artifact_type="Risk",
            custom_fields=custom,
        )
        for _ in range(count)
    )
    Risk.objects.bulk_create(
        Risk(
            tenant=env.tenant,
            artifact=artifact,
            workspace_id=env.workspace.id,
            title="Risk",
        )
        for artifact in artifacts
    )
    TraceLink.objects.bulk_create(
        TraceLink(
            tenant=env.tenant,
            source=artifact,
            target=target.artifact,
            link_type="mitigates",
        )
        for artifact in artifacts
    )
    return artifacts


def test_aggregation_reads_linked_items(env) -> None:
    _rule(
        env,
        "sum",
        [
            _set("b", LINKED_COST),
            _set("c", 'count(linked("mitigates","incoming"))'),
            _set("x", 'count(linked("mitigates","incoming").title)'),
        ],
    )
    entity = _item(env, a=1)
    artifacts = _link(env, entity, 3, cost=5)
    assert _write(env, entity).changes == {"b": 15, "c": 3, "x": 3}

    # Outdated items and other workspaces do not count.
    Artifact.objects.filter(id=artifacts[0].id).update(lifecycle_status="outdated")
    other = Workspace.objects.create(tenant=env.tenant, name="other")
    Artifact.objects.filter(id=artifacts[1].id).update(workspace=other)
    assert _write(env, entity).changes == {"b": 5, "c": 1, "x": 1}


def test_too_many_linked_rows_give_no_value(env) -> None:
    _rule(env, "sum", [_set("b", LINKED_COST)])
    entity = _item(env, a=1, b=7)
    _link(env, entity, 500, cost=1)
    assert _write(env, entity).changes == {"b": 500}
    _link(env, entity, 1, cost=1)
    with CaptureQueriesContext(connection) as queries:
        outcome = _write(env, entity)
    assert outcome.changes == {}
    assert _codes(outcome) == ["RULE_BUDGET_EXCEEDED"]
    assert _protocol(entity)[-1]["code"] == "RULE_BUDGET_EXCEEDED"
    assert any("LIMIT 501" in q["sql"] for q in queries)


def _engine_queries(env, entity):
    # Not CaptureQueriesContext: it also lists the queries the budget refused.
    executed = []

    def record(execute, sql, params, many, context):
        result = execute(sql, params, many, context)
        if "SAVEPOINT" not in sql:
            executed.append(sql)
        return result

    with connection.execute_wrapper(record):
        outcome = _write(env, entity)
    return outcome, len(executed)


def test_worst_case_write_stays_within_the_query_budget(env) -> None:
    """Forty rules with three aggregations each: stopped, never past 50."""
    for index in range(40):
        links = " + ".join(
            f'sum(linked("type-{index}-{n}","incoming").cost)' for n in range(3)
        )
        _rule(env, f"r{index:02}", [_set("b", links)])
        _rule(env, f"bad{index:02}", [_set("c", "missing")])
    outcome, count = _engine_queries(env, _item(env, a=1))
    assert "RULE_BUDGET_EXCEEDED" in _codes(outcome)
    assert 40 < count <= 50


def test_write_without_rules_costs_one_lookup(env) -> None:
    outcome, count = _engine_queries(env, _item(env, a=1))
    assert outcome == RuleOutcome()
    assert count <= 1


def test_no_linked_items_sum_to_zero_without_database_errors(env) -> None:
    _rule(env, "sum", [_set("b", LINKED_COST)])
    assert _write(env, _item(env, a=1)).changes == {"b": 0}


def test_other_database_errors_are_not_hidden(env) -> None:
    _rule(env, "sum", [_set("b", LINKED_COST)])
    with (
        patch.object(engine.TraceLink, "objects", side_effect=DatabaseError) as links,
        pytest.raises(DatabaseError),
    ):
        links.filter.side_effect = DatabaseError("gone")
        _write(env, _item(env, a=1))
