"""#2503 (second half): the transition surface PREDICTS separation of duties.

Before this, a client had to spend a call to learn something the server already
knew: the requestor of a change request opening the CCB decision edges saw
``approved`` / ``rejected`` as ordinary moves, POSTed one, and got a **403**
(``details.reason == "separation_of_duties"``). The transition payload now
carries ``allowed``/``reason`` per entry, so the refusal is predictable without
losing the information that the edge exists.

What is pinned here:

* the **requestor** sees the decision as ``allowed: false`` with
  ``reason: "separation_of_duties"`` — and the real transition of that same
  actor really is refused (prediction == refusal, no drift);
* a **different approver** sees it as allowed;
* the **admin override** and the **assigned reviewer** behave exactly like the
  gate: every actor's prediction is compared against
  ``change_impact_gate.separation_of_duties`` itself, so a future change to the
  rule cannot silently leave the preview behind;
* a **non-decision** transition (``draft -> submitted``) is unchanged;
* the reason is on the **wire** (REST ``GET .../transitions/``), not only in the
  service payload the MCP twin shares.

The gate keeps its single implementation: this module asserts *parity* with
``separation_of_duties``; it does not restate the rule.
"""
from __future__ import annotations

from uuid import uuid4

import pytest
from rest_framework.test import APIClient

from application.artifact_lifecycle_service import ArtifactLifecycleService
from application.base import PermissionDeniedError
from application.change_impact_gate import (
    predict_separation_of_duties,
    separation_of_duties,
)
from application.change_request_service import ChangeRequestService
from application.models import ChangeRequest
from persistence.models import User
from persistence.tests.factories import (
    active_tenant,
    ctx_for_user,
    make_user,
    make_workspace,
)
from workflow.models import WorkflowItemState
from workflow.services import create_default_workflow

from ._change_impact_gate_helpers import GateEnv, gate_env

pytestmark = pytest.mark.django_db

_PASSWORD = "hunter2pass-sod-predict"


def _set_state(cr_id, state: str) -> None:
    """Move the CR to *state* directly: this suite is about the READ surface."""
    WorkflowItemState.objects.filter(item_id=cr_id, item_type="ChangeRequest").update(
        current_state=state
    )


def _entries(env: GateEnv, ctx) -> dict[str, dict]:
    """``{target_state: entry}`` from the payload the MCP twin returns."""
    payload = ArtifactLifecycleService().available_transitions(
        env.cr.artifact_id, ctx
    )
    return {row["target_state"]: row for row in payload["allowed_transitions"]}


# ---------------------------------------------------------------------------
# (a) the requestor: visible, refused, and refused for the stated reason
# ---------------------------------------------------------------------------


def test_requestor_sees_the_decision_as_not_allowed() -> None:
    """The requestor is told up front, and the 403 it predicts is real."""
    with gate_env() as env:
        _set_state(env.cr.id, "under_review")

        approved = _entries(env, env.ctx)["approved"]

        assert approved["allowed"] is False
        assert approved["reason"] == "separation_of_duties"
        # Prediction == refusal: the same actor taking the same edge is denied.
        with pytest.raises(PermissionDeniedError):
            ChangeRequestService().transition_status(
                env.cr.id,
                "approved",
                env.ctx,
                change_reason="approving my own change request",
            )


# ---------------------------------------------------------------------------
# (b) a different approver: allowed
# ---------------------------------------------------------------------------


def test_another_approver_sees_the_decision_as_allowed() -> None:
    with gate_env() as env:
        _set_state(env.cr.id, "under_review")
        approver = ctx_for_user(
            env.tenant,
            make_user(env.tenant),
            workspace=env.workspace,
            roles=("approver",),
        )

        approved = _entries(env, approver)["approved"]

        assert approved["allowed"] is True
        assert approved["reason"] is None


# ---------------------------------------------------------------------------
# (c) admin override / assigned reviewer: exactly the gate, never a second rule
# ---------------------------------------------------------------------------


def test_admin_override_and_assigned_reviewer_match_the_gate() -> None:
    """Parity with ``separation_of_duties`` for every carrier, plus the names."""
    with gate_env() as env:
        _set_state(env.cr.id, "under_review")
        reviewer_user = make_user(env.tenant)
        assigned_reviewer = ctx_for_user(
            env.tenant,
            reviewer_user,
            workspace=env.workspace,
            roles=("approver",),
        )
        ChangeRequest.objects.filter(id=env.cr.id).update(
            assigned_reviewer_id=reviewer_user.id
        )
        env.cr.refresh_from_db(fields=["assigned_reviewer_id"])
        stranger = ctx_for_user(
            env.tenant,
            make_user(env.tenant),
            workspace=env.workspace,
            roles=("approver",),
        )
        admin = ctx_for_user(
            env.tenant,
            make_user(env.tenant),
            workspace=env.workspace,
            roles=("approver", "admin"),
        )

        for actor in (env.ctx, stranger, assigned_reviewer, admin):
            predicted = _entries(env, actor)["approved"]
            verdict = separation_of_duties(
                env.cr, to_state="approved", actor=actor
            )
            assert predicted["allowed"] is (verdict is None)
            expected_reason = verdict.details["reason"] if verdict else None
            assert predicted["reason"] == expected_reason

        # Named expectations, so the parity loop cannot pass by both sides
        # being wrong in the same direction.
        assert _entries(env, assigned_reviewer)["approved"]["allowed"] is True
        assert _entries(env, admin)["approved"]["allowed"] is True
        assert _entries(env, stranger)["approved"]["allowed"] is False

        # The admin override survives the *other* actor carrier too (the
        # validator passes its own request object with ``user_roles``), which is
        # the drift this test exists to prevent.
        request_carrier = type(
            "RequestCarrier",
            (),
            {"user_id": uuid4(), "user_roles": ("approver", "admin")},
        )()
        assert (
            predict_separation_of_duties(
                item_type="ChangeRequest",
                item_id=env.cr.id,
                to_states=["approved"],
                actor=request_carrier,
            )
            == {}
        )


# ---------------------------------------------------------------------------
# (d) non-decision transitions are untouched
# ---------------------------------------------------------------------------


def test_non_decision_transitions_are_unchanged() -> None:
    """A normal edge keeps its shape: allowed, no reason, still listed."""
    with gate_env() as env:
        draft_entries = _entries(env, env.ctx)

        assert set(draft_entries) == {"submitted"}
        assert draft_entries["submitted"]["allowed"] is True
        assert draft_entries["submitted"]["reason"] is None
        # The pre-existing gate flags are untouched by the additive keys.
        assert draft_entries["submitted"]["requires_change_reason"] is True
        assert draft_entries["submitted"]["signature_gate"] is False


def test_a_non_decision_edge_on_an_approver_is_allowed() -> None:
    """``submitted -> under_review`` is not a CCB decision, so SoD is silent."""
    with gate_env() as env:
        _set_state(env.cr.id, "submitted")
        approver = ctx_for_user(
            env.tenant,
            make_user(env.tenant),
            workspace=env.workspace,
            roles=("approver",),
        )

        entries = _entries(env, approver)

        # The stock ccb_approval graph has exactly one edge out of "submitted".
        assert set(entries) == {"under_review"}
        assert entries["under_review"]["allowed"] is True
        assert entries["under_review"]["reason"] is None


def test_a_non_change_request_type_predicts_nothing() -> None:
    """Only ChangeRequest carries the columns the rule reads."""
    assert (
        predict_separation_of_duties(
            item_type="Requirement",
            item_id=uuid4(),
            to_states=["in_review", "approved"],
            actor=None,
        )
        == {}
    )


# ---------------------------------------------------------------------------
# The wire: REST GET .../transitions/ carries the same answer
# ---------------------------------------------------------------------------


def _login(user: User) -> APIClient:
    client = APIClient()
    login = client.post(
        "/api/v1/auth/login/",
        {"username": user.username, "password": _PASSWORD},
        format="json",
    )
    assert login.status_code == 200, login.content
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {login.json()['token']}")
    return client


def test_rest_transitions_predicts_the_403_the_requestor_would_get() -> None:
    """The REST payload, not just the service payload, names the refusal."""
    with active_tenant() as tenant:
        workspace = make_workspace(
            tenant, name="SoD preview WS", preset={"name": "extended"}
        )
        create_default_workflow(
            workspace_id=workspace.id,
            preset="ccb_approval",
            item_type="ChangeRequest",
            tenant_id=tenant.id,
        )
        requestor = make_user(tenant)
        requestor.set_password(_PASSWORD)
        requestor.save(update_fields=["password"])
        # The requestor also holds the approver role: only then does the role
        # gate let the POST reach the SoD rule, which is the conflict the CCB
        # rule exists for (and the only configuration in which the 403 is about
        # separation of duties rather than about a missing role).
        ctx = ctx_for_user(
            tenant,
            requestor,
            workspace=workspace,
            roles=("editor", "approver"),
        )
        cr = ChangeRequestService().create_change_request(
            workspace_id=workspace.id,
            title="SoD preview subject",
            ctx=ctx,
            description="exactly one decision edge is predicted",
            change_reason="preview reason",
        )
        _set_state(cr.id, "under_review")

        client = _login(requestor)
        response = client.get(f"/api/v1/change-requests/{cr.id}/transitions/")

        assert response.status_code == 200, response.content
        rows = {row["target_state"]: row for row in response.json()["allowed_transitions"]}
        assert rows["approved"]["allowed"] is False
        assert rows["approved"]["reason"] == "separation_of_duties"
        # Both decision edges are decisions, so both are predicted.
        assert rows["rejected"]["allowed"] is False
        assert rows["rejected"]["reason"] == "separation_of_duties"

        # The prediction is not cosmetic: the POST answers the 403 it announced.
        # (The 403 body itself carries no structured ``details`` -- the facade's
        # ROLE_NOT_ALLOWED remap drops them -- which is exactly why the preview
        # has to name the reason.)
        denied = client.post(
            f"/api/v1/change-requests/{cr.id}/transitions/",
            {"target_state": "approved", "change_reason": "self approval"},
            format="json",
        )
        assert denied.status_code == 403, denied.content
