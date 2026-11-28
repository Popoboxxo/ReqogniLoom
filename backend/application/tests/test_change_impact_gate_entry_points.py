"""S5.2b — gate parity across the five transition entry points (plan S5.9).

The gate lives in the ``TransitionValidator``, so every route that reaches the
workflow engine must answer the *same* refusal — and one route must not be able
to bypass it. This suite drives each entry point at the layer the route actually
calls:

===============  ==================================================
route            exercised through
===============  ==================================================
``/transition/``      ``ChangeRequestService.transition_status``
``/transitions/``     ``WorkflowFacade.transition``
``review.approve``    ``ReviewToolGroup.execute_tool``
submit_for_review     ``ChangeRequestToolGroup.execute_tool``
bulk_transition       ``BulkUpdateService.bulk_transition``
===============  ==================================================
"""
from __future__ import annotations

import pytest

from application.base import ChangeImpactMissingError
from application.bulk_update_service import BulkUpdateService
from application.change_request_service import ChangeRequestService
from application.workflow_facade import WorkflowFacade
from mcp_server.tools.change_request import ChangeRequestToolGroup
from mcp_server.tools.review import ReviewToolGroup
from persistence.tests.factories import ctx_for_user, make_user
from workflow.models import WorkflowItemState

from ._change_impact_gate_helpers import add_affected, analyze, gate_env, make_artifact

pytestmark = pytest.mark.django_db

_API_KEY = "reqlo_testkey_impact_gate_parity"


def _set_state(cr_id, state: str) -> None:
    WorkflowItemState.objects.filter(
        item_id=cr_id, item_type="ChangeRequest"
    ).update(current_state=state)


# ---------------------------------------------------------------------------
# Block case — every entry point answers CHANGE_IMPACT_MISSING
# ---------------------------------------------------------------------------


def test_slash_transition_route_blocks() -> None:
    with gate_env() as env:
        add_affected(env, make_artifact(env, "root"))

        with pytest.raises(ChangeImpactMissingError) as excinfo:
            ChangeRequestService().transition_status(
                env.cr.id,
                "submitted",
                env.ctx,
                change_reason="submit it",
            )
        assert excinfo.value.error_code == "CHANGE_IMPACT_MISSING"


def test_slash_transitions_route_blocks() -> None:
    with gate_env() as env:
        add_affected(env, make_artifact(env, "root"))

        with pytest.raises(ChangeImpactMissingError) as excinfo:
            WorkflowFacade().transition(
                env.cr.id,
                "submitted",
                "submit it",
                env.ctx,
                item_type="ChangeRequest",
                workspace_id=env.workspace.id,
            )
        assert excinfo.value.error_code == "CHANGE_IMPACT_MISSING"


def test_review_approve_blocks_on_the_refresh_edge() -> None:
    with gate_env() as env:
        add_affected(env, make_artifact(env, "root"))
        # The approval edge is ``under_review -> approved`` (a refresh edge).
        _set_state(env.cr.id, "under_review")
        # A different user than the requestor: SoD is enforced on decisions.
        reviewer = ctx_for_user(
            env.tenant,
            make_user(env.tenant),
            workspace=env.workspace,
            roles=("approver", "admin"),
        )

        result = ReviewToolGroup().execute_tool(
            "review.approve",
            {
                "item_id": str(env.cr.id),
                "item_type": "ChangeRequest",
                "workspace_id": str(env.workspace.id),
                "change_reason": "approve it",
            },
            reviewer,
            _API_KEY,
        )
        assert result.success is False
        assert result.error_code == "CHANGE_IMPACT_MISSING"
        assert result.details and result.details.get("reason") == "never"


def test_submit_for_review_tool_blocks() -> None:
    with gate_env() as env:
        add_affected(env, make_artifact(env, "root"))

        result = ChangeRequestToolGroup().execute_tool(
            "change_request.submit_for_review",
            {
                "id": str(env.cr.id),
                "workspace_id": str(env.workspace.id),
                "change_reason": "submit it",
            },
            env.ctx,
            _API_KEY,
        )
        assert result.success is False
        assert result.error_code == "CHANGE_IMPACT_MISSING"


def test_bulk_transition_blocks_and_names_the_impact_code() -> None:
    with gate_env() as env:
        add_affected(env, make_artifact(env, "root"))

        result = BulkUpdateService().bulk_transition(
            env.ctx,
            "ChangeRequest",
            [env.cr.artifact_id],
            "submitted",
            "submit it",
        )
        assert result.failed
        entry = result.failed[0]
        assert entry["code"] == "VALIDATION_ERROR"
        assert entry["details"]["change_impact_code"] == "CHANGE_IMPACT_MISSING"


# ---------------------------------------------------------------------------
# Separation of duties — the admin override must survive both actor carriers
# ---------------------------------------------------------------------------


def test_sod_admin_override_works_for_the_validator_actor_carrier() -> None:
    """The admin override must read the carrier the validator actually passes.

    ``TransitionValidator`` hands the gate its own ``TransitionRequest``
    (``user_id``/``user_roles``), while services hand an ``AuthContext``
    (``active_roles``). Reading only ``active_roles`` made the mirrored SoD rule
    deny an admin that ``ChangeRequestService._enforce_separation_of_duties``
    allows — the gate evaluated the role override against an empty tuple. Both
    carriers are covered here, and the second assertion also pins the spec's
    precedence: SoD runs *before* the impact codes.
    """
    from types import SimpleNamespace
    from uuid import uuid4

    from application.change_impact_gate import EC_ROLE_DENIED
    from application.models import ChangeRequest
    from workflow.precondition_rules import EC_CHANGE_IMPACT_MISSING

    from ._change_impact_gate_helpers import evaluate

    with gate_env() as env:
        add_affected(env, make_artifact(env, "root"))
        ChangeRequest.objects.filter(id=env.cr.id).update(
            assigned_reviewer_id=uuid4()
        )
        env.cr.refresh_from_db(fields=["assigned_reviewer_id"])

        # A foreign approver (no admin role) is denied on the SoD rule.
        stranger = SimpleNamespace(user_id=uuid4(), user_roles=("approver",))
        denied = evaluate(env, to_state="approved", actor=stranger)
        assert denied is not None
        assert denied[0] == EC_ROLE_DENIED
        assert denied[2]["reason"] == "separation_of_duties"

        # An admin with the same carrier passes SoD and only then trips the
        # next gate in the precedence (no analysis exists yet).
        admin = SimpleNamespace(user_id=uuid4(), user_roles=("approver", "admin"))
        verdict = evaluate(env, to_state="approved", actor=admin)
        assert verdict is not None
        assert verdict[0] == EC_CHANGE_IMPACT_MISSING


# ---------------------------------------------------------------------------
# Green case — a fresh analysis lets the same entry point through
# ---------------------------------------------------------------------------

def test_slash_transitions_route_passes_with_a_fresh_analysis() -> None:
    with gate_env() as env:
        add_affected(env, make_artifact(env, "root"))
        analyze(env)

        result = WorkflowFacade().transition(
            env.cr.id,
            "submitted",
            "submit it",
            env.ctx,
            item_type="ChangeRequest",
            workspace_id=env.workspace.id,
        )
        assert result.new_state == "submitted"


def test_on_submit_policy_runs_the_analysis_before_the_transition() -> None:
    """``trigger=on_submit`` lets a submit-through succeed without a manual run."""
    from application.change_impact_summary import latest_completed_run
    from application.preference_service import PreferenceService

    with gate_env() as env:
        add_affected(env, make_artifact(env, "root"))
        admin = ctx_for_user(
            env.tenant,
            make_user(env.tenant),
            workspace=env.workspace,
            roles=("admin",),
        )
        PreferenceService().set_level(
            admin,
            scope="workspace",
            workspace_id=env.workspace.id,
            values={"change_impact.trigger": "on_submit"},
        )

        result = WorkflowFacade().transition(
            env.cr.id,
            "submitted",
            "submit it",
            env.ctx,
            item_type="ChangeRequest",
            workspace_id=env.workspace.id,
        )
        assert result.new_state == "submitted"

        run = latest_completed_run(env.cr.id)
        assert run is not None and run.trigger == "on_submit"
