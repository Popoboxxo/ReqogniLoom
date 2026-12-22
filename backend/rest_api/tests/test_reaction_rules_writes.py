"""Behaviour of a connected write (SPEC-reaction-rules 4.1 and 4.4).

Which paths are connected is the subject of the write contract; this file pins
what happens on such a path, over the real services and transports.
"""

from __future__ import annotations

from unittest.mock import patch

import pytest

from application.artifact_service import ArtifactService
from application.bulk_update_service import BulkEntry, BulkUpdateService
from application.capture_update import apply_update
from application.models import Comment
from application.reaction_rules import engine, runner
from application.reaction_rules.engine import RuleBlocked
from application.reaction_rules.writes import rule_write, rules_off
from attribute_definitions._schema_vocabulary import ATTRIBUTE_DEFAULTS
from persistence.errors import ValidationError
from persistence.models import Artifact, ArtifactVersion, Requirement, Risk
from rest_api.tests.reaction_rules_probes import (
    RULE_NAME,
    ContractEnv,
    contract_env,  # noqa: F401 -- fixture
    watch_deletes,
)


@pytest.fixture
def env(contract_env) -> ContractEnv:  # noqa: F811
    return contract_env


def _set(attribute: str, expression: str) -> dict:
    return {
        "type": "set_value",
        "attribute": attribute,
        "expression": expression,
        "overridable": False,
    }


@pytest.fixture
def outcomes(monkeypatch):
    """Every ``RuleOutcome`` of the engine runs that writes have caused."""
    seen = []

    def spy(*args, **kwargs):
        seen.append(engine.apply_on_write(*args, **kwargs))
        return seen[-1]

    monkeypatch.setattr(runner, "apply_on_write", spy)
    return seen


def _head(artifact_id) -> ArtifactVersion:
    return ArtifactVersion.objects.filter(artifact_id=artifact_id).latest("revision")


@pytest.mark.parametrize("item_type,path", [("Requirement", "requirements"), ("Risk", "risks")])
def test_one_request_runs_the_rules_once_and_warns(env, outcomes, item_type, path) -> None:
    item = env.item(item_type)
    outcomes.clear()
    env.rule(item_type, [{"type": "warn", "text": "Careful"}], "title", "priority")
    response = env.rest(
        "patch", f"{path}/{item.id}/", {"title": "After", "priority": "high"}
    )
    assert response.status_code == 200, response.content
    assert len(outcomes) == 1
    assert [w.detail for w in outcomes[0].warnings] == ["Careful"]


def test_rule_sees_a_system_field_of_the_same_create(env) -> None:
    env.rule(
        "Risk",
        [_set("mitigation_strategy", '"Escalate"')],
        "title",
        condition='priority == "high"',
    )
    data = {
        "workspace_id": str(env.workspace.id),
        "title": "New",
        "probability": "high",
        "impact": "low",
        "priority": "high",
    }
    response = env.rest("post", "risks/", data)
    assert response.status_code == 201, response.content
    assert response.json()["mitigation_strategy"] == "Escalate"


def test_computed_value_is_in_the_row_the_response_and_the_one_revision(env) -> None:
    risk = env.item("Risk")
    revisions = ArtifactVersion.objects.filter(artifact_id=risk.artifact_id).count()
    env.rule("Risk", [_set("mitigation_strategy", '"Escalate"')], "title")

    saved = env.service("Risk").update_risk(risk.id, env.ctx, title="After")

    row = Risk.objects.get(id=risk.id)
    assert saved.mitigation_strategy == row.mitigation_strategy == "Escalate"
    assert saved.version == row.version == risk.version + 1
    history = ArtifactVersion.objects.filter(artifact_id=risk.artifact_id)
    assert history.count() == revisions + 1
    payload = _head(risk.artifact_id).payload
    assert (payload["title"], payload["mitigation_strategy"]) == ("After", "Escalate")


def test_value_computed_from_a_system_field_alone_counts_as_a_version(env) -> None:
    risk = env.item("Risk")
    env.rule("Risk", [_set("mitigation_strategy", '"Escalate"')], "priority")
    response = env.rest("patch", f"risks/{risk.id}/", {"priority": "high"})
    assert response.status_code == 200, response.content
    row = Risk.objects.get(id=risk.id)
    assert row.mitigation_strategy == "Escalate"
    assert row.version > risk.version
    assert _head(risk.artifact_id).payload["mitigation_strategy"] == "Escalate"


def test_score_follows_a_computed_probability(env) -> None:
    risk = env.item("Risk", impact="high", probability="low")
    env.rule("Risk", [_set("probability", '"high"')], "title")
    saved = env.service("Risk").update_risk(risk.id, env.ctx, title="After")
    assert saved.probability == "high"
    assert saved.risk_score == saved.compute_score() != risk.risk_score


def test_computed_criteria_text_keeps_the_criteria_list_in_step(env) -> None:
    requirement = env.item("Requirement")
    env.rule("Requirement", [_set("acceptance_criteria", '"It works"')], "title")
    env.service("Requirement").update_requirement(requirement.id, env.ctx, title="After")
    row = Requirement.objects.get(id=requirement.id)
    assert [c["text"] for c in row.acceptance_criteria_items] == ["It works"]
    assert "It works" in row.acceptance_criteria


def test_client_cannot_change_a_computed_attribute(env) -> None:
    risk = env.item("Risk")
    env.rule("Risk", [_set("mitigation_strategy", '"Escalate"')], "title")
    before = env.stored()
    response = env.rest("patch", f"risks/{risk.id}/", {"mitigation_strategy": "Mine"})
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "VALIDATION_ERROR"
    assert env.stored() == before


def test_value_dropped_by_a_full_custom_fields_replace_is_restored(env) -> None:
    requirement = env.item("Requirement", custom_fields={"a": "1"})
    definition = {
        "attributes": [
            {**ATTRIBUTE_DEFAULTS, "name": name, "kind": "extended", "type": "text"}
            for name in ("a", "b")
        ],
        "sections": [],
    }
    env.rule("Requirement", [_set("b", '"computed"')], "title")
    service = env.service("Requirement")
    with patch(
        "application.attribute_definition_service.AttributeDefinitionService.resolve",
        return_value=definition,
    ):
        service.update_requirement(requirement.id, env.ctx, title="After")
        service.update_requirement(requirement.id, env.ctx, custom_fields={"a": "2"})
    stored = Artifact.objects.get(id=requirement.artifact_id).custom_fields
    assert stored == {"a": "2", "b": "computed"}
    assert _head(requirement.artifact_id).payload["custom_fields"] == stored


def test_comment_is_stored_with_the_write(env) -> None:
    risk = env.item("Risk")
    rule = env.rule("Risk", [{"type": "add_comment", "text": "Look here"}], "title")
    env.service("Risk").update_risk(risk.id, env.ctx, title="After")
    comment = Comment.objects.get(artifact_id=risk.artifact_id)
    assert (comment.text, comment.rule_key) == ("Look here", rule.key)


def test_bulk_update_leaves_out_only_the_blocked_item(env) -> None:
    good, bad, last = (env.item("Requirement", title=t) for t in ("one", "two", "three"))
    env.block("Requirement", "title", condition='title == "stop"')
    entries = [
        BulkEntry(i.artifact_id, i.version, {"title": title})
        for i, title in ((good, "1"), (bad, "stop"), (last, "3"))
    ]

    result = BulkUpdateService().apply(env.workspace.id, entries, env.ctx)

    assert [u["artifact_id"] for u in result.updated] == [
        str(good.artifact_id),
        str(last.artifact_id),
    ]
    (error,) = result.errors
    assert (error["index"], error["code"]) == (1, "RULE_BLOCKED")
    assert RULE_NAME in error["message"]
    titles = Requirement.objects.order_by("created_at").values_list("title", flat=True)
    assert sorted(titles) == ["1", "3", "two"]


def test_bulk_update_rolls_back_on_any_other_error(env) -> None:
    good, bad, stale = (env.item("Requirement", title=t) for t in ("one", "two", "three"))
    env.block("Requirement", "title", condition='title == "stop"')
    entries = [
        BulkEntry(good.artifact_id, good.version, {"title": "1"}),
        BulkEntry(bad.artifact_id, bad.version, {"title": "stop"}),
        BulkEntry(stale.artifact_id, stale.version + 5, {"title": "3"}),
    ]
    before = env.stored()
    result = BulkUpdateService().apply(env.workspace.id, entries, env.ctx)
    assert result.updated == ()
    assert "CONFLICT" in {error["code"] for error in result.errors}
    assert env.stored() == before


@pytest.mark.parametrize("values", [["stop"], ["1", "stop"]])
def test_bulk_update_transports_report_the_blocked_item(env, values) -> None:
    """All refused is an error; partly refused is a success that lists errors."""
    env.block("Requirement", "title", condition='title == "stop"')
    entries = []
    for value in values:
        item = env.item("Requirement")
        entries.append(
            {
                "artifact_id": str(item.artifact_id),
                "expected_version": item.version,
                "fields": {"title": value},
            }
        )
    partly = len(values) > 1

    params = {"workspace_id": str(env.workspace.id), "entries": entries}
    result = env.mcp("artifact.bulk_update", **params)
    assert result.success is partly, result.message
    errors = (result.data if partly else result.details)["errors"]
    assert [e["code"] for e in errors] == ["RULE_BLOCKED"]

    for entry in entries:
        item = Requirement.objects.get(artifact_id=entry["artifact_id"])
        entry["expected_version"] = item.version
    response = env.rest("patch", "artifacts/bulk-update/", params)
    assert response.status_code == (200 if partly else 409), response.content
    assert [e["code"] for e in response.json()["errors"]] == ["RULE_BLOCKED"]


def test_accepted_capture_runs_the_rules_once(env, outcomes) -> None:
    risk = env.item("Risk")
    outcomes.clear()
    env.rule("Risk", [_set("mitigation_strategy", '"Escalate"')], "priority")
    apply_update(
        env.ctx,
        item_type="Risk",
        entity_id=risk.id,
        fields={"title": "After", "priority": "high"},
        base_version=risk.version,
    )
    assert len(outcomes) == 1
    row = Risk.objects.get(id=risk.id)
    assert (row.title, row.mitigation_strategy) == ("After", "Escalate")


def test_generic_delete_calls_the_hook_while_links_exist(env) -> None:
    risk = env.item("Risk")
    seen = watch_deletes(env, risk)
    ArtifactService().delete_artifact(risk.artifact_id, env.ctx)
    assert seen == [(risk.artifact_id, 1, "active")]


def test_rules_off_silences_writes_and_the_delete_hook(env, outcomes) -> None:
    risk = env.item("Risk")
    outcomes.clear()
    env.block("Risk", "title")
    seen = watch_deletes(env, risk)
    outcomes.clear()
    with rules_off():
        env.service("Risk").update_risk(risk.id, env.ctx, title="After")
        env.service("Risk").delete_risk(risk.id, env.ctx)
    assert (outcomes, seen) == ([], [])
    with pytest.raises(RuleBlocked):
        env.item("Risk")


def test_failed_block_runs_no_rules_and_saves_nothing(env, outcomes) -> None:
    risk = env.item("Risk")
    outcomes.clear()
    before = env.stored()
    with pytest.raises(ValidationError), rule_write():
        env.service("Risk").update_risk(risk.id, env.ctx, title="After")
        raise ValidationError("later")
    assert outcomes == []
    assert env.stored() == before
