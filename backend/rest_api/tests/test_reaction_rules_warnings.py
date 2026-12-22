"""Warning envelope of reaction rules (SPEC-reaction-rules 6.4, AC-18).

The additive top-level ``warnings`` key is present **only** when non-empty, only
on create/update/transition (also via reactivate/outdate), never on a GET; the
entity fields stay unchanged (existing clients keep reading ``response.data["id"]``).
"""
from __future__ import annotations

from uuid import UUID

import pytest

from application.models import Comment
from persistence.models import Artifact
from rest_api.tests.reaction_rules_probes import (
    RULE_NAME,
    ContractEnv,
    contract_env,  # noqa: F401 -- fixture
)
from workflow import state_reader
from workflow.services import get_available_transitions, outdate


@pytest.fixture
def env(contract_env) -> ContractEnv:  # noqa: F811
    return contract_env


def _safe_target(env: ContractEnv, item_type: str, item_id: UUID) -> str:
    available = get_available_transitions(item_id, item_type, env.workspace.id)
    gated = {"approved", "verified", "freigegeben", "blocked"}
    for transition in available.transitions:
        if not transition.signature_gate and transition.to_state.casefold() not in gated:
            return transition.to_state
    raise AssertionError(f"{item_type}: no transition to probe")


def _warning(detail: str = "Careful") -> dict:
    return {"code": "RULE_WARNING", "detail": detail, "rule": RULE_NAME}


# ---------------------------------------------------------------------------
# Transition: warn + block
# ---------------------------------------------------------------------------


def test_transition_warn_appears_in_rest_warnings(env: ContractEnv) -> None:
    item = env.item("Requirement")
    env.arm()
    available = get_available_transitions(item.id, "Requirement", env.workspace.id)
    target = _safe_target(env, "Requirement", item.id)
    env.transition_rule(
        "Requirement",
        [{"type": "warn", "text": "Careful"}],
        to=target,
        source=available.current_state,
    )
    response = env.rest(
        "post",
        f"requirements/{item.id}/transitions/",
        {"target_state": target, "change_reason": "go"},
    )
    assert response.status_code == 200, response.content
    body = response.json()
    assert body["warnings"] == [_warning()]
    # The entity fields of the transition envelope are unchanged.
    assert body["id"] == str(item.id)
    assert body["new_state"] == target
    assert body["requirement"]["id"] == str(item.id)


def test_transition_warn_appears_in_mcp_warnings(env: ContractEnv) -> None:
    item = env.item("Requirement")
    env.arm()
    available = get_available_transitions(item.id, "Requirement", env.workspace.id)
    target = _safe_target(env, "Requirement", item.id)
    env.transition_rule(
        "Requirement",
        [{"type": "warn", "text": "Careful"}],
        to=target,
        source=available.current_state,
    )
    result = env.mcp(
        "artifact.transition",
        artifact_id=str(item.artifact_id),
        item_type="Requirement",
        target_state=target,
        change_reason="go",
    )
    assert result.success, result.message
    assert result.data["warnings"] == [_warning()]


@pytest.mark.parametrize("adapter", ["rest", "mcp"])
def test_transition_block_returns_400_and_leaves_the_state_unchanged(
    env: ContractEnv, adapter: str
) -> None:
    item = env.item("Requirement")
    env.arm()
    available = get_available_transitions(item.id, "Requirement", env.workspace.id)
    target = _safe_target(env, "Requirement", item.id)
    env.transition_rule(
        "Requirement",
        [{"type": "block", "text": "Not like this"}],
        to=target,
        source=available.current_state,
    )
    before = env.stored()
    if adapter == "rest":
        response = env.rest(
            "post",
            f"requirements/{item.id}/transitions/",
            {"target_state": target, "change_reason": "go"},
        )
        assert response.status_code == 400, response.content
        error = response.json()["error"]
        assert error["code"] == "RULE_BLOCKED"
        assert error["details"] == {"rule_name": RULE_NAME}
        assert RULE_NAME in error["message"]
    else:
        result = env.mcp(
            "artifact.transition",
            artifact_id=str(item.artifact_id),
            item_type="Requirement",
            target_state=target,
            change_reason="go",
        )
        assert not result.success
        assert result.error_code == "RULE_BLOCKED"
        assert result.details == {"rule_name": RULE_NAME}
        assert RULE_NAME in result.message
    env.arm()
    assert env.stored() == before
    assert state_reader.current_state("Requirement", item.id) == available.current_state


# ---------------------------------------------------------------------------
# outdate / reactivate count as transitions
# ---------------------------------------------------------------------------


def test_outdate_runs_transition_rules_and_block_rolls_back(env: ContractEnv) -> None:
    item = env.item("Requirement")
    env.arm()
    env.transition_rule(
        "Requirement", [{"type": "block", "text": "Not like this"}], to="outdated"
    )
    before = env.stored()
    response = env.rest("delete", f"requirements/{item.id}/")
    assert response.status_code == 400, response.content
    assert response.json()["error"]["code"] == "RULE_BLOCKED"
    assert response.json()["error"]["details"] == {"rule_name": RULE_NAME}
    env.arm()
    assert env.stored() == before
    assert Artifact.objects.get(id=item.artifact_id).lifecycle_status == "active"


def test_reactivate_warn_appears_in_warnings(env: ContractEnv) -> None:
    item = env.item("Requirement")
    env.arm()
    initial = state_reader.current_state("Requirement", item.id) or "draft"
    outdate(item.id, "Requirement", env.workspace.id, env.ctx, reason="old")
    env.arm()
    env.transition_rule(
        "Requirement",
        [{"type": "warn", "text": "Careful"}],
        to=initial,
        source="outdated",
    )
    response = env.rest("post", f"requirements/{item.id}/reactivate/", {})
    assert response.status_code == 200, response.content
    body = response.json()
    assert body["warnings"] == [_warning()]
    assert body["id"] == str(item.id)
    assert body["previous_state"] == "outdated"
    env.arm()
    assert Artifact.objects.get(id=item.artifact_id).lifecycle_status == "active"


# ---------------------------------------------------------------------------
# create / update warnings, absence on GET and on clean writes
# ---------------------------------------------------------------------------


def test_create_and_update_carry_rule_warnings(env: ContractEnv) -> None:
    env.rule("Requirement", [{"type": "warn", "text": "Careful"}], "title")
    created = env.rest(
        "post",
        "requirements/",
        {"workspace_id": str(env.workspace.id), "title": "Created"},
    )
    assert created.status_code == 201, created.content
    created_body = created.json()
    assert created_body["warnings"] == [_warning()]
    assert created_body["id"]

    updated = env.rest(
        "patch",
        f"requirements/{created_body['id']}/",
        {"title": "Updated"},
    )
    assert updated.status_code == 200, updated.content
    updated_body = updated.json()
    assert updated_body["warnings"] == [_warning()]
    assert updated_body["id"] == created_body["id"]

    detail = env.rest("get", f"requirements/{created_body['id']}/")
    assert detail.status_code == 200
    assert "warnings" not in detail.json()


def test_write_without_a_warning_has_no_warnings_key(env: ContractEnv) -> None:
    created = env.rest(
        "post",
        "requirements/",
        {"workspace_id": str(env.workspace.id), "title": "Clean"},
    )
    assert created.status_code == 201, created.content
    assert "warnings" not in created.json()
    updated = env.rest(
        "patch", f"requirements/{created.json()['id']}/", {"title": "Clean 2"}
    )
    assert updated.status_code == 200, updated.content
    assert "warnings" not in updated.json()

    item = env.item("Requirement")
    env.arm()
    target = _safe_target(env, "Requirement", item.id)
    transitioned = env.rest(
        "post",
        f"requirements/{item.id}/transitions/",
        {"target_state": target, "change_reason": "go"},
    )
    assert transitioned.status_code == 200, transitioned.content
    assert "warnings" not in transitioned.json()

    mcp_clean = env.mcp(
        "requirement.update", id=str(item.id), data={"title": "MCP clean"}
    )
    assert mcp_clean.success, mcp_clean.message
    assert "warnings" not in mcp_clean.data


def test_mcp_write_response_contains_rule_warnings(env: ContractEnv) -> None:
    item = env.item("Requirement")
    env.arm()
    env.rule("Requirement", [{"type": "warn", "text": "Careful"}], "title")
    result = env.mcp(
        "requirement.update", id=str(item.id), data={"title": "After"}
    )
    assert result.success, result.message
    assert result.data["warnings"] == [_warning()]
    assert result.data["requirement"]["id"] == str(item.id)


def test_transition_comment_is_created_through_the_system_path(
    env: ContractEnv,
) -> None:
    item = env.item("Requirement")
    env.arm()
    available = get_available_transitions(item.id, "Requirement", env.workspace.id)
    target = _safe_target(env, "Requirement", item.id)
    rule = env.transition_rule(
        "Requirement",
        [{"type": "add_comment", "text": "Look here"}],
        to=target,
        source=available.current_state,
    )
    response = env.rest(
        "post",
        f"requirements/{item.id}/transitions/",
        {"target_state": target, "change_reason": "go"},
    )
    assert response.status_code == 200, response.content
    env.arm()
    comment = Comment.objects.get(artifact_id=item.artifact_id)
    assert (comment.text, comment.rule_key, comment.author) == (
        "Look here",
        rule.key,
        None,
    )


def test_main_goal_approve_maps_rule_blocked(env: ContractEnv) -> None:
    item = env.item("MainGoal")
    env.arm()
    env.transition_rule(
        "MainGoal", [{"type": "block", "text": "Not like this"}], to="Freigegeben"
    )
    response = env.rest(
        "post", f"main-goals/{item.id}/approve/", {"change_reason": "go"}
    )
    assert response.status_code == 400, response.content
    error = response.json()["error"]
    assert error["code"] == "RULE_BLOCKED"
    assert error["details"] == {"rule_name": RULE_NAME}


def test_rest_bulk_update_and_bulk_transition_return_warnings(
    env: ContractEnv,
) -> None:
    item = env.item("Requirement")
    env.arm()
    env.rule("Requirement", [{"type": "warn", "text": "Careful"}], "title")
    updated = env.rest(
        "patch",
        "artifacts/bulk-update/",
        {
            "workspace_id": str(env.workspace.id),
            "entries": [
                {
                    "artifact_id": str(item.artifact_id),
                    "expected_version": item.version,
                    "fields": {"title": "Bulk"},
                }
            ],
        },
    )
    assert updated.status_code == 200, updated.content
    assert updated.json()["warnings"] == [_warning()]

    env.arm()
    item2 = env.item("Risk")
    env.arm()
    target = _safe_target(env, "Risk", item2.id)
    env.transition_rule(
        "Risk",
        [{"type": "warn", "text": "Careful"}],
        to=target,
    )
    transitioned = env.rest(
        "post",
        "artifacts/bulk-transition/",
        {
            "item_type": "Risk",
            "ids": [str(item2.artifact_id)],
            "to_state": target,
            "change_reason": "go",
        },
    )
    assert transitioned.status_code == 200, transitioned.content
    assert transitioned.json()["warnings"] == [_warning()]


def test_rest_release_returns_warnings(env: ContractEnv) -> None:
    item = env.item(
        "Requirement",
        description="Described",
        acceptance_criteria="It works",
    )
    env.arm()
    approved = env.rest(
        "post",
        f"requirements/{item.id}/transitions/",
        {"target_state": "approved", "change_reason": "go"},
    )
    assert approved.status_code == 200, approved.content
    env.arm()
    env.transition_rule(
        "Requirement", [{"type": "warn", "text": "Careful"}], to="released"
    )
    released = env.rest(
        "post",
        f"requirements/{item.id}/release/",
        {"change_reason": "release"},
    )
    assert released.status_code == 200, released.content
    body = released.json()
    assert body["requirement_id"] == str(item.id)
    assert body["warnings"] == [_warning()]


def test_mcp_review_decisions_map_rule_blocked(env: ContractEnv) -> None:
    from application.review_queue_service import resolve_approval_target
    from workflow.services import get_workflow_json

    risk = env.item("Risk")
    env.arm()
    available = get_available_transitions(risk.id, "Risk", env.workspace.id)
    target = resolve_approval_target(
        current_state=available.current_state,
        transitions=available.transitions,
        workflow_json=get_workflow_json(env.workspace.id, "Risk"),
    )
    assert target is not None
    approve_rule = env.transition_rule(
        "Risk", [{"type": "block", "text": "Not like this"}], to=target
    )
    approved = env.mcp(
        "review.approve",
        item_id=str(risk.id),
        item_type="Risk",
        workspace_id=str(env.workspace.id),
        change_reason="go",
    )
    assert not approved.success
    assert approved.error_code == "RULE_BLOCKED"
    assert approved.details == {"rule_name": RULE_NAME}
    approve_rule.delete()
    env.arm()
    reject_rule = env.transition_rule(
        "Risk", [{"type": "block", "text": "Not like this"}], to="outdated"
    )
    rejected = env.mcp(
        "review.reject",
        item_id=str(risk.id),
        item_type="Risk",
        workspace_id=str(env.workspace.id),
    )
    assert not rejected.success
    assert rejected.error_code == "RULE_BLOCKED"
    assert rejected.details == {"rule_name": RULE_NAME}
    reject_rule.delete()


def test_mcp_bulk_transition_maps_rule_blocked_per_item(env: ContractEnv) -> None:
    item = env.item("Requirement")
    env.arm()
    target = _safe_target(env, "Requirement", item.id)
    env.transition_rule(
        "Requirement",
        [{"type": "block", "text": "Not like this"}],
        to=target,
    )
    result = env.mcp(
        "artifact.bulk_transition",
        ids=[str(item.artifact_id)],
        item_type="Requirement",
        to_state=target,
        change_reason="go",
    )
    # Partial success contract: the tool answers ok and reports the refused row.
    assert result.success, result.message
    assert result.data["transitioned"] == []
    (failure,) = result.data["failed"]
    assert failure["code"] == "RULE_BLOCKED"
    assert failure["details"] == {"rule_name": RULE_NAME}


def test_get_never_contains_rule_warnings(env: ContractEnv) -> None:
    item = env.item("Requirement")
    env.arm()
    detail = env.rest("get", f"requirements/{item.id}/")
    assert detail.status_code == 200
    assert "warnings" not in detail.json()
    listed = env.rest(
        "get", f"requirements/?workspace_id={env.workspace.id}"
    )
    assert listed.status_code == 200
    for row in listed.json()["results"]:
        assert "warnings" not in row
