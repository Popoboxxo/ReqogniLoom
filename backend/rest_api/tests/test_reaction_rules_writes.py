"""Behaviour of a connected write (SPEC-reaction-rules 4.1 and 4.4).

Which paths are connected is the subject of the write contract; this file pins
what happens on such a path, over the real services and transports.
"""

from __future__ import annotations

from unittest.mock import patch
from uuid import UUID, uuid4

import pytest
from django.db import connection

from application.ai_derivation_service import AiDerivationService
from application.artifact_service import ArtifactService
from application.bulk_update_service import BulkEntry, BulkUpdateService
from application.capture_update import apply_update
from application.models import Comment
from application.notification_service import notify_assigned
from application.reaction_rules import engine, runner, writes
from application.reaction_rules.engine import RuleBlocked
from application.reaction_rules.writes import rule_write, rules_off, updated_names
from application.stakeholder_need_service import StakeholderNeedService
from application.trace_link_service import TraceLinkService
from attribute_definitions._schema_vocabulary import ATTRIBUTE_DEFAULTS
from audit.models import AuditEntry
from mcp_server.tools.base import write_mcp_audit
from mcp_server.tools.interview import InterviewToolGroup
from mcp_server.tools.suggestion import SuggestionToolGroup
from persistence.artifact_backing import model_for
from persistence.errors import ValidationError
from persistence.models import (
    Actor,
    Artifact,
    ArtifactVersion,
    Requirement,
    Risk,
    WorkItem,
)
from rest_api.serializers_governance import BulkUpdateErrorSerializer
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


# ---------- AI derivation: one item, two service calls ----------

_DRAFT = {
    "title": "Derived",
    "description": "The system shall respond.",
    "rationale": "Needed",
    "acceptance_criteria": [{"text": "It responds within two seconds"}],
}


def _accept_from_need(env) -> dict:
    need = StakeholderNeedService().create(
        ctx=env.ctx, workspace_id=env.workspace.id, title="Need", description="d"
    )
    return AiDerivationService().persist_derived_requirements(
        env.ctx, need_id=need.id, drafts=[_DRAFT]
    )


def _accept_from_requirement(env) -> dict:
    parent = env.item("Requirement", title="Parent")
    return AiDerivationService().persist_decomposed_requirements(
        env.ctx, requirement_id=parent.id, drafts=[_DRAFT]
    )


@pytest.mark.parametrize("accept", [_accept_from_need, _accept_from_requirement])
def test_accepted_draft_is_judged_once_and_complete(env, outcomes, accept) -> None:
    env.block("Requirement", "title", condition='title == "Derived" and acceptance_criteria == ""')
    created = accept(env)["created"]
    assert len(created) == 1
    row = Requirement.objects.get(id=created[0]["id"])
    assert row.acceptance_criteria_items
    # The source (need or parent) is an item of its own.
    assert len(outcomes) == 2


def test_refused_draft_names_the_rule(env) -> None:
    parent = env.item("Requirement", title="Parent")
    TraceLinkService().allocate(
        requirement_id=parent.id, architecture_element_id=env.element().id, ctx=env.ctx
    )
    env.block("Requirement", "title")
    result = env.mcp(
        "ai_derivation.decompose_requirement_next_level",
        requirement_id=str(parent.id),
        mode="write",
    )
    assert result.success, result.message
    assert result.data["written"] == []
    assert result.data["failed"]
    for failure in result.data["failed"]:
        assert failure["code"] == "RULE_BLOCKED"
        assert failure["details"] == {"rule_name": RULE_NAME}


@pytest.mark.parametrize("source", ["need", "requirement"])
def test_rest_names_the_rule_that_refuses_an_accepted_draft(env, source) -> None:
    if source == "need":
        need = StakeholderNeedService().create(
            ctx=env.ctx, workspace_id=env.workspace.id, title="Need", description="d"
        )
        path = f"needs/{need.id}/derive-requirements/accept/"
    else:
        parent = env.item("Requirement", title="Parent")
        path = f"requirements/{parent.id}/decompose-next-level/accept/"
    env.block("Requirement", "title")
    response = env.rest("post", path, {"drafts": [_DRAFT]})
    assert response.status_code == 400, response.content
    error = response.json()["error"]
    assert (error["code"], error["details"]) == ("RULE_BLOCKED", {"rule_name": RULE_NAME})


# ---------- RULE_BLOCKED on the indirect write paths ----------

_ID = UUID(int=1)


@pytest.mark.parametrize(
    "group,tool,params,target",
    [
        (
            SuggestionToolGroup,
            "suggestion.accept",
            {"id": str(_ID)},
            "application.suggestion_service.SuggestionService.accept",
        ),
        (
            InterviewToolGroup,
            "interview.formalize",
            {"session_id": str(_ID)},
            "application.interview_service.InterviewService.formalize",
        ),
        (
            InterviewToolGroup,
            "interview.transition",
            {"session_id": str(_ID), "target_state": "completed"},
            "application.interview_service.InterviewService.transition",
        ),
    ],
)
def test_mcp_keeps_the_refusing_rule(env, group, tool, params, target) -> None:
    with patch(target, side_effect=RuleBlocked(RULE_NAME, "No")):
        result = group().execute_tool(
            tool_name=tool, params=params, auth_context=env.ctx, api_key=env.api_key
        )
    assert (result.error_code, result.details) == ("RULE_BLOCKED", {"rule_name": RULE_NAME})


@pytest.mark.parametrize(
    "path,data,target",
    [
        (
            f"suggestions/{_ID}/accept/",
            {},
            "application.suggestion_service.SuggestionService.accept",
        ),
        (
            f"interviews/{_ID}/formalize/",
            {},
            "application.interview_service.InterviewService.formalize",
        ),
        (
            "workspaces/{workspace}/architecture/decompose/commit/",
            {"draft": {"nodes": []}},
            "application.architecture_decompose_service.ArchitectureDecomposeService.commit_draft",
        ),
    ],
)
def test_rest_keeps_the_refusing_rule(env, path, data, target) -> None:
    with (
        patch(target, side_effect=RuleBlocked(RULE_NAME, "No")),
        patch("application.architecture_decompose_service.DecompositionDraft.from_dict"),
    ):
        response = env.rest("post", path.format(workspace=env.workspace.id), data)
    assert response.status_code == 400, response.content
    error = response.json()["error"]
    assert (error["code"], error["details"]) == ("RULE_BLOCKED", {"rule_name": RULE_NAME})


# ---------- smaller points ----------


def test_unchanged_level_override_still_returns_the_computed_value(env) -> None:
    requirement = env.item("Requirement")
    env.service("Requirement").set_manual_level(requirement.id, env.ctx, 3)
    env.rule("Requirement", [_set("rationale", '"Because"')], "title")
    response = env.rest(
        "patch", f"requirements/{requirement.id}/", {"title": "After", "level_override": 3}
    )
    assert response.status_code == 200, response.content
    assert response.json()["rationale"] == "Because"


def _failing_query(*args, **kwargs) -> None:
    with connection.cursor() as cursor:
        cursor.execute("SELECT 1/0")


@pytest.mark.parametrize(
    "target,call",
    [
        (
            "audit.services.log_write",
            lambda env: write_mcp_audit(env.ctx, "create", "Risk", uuid4(), "risk.create", "k"),
        ),
        (
            "application.notification_service.create_notifications",
            lambda env: notify_assigned(
                ctx=env.ctx,
                artifact_id=None,
                owner=type("Owner", (), {"id": 1, "kind": "user", "user_id": uuid4()}),
                previous_owner_id=None,
            ),
        ),
    ],
)
def test_swallowed_side_effect_error_leaves_the_write_usable(env, target, call) -> None:
    with rule_write():
        env.item("Risk", title="Kept")
        with patch(target, side_effect=_failing_query):
            call(env)
    assert Risk.objects.filter(title="Kept").exists()


def test_bulk_error_schema_covers_a_rule_refusal() -> None:
    error = {
        "index": 0,
        "artifact_id": str(uuid4()),
        "code": "RULE_BLOCKED",
        "message": "No",
        "field": None,
        "details": {"rule_name": RULE_NAME},
    }
    assert BulkUpdateErrorSerializer(error).data == error
    assert "RULE_BLOCKED" in BulkUpdateErrorSerializer().fields["code"].help_text


def test_switched_off_rules_cost_no_item_load(env, settings, monkeypatch) -> None:
    settings.REACTION_RULES_ENABLED = False
    monkeypatch.setattr(engine, "_reported_disabled", set())
    monkeypatch.setattr(runner, "_load", lambda *args: pytest.fail("loaded"))
    env.block("Risk", "title")
    risk = env.item("Risk")
    reports = AuditEntry.objects.filter(details__has_key="reaction_rules")
    assert [entry.entity_id for entry in reports] == [risk.id]


# ---------- canvas and mermaid saves run the rules ----------


@pytest.mark.parametrize("method", ["post", "put"])
def test_rest_canvas_save_is_refused_by_a_rule(env, method) -> None:
    item = env.item("Diagram")
    env.block("Diagram", "payload")
    before = env.stored()
    response = env.rest(method, f"diagrams/{item.id}/canvas-strokes/", {"strokes": []})
    assert response.status_code == 400, response.content
    assert response.json()["error"]["code"] == "RULE_BLOCKED"
    assert env.stored() == before


def test_rest_mermaid_save_is_refused_by_a_rule(env) -> None:
    item = env.item("Diagram")
    env.block("Diagram", "payload")
    before = env.stored()
    response = env.rest(
        "put", f"diagrams/{item.id}/mermaid-source/", {"source": "flowchart TD\n  C --> D"}
    )
    assert response.status_code == 400, response.content
    assert response.json()["error"]["code"] == "RULE_BLOCKED"
    assert env.stored() == before


def test_mcp_canvas_save_is_refused_by_a_rule(env) -> None:
    item = env.item("Diagram")
    env.block("Diagram", "payload")
    before = env.stored()
    result = env.mcp("diagram.canvas_strokes", id=str(item.id), strokes=[])
    assert result.error_code == "RULE_BLOCKED", result.message
    assert env.stored() == before


# ---------- a new lineage version keeps values set by hand ----------


@pytest.mark.parametrize("item_type", ["Goal", "MainGoal"])
def test_new_version_keeps_the_value_set_by_hand(env, item_type, outcomes) -> None:
    item = env.item(item_type)
    owner = Actor.objects.create(
        tenant_id=env.ctx.tenant_id,
        kind="external",
        display_name=f"Owner {item_type}",
    )
    reporter = Actor.objects.create(
        tenant_id=env.ctx.tenant_id,
        kind="external",
        display_name=f"Reporter {item_type}",
    )
    Artifact.objects.filter(id=item.artifact_id).update(
        priority="high",
        owner=owner,
        reporter=reporter,
        custom_fields={"kept": "manual", "dropped": "stale"},
        manual_overrides=["priority", "kept"],
    )
    trigger = "title" if item_type == "Goal" else "content"
    env.rule(
        item_type,
        [{**_set("priority", '"low"'), "overridable": True}],
        trigger,
    )
    outcomes.clear()
    if item_type == "Goal":
        answer = env.service(item_type).update(
            item.id, env.ctx, title="Next", custom_fields={}
        )
    else:
        answer = env.service(item_type).create_manual(
            ctx=env.ctx, workspace_id=env.workspace.id, content="Next"
        )
    env.arm()
    version = model_for(item_type).objects.get(id=answer["id"]).artifact
    assert version.priority == "high"
    assert (version.owner_id, version.reporter_id) == (owner.id, reporter.id)
    assert version.custom_fields == {"kept": "manual"}
    assert version.manual_overrides == ["priority", "kept"]
    assert outcomes, "the rule engine did not run"
    assert not [
        warning
        for outcome in outcomes
        for warning in outcome.warnings
        if warning.code == "RULE_INVALID"
    ]


# ---------- clearing a computed value is a change by the client ----------

_CLEARED = {
    "Adr": ("context", "update_adr"),
    "ArchitectureElement": ("description", "update_architecture_element"),
    "ChangeRequest": ("description", "update_change_request"),
    "Document": ("description", "update_document"),
    "GlossaryTerm": ("abbreviation", "update"),
    "Issue": ("description", "update_issue"),
    "TestCase": ("description", "update_test_case"),
    "TestPlan": ("description", "update_test_plan"),
}


@pytest.mark.parametrize("item_type", _CLEARED)
def test_service_refuses_to_clear_a_computed_value(env, item_type) -> None:
    name, method = _CLEARED[item_type]
    item = env.item(item_type, **{name: "Kept"})
    env.rule(item_type, [_set(name, '"Kept"')], name)
    before = env.stored()
    ids = (env.ctx, item.id) if item_type == "GlossaryTerm" else (item.id, env.ctx)
    with pytest.raises(ValidationError):
        getattr(env.service(item_type), method)(*ids, **{name: ""})
    env.arm()
    assert env.stored() == before


def test_architecture_parent_id_change_triggers_a_rule_and_is_explicit(
    env, monkeypatch
) -> None:
    parent = env.root()
    other = env.element()
    level_one = env.item("ArchitectureElement")
    item = env.item("ArchitectureElement", parent_id=str(level_one.id))
    assert str(item.parent_id) == str(level_one.id) != str(parent.id)
    env.block("ArchitectureElement", "parent_id")
    explicit_seen: list[set[str]] = []
    original = runner.apply_on_write

    def spy(ctx, entity, item_type, changed, explicit, **kwargs):
        explicit_seen.append(set(explicit))
        return original(ctx, entity, item_type, changed, explicit, **kwargs)

    monkeypatch.setattr(runner, "apply_on_write", spy)
    before = env.stored()
    with pytest.raises(RuleBlocked):
        env.service("ArchitectureElement").update_architecture_element(
            item.id, env.ctx, parent_id=other.id
        )
    env.arm()
    assert any("parent_id" in explicit for explicit in explicit_seen)
    assert env.stored() == before


def test_clearing_parent_id_counts_as_explicit() -> None:
    assert updated_names({}, parent_id=None) == {"parent_id"}


def test_architecture_create_marks_parent_id_explicit_for_the_rules(env) -> None:
    root = env.root()
    other = env.element()
    env.rule(
        "ArchitectureElement",
        [{**_set("parent_id", f'"{other.id}"'), "overridable": False}],
        "title",
    )
    before = env.stored()
    with pytest.raises(ValidationError):
        env.service("ArchitectureElement").create_architecture_element(
            workspace_id=env.workspace.id,
            title="Child",
            ctx=env.ctx,
            parent_id=root.id,
        )
    env.arm()
    assert env.stored() == before


def test_work_item_condition_reads_the_approved_by_column(env) -> None:
    item = env.item("WorkItem")
    WorkItem.objects.filter(id=item.id).update(approved_by="alice")
    env.rule(
        "WorkItem",
        [{"type": "block", "text": "No"}],
        "next_action",
        condition='approved_by == "alice"',
    )
    before = env.stored()
    with pytest.raises(RuleBlocked):
        env.service("WorkItem").update_work_item(
            item.id, env.ctx, next_action="Next"
        )
    env.arm()
    assert env.stored() == before


def test_linked_architecture_parent_id_uses_the_alias(env) -> None:
    env.root()
    child = env.element()
    requirement = env.item("Requirement")
    TraceLinkService().allocate(
        requirement_id=requirement.id,
        architecture_element_id=child.id,
        ctx=env.ctx,
    )
    env.rule(
        "Requirement",
        [{"type": "block", "text": "No"}],
        "title",
        condition='count(linked("allocated-to","outgoing").parent_id) == 1',
    )
    before = env.stored()
    with pytest.raises(RuleBlocked):
        env.service("Requirement").update_requirement(
            requirement.id, env.ctx, title="After"
        )
    env.arm()
    assert env.stored() == before


def test_custom_field_with_bookkeeping_name_still_counts_as_changed(env) -> None:
    requirement = env.item("Requirement")
    definition = {
        "attributes": [
            {
                **ATTRIBUTE_DEFAULTS,
                "name": "sequence_number",
                "kind": "extended",
                "type": "text",
            }
        ],
        "sections": [],
    }
    env.block("Requirement", "sequence_number")
    before = env.stored()
    with patch(
        "application.attribute_definition_service.AttributeDefinitionService.resolve",
        return_value=definition,
    ):
        with pytest.raises(RuleBlocked):
            env.service("Requirement").update_requirement(
                requirement.id, env.ctx, custom_fields={"sequence_number": "x"}
            )
    env.arm()
    assert env.stored() == before


def test_work_item_clearing_next_action_is_sent_by_the_client(
    env, monkeypatch
) -> None:
    """A WorkItem has no attribute definition to compute values on; the
    cleared value must still reach the engine as an explicit client field."""
    item = env.item("WorkItem", next_action="Kept")
    rule = env.block("WorkItem", "next_action")
    explicit_seen: list[set[str]] = []
    original = runner.apply_on_write

    def spy(ctx, entity, item_type, changed, explicit, **kwargs):
        explicit_seen.append(set(explicit))
        return original(ctx, entity, item_type, changed, explicit, **kwargs)

    monkeypatch.setattr(runner, "apply_on_write", spy)
    with pytest.raises(RuleBlocked):
        env.service("WorkItem").update_work_item(
            item.id, env.ctx, next_action=""
        )
    assert any("next_action" in explicit for explicit in explicit_seen)
    assert rule.active


def test_new_main_goal_version_ignores_a_carried_field_trigger(env) -> None:
    item = env.item("MainGoal")
    Artifact.objects.filter(id=item.artifact_id).update(priority="high")
    env.block("MainGoal", "priority")
    answer = env.service("MainGoal").create_manual(
        ctx=env.ctx, workspace_id=env.workspace.id, content="Next"
    )
    env.arm()
    assert (answer["sequence_number"], answer["content"]) == (2, "Next")


def test_new_main_goal_version_does_not_trigger_on_identity_keys(env) -> None:
    env.item("MainGoal")
    env.block("MainGoal", "sequence_number")
    answer = env.service("MainGoal").create_manual(
        ctx=env.ctx, workspace_id=env.workspace.id, content="Next"
    )
    env.arm()
    assert answer["sequence_number"] == 2


def test_new_main_goal_version_has_no_version_before(env, monkeypatch) -> None:
    env.item("MainGoal")
    seen: list[int | None] = []
    original = writes._runner
    assert original is not None

    def spy(artifact_id, written):
        seen.append(written.version_before)
        return original(artifact_id, written)

    monkeypatch.setattr(writes, "_runner", spy)
    env.service("MainGoal").create_manual(
        ctx=env.ctx, workspace_id=env.workspace.id, content="Next"
    )
    env.arm()
    assert seen == [None]


# ---------- derive paths name the rule ----------


def test_rest_adr_derivation_names_the_refusing_rule(env) -> None:
    env.block("Adr", "title")
    response = env.rest(
        "post",
        "adrs/derive-from-decision/",
        {
            "workspace_id": str(env.workspace.id),
            "decision_description": "We use one database.",
            "mode": "write",
        },
    )
    assert response.status_code == 400, response.content
    assert response.json()["error"]["code"] == "RULE_BLOCKED"
    assert response.json()["error"]["details"] == {"rule_name": RULE_NAME}


def test_mcp_mark_reviewed_names_the_refusing_rule(env) -> None:
    item = env.item("TestCase")
    env.block("TestCase", "reviewed")
    before = env.stored()
    result = env.mcp("test.mark_reviewed", test_case_id=str(item.id), reviewed=False)
    assert result.error_code == "RULE_BLOCKED", result.message
    assert result.details == {"rule_name": RULE_NAME}
    assert env.stored() == before


def test_mcp_main_goal_generate_names_the_refusing_rule(env) -> None:
    goal = env.item("Goal")
    env.service("Goal").transition_status(
        goal.id, "Freigegeben", env.ctx, change_reason="Approved"
    )
    env.workspace.goals_ai_enabled = True
    env.workspace.save(update_fields=["goals_ai_enabled"])
    env.arm()
    env.block("MainGoal", "content")
    result = env.mcp("main_goal.generate", workspace_id=str(env.workspace.id))
    assert result.error_code == "RULE_BLOCKED", result.message
    assert result.details == {"rule_name": RULE_NAME}


def test_mcp_test_derivation_names_the_refusing_rule(env) -> None:
    requirement = env.item("Requirement")
    env.block("TestCase", "title")
    result = env.mcp(
        "test.derive_from_requirement",
        requirement_id=str(requirement.id),
        mode="write",
    )
    assert result.error_code == "RULE_BLOCKED", result.message
    assert result.details == {"rule_name": RULE_NAME}


# ---------- nothing is queued for a refused change request ----------


def test_refused_change_request_queues_no_analysis(
    env, django_capture_on_commit_callbacks
) -> None:
    item = env.item("ChangeRequest")
    rule = env.block("ChangeRequest", "title")
    target = "application.change_impact_dispatch.maybe_enqueue_on_write_analysis"
    with patch(target) as enqueue:
        with django_capture_on_commit_callbacks(execute=True):
            with pytest.raises(RuleBlocked):
                env.service("ChangeRequest").update_change_request(
                    item.id, env.ctx, title="After"
                )
        enqueue.assert_not_called()
        env.arm()
        rule.delete()
        with django_capture_on_commit_callbacks(execute=True):
            env.service("ChangeRequest").update_change_request(
                item.id, env.ctx, title="After"
            )
        enqueue.assert_called_once()
