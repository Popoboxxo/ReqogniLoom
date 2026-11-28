"""S5.2b — the change-set freeze from the workflow's freeze edge on.

Spec 2026-11-28 §4.5 "Change-Set-Stabilität": from ``submitted`` on the change
set is frozen; ``set_affected_items``, the ``affected_item_ids=`` PATCH and
``update_affected_item`` answer ``CHANGE_SET_FROZEN`` (409). Before submit all
three work. The freeze edge is read from the definition's
``change_set_freeze`` marker — no state name is hard-coded.

Also pins that the pre-existing ``_enforce_affected_items_recorded`` defence
line is still in place.
"""
from __future__ import annotations

import pytest

from application.base import ChangeImpactGateError, ChangeSetFrozenError, ValidationError
from application.change_request_service import ChangeRequestService

from ._change_impact_gate_helpers import add_affected, analyze, gate_env, make_artifact

pytestmark = pytest.mark.django_db


def _submit(env) -> None:
    analyze(env)
    ChangeRequestService().transition_status(
        env.cr.id, "submitted", env.ctx, change_reason="submit it"
    )


# ---------------------------------------------------------------------------
# Before submit — all write paths work
# ---------------------------------------------------------------------------


def test_affected_items_are_writable_before_submit() -> None:
    with gate_env() as env:
        root = make_artifact(env, "root")
        add_affected(env, root)
        other = make_artifact(env, "other")

        # set_affected_items
        rows = ChangeRequestService().set_affected_items(
            env.cr.id, [root.id, other.id], env.ctx
        )
        assert {row.item_id for row in rows} == {str(root.id), str(other.id)}

        # update_affected_item
        row = ChangeRequestService().update_affected_item(
            env.cr.id, root.id, env.ctx, rationale="initial scope"
        )
        assert row.rationale == "initial scope"

        # affected_item_ids= PATCH
        updated = ChangeRequestService().update_change_request(
            env.cr.id, env.ctx, affected_item_ids=[root.id]
        )
        assert updated.id == env.cr.id


# ---------------------------------------------------------------------------
# After submit — every change-set write is frozen
# ---------------------------------------------------------------------------


def test_set_affected_items_is_frozen_after_submit() -> None:
    with gate_env() as env:
        root = make_artifact(env, "root")
        add_affected(env, root)
        _submit(env)

        with pytest.raises(ChangeSetFrozenError) as excinfo:
            ChangeRequestService().set_affected_items(
                env.cr.id, [root.id, make_artifact(env, "late").id], env.ctx
            )
        assert excinfo.value.http_status == 409
        assert excinfo.value.error_code == "CHANGE_SET_FROZEN"


def test_affected_item_ids_patch_is_frozen_after_submit() -> None:
    with gate_env() as env:
        root = make_artifact(env, "root")
        add_affected(env, root)
        _submit(env)

        with pytest.raises(ChangeSetFrozenError):
            ChangeRequestService().update_change_request(
                env.cr.id, env.ctx, affected_item_ids=[]
            )


def test_update_affected_item_is_frozen_after_submit() -> None:
    with gate_env() as env:
        root = make_artifact(env, "root")
        add_affected(env, root)
        _submit(env)

        with pytest.raises(ChangeSetFrozenError):
            ChangeRequestService().update_affected_item(
                env.cr.id, root.id, env.ctx, rationale="too late"
            )


def test_non_change_set_update_stays_possible_after_submit() -> None:
    with gate_env() as env:
        add_affected(env, make_artifact(env, "root"))
        _submit(env)

        updated = ChangeRequestService().update_change_request(
            env.cr.id, env.ctx, title="Clarified title"
        )
        assert updated.title == "Clarified title"


# ---------------------------------------------------------------------------
# Defence line stays in place
# ---------------------------------------------------------------------------


def test_affected_items_required_for_approval_still_enforced() -> None:
    with gate_env() as env:
        from application.models import ChangeRequest as CRModel

        cr = CRModel.objects.get(id=env.cr.id)
        with pytest.raises(ValidationError) as excinfo:
            ChangeRequestService._enforce_affected_items_recorded(
                cr=cr, target_status="approved"
            )
        assert not isinstance(excinfo.value, ChangeImpactGateError)
        assert "affected items" in str(excinfo.value)
