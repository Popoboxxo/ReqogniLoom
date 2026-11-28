"""S5.2b — ``standard`` rigor neither blocks nor hints (spec §4.5, AC-6/7).

The ``structured_change_impact`` feature is enabled only on ``extended``. On
``standard`` (and ``minimal``) the gate returns ``None`` for every edge and a
ChangeRequest transitions without any analysis — and without a hint payload
(the gate has no hint channel by design).
"""
from __future__ import annotations

import pytest

from application.workflow_facade import WorkflowFacade

from ._change_impact_gate_helpers import (
    add_affected,
    evaluate,
    gate_env,
    make_artifact,
    transition_dto,
)

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize("tier", ["standard", "minimal"])
def test_gate_is_inert_below_extended(tier: str) -> None:
    with gate_env(tier=tier) as env:
        add_affected(env, make_artifact(env, "root"))

        assert evaluate(env) is None
        assert (
            evaluate(env, to_state="approved", transition=transition_dto(gate=False, refresh=True))
            is None
        )


def test_standard_transition_succeeds_without_analysis() -> None:
    with gate_env(tier="standard") as env:
        add_affected(env, make_artifact(env, "root"))

        result = WorkflowFacade().transition(
            env.cr.id,
            "submitted",
            "submit it",
            env.ctx,
            item_type="ChangeRequest",
            workspace_id=env.workspace.id,
        )
        assert result.new_state == "submitted"
