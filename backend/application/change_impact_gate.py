"""Shared structured change-impact gate (spec 2026-11-28 §4.5, plan S5.2b).

The gate is a **workflow precondition**, not a service-local check: the generic
transition routes (``/transition/``, ``/transitions/``, ``review.approve``,
``change_request.submit_for_review``, ``artifact.bulk_transition``) all funnel
through ``WorkflowFacade.transition`` -> ``workflow.services.transition`` ->
``TransitionValidator``, so a check only in ``ChangeRequestService`` would be
bypassable (design §4.5 "Gate-Verortung (Sicherheitsgrenze)").

This module owns the *mechanics*; ``workflow.precondition_rules`` owns the thin
``(code, message, details)`` adapter that ``TransitionValidator`` composes:

* roles/separation of duties and the affected-item check run first, so an
  unauthorised caller sees ``PERMISSION_DENIED`` (not an impact code);
* then the persisted run is evaluated in the spec's precedence:
  running -> incomplete (truncated) -> missing/failed -> root binding ->
  stale (fingerprint) -> open blocking findings -> summary;
* ``change_impact_refresh`` edges run the same checks as the gate edge;
* anything that cannot be resolved fails **closed**
  (``CHANGE_IMPACT_POLICY_UNAVAILABLE``), never open.

The transition transaction itself does no graph walk: freshness is a
fingerprint comparison over the stored frontier
(:meth:`ChangeImpactEngine.recheck_gate_fingerprint`).

leaf_id : COMP-AS-021
req_id  : REQ-216
"""
from __future__ import annotations

import logging
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

from django.utils import timezone

from application.change_impact_engine import ChangeImpactEngine
from application.change_impact_summary import latest_completed_run
from application.models import (
    ChangeImpactFinding,
    ChangeImpactRun,
    ChangeRequest,
    ChangeRequestAffectedItem,
)
from workflow.precondition_rules import (
    EC_CHANGE_IMPACT_INCOMPLETE,
    EC_CHANGE_IMPACT_MISSING,
    EC_CHANGE_IMPACT_OPEN_FINDINGS,
    EC_CHANGE_IMPACT_POLICY_UNAVAILABLE,
    EC_CHANGE_IMPACT_RUNNING,
    EC_CHANGE_IMPACT_STALE,
)

logger = logging.getLogger(__name__)

#: Re-used verbatim by ``workflow_facade._remap_workflow_exc`` to answer 403
#: ``PERMISSION_DENIED`` for a separation-of-duties violation (same value as
#: ``workflow.transition_validator.EC_ROLE_NOT_ALLOWED``).
EC_ROLE_DENIED = "ROLE_NOT_ALLOWED"

#: Feature key (mirrors ``presets.registry.FEATURE_STRUCTURED_CHANGE_IMPACT``).
FEATURE_STRUCTURED_CHANGE_IMPACT = "structured_change_impact"

#: SoD is gated on the same preset feature the existing service check uses.
FEATURE_APPROVAL_WORKFLOWS = "approval_workflows"

#: CCB states a board actually *decides* — SoD (requestor != approver) applies
#: only there (ISO 15288 §6.4.3); submitting one's own draft is normal.
CCB_DECISION_STATES = frozenset({"approved", "rejected"})


@dataclass(frozen=True)
class GateVerdict:
    """One gate refusal: stable code, human message and machine details."""

    code: str
    message: str
    details: dict[str, Any]


def _truncation_waiver_valid(
    cr: ChangeRequest, run: ChangeImpactRun, *, now: datetime
) -> bool:
    """Return whether *cr* carries a valid, unexpired waiver for *run*.

    Spec §4.5: ``truncation_waiver_by IS NULL`` counts as **not acknowledged**,
    the waiver must name the very run it waives, and an expired waiver blocks
    again.
    """
    if cr.truncation_waiver_run_id != run.id:
        return False
    if cr.truncation_waiver_by_id is None:
        return False
    expires_at = cr.truncation_waiver_expires_at
    return expires_at is not None and expires_at > now


def _actor_roles(actor: Any) -> tuple[str, ...]:
    """Return the acting principal's effective roles, whatever carrier it is.

    The gate is reachable from two seams: services pass an ``AuthContext``
    (``active_roles``), while ``TransitionValidator`` passes its own
    ``TransitionRequest`` (``user_roles``). The canonical SoD rule in
    ``ChangeRequestService`` reads ``ctx.active_roles``; reading only that here
    silently disabled the admin override on the validator path and denied an
    admin where the mirrored rule allows it (proven by
    ``test_admin_may_override_the_assigned_reviewer``).
    """
    roles = getattr(actor, "active_roles", None)
    if roles is None:
        roles = getattr(actor, "user_roles", None)
    return tuple(roles or ())


def separation_of_duties(
    cr: ChangeRequest, *, to_state: str, actor: Any
) -> GateVerdict | None:
    """Enforce the existing CCB SoD rule (requestor must not decide).

    Mirrors ``ChangeRequestService._enforce_separation_of_duties`` exactly
    (same feature gate, same decision-state scope, same admin override for an
    assigned reviewer). Kept here so ``/transitions/`` and the other generic
    routes cannot bypass it.

    Public since #2503: the *transition preview*
    (``predict_separation_of_duties``) must ask this very rule instead of
    restating it, otherwise the advertised reason and the refusal drift apart.
    """
    if (to_state or "").strip().lower() not in CCB_DECISION_STATES:
        return None
    from application.preset_policy_service import get_preset_policy_service

    policy = get_preset_policy_service()
    if not policy.is_feature_enabled(
        str(cr.workspace_id), FEATURE_APPROVAL_WORKFLOWS
    ):
        return None

    actor_id = getattr(actor, "user_id", None)
    if actor_id is None:
        return None

    requestor_id = getattr(cr, "requestor_id", None)
    if requestor_id is not None and str(actor_id) == str(requestor_id):
        return GateVerdict(
            code=EC_ROLE_DENIED,
            message=(
                "Separation of duties: the requestor of a change request must "
                f"not decide it (target state '{to_state}'). A different CCB "
                "member with the 'approver' role has to act."
            ),
            details={"reason": "separation_of_duties"},
        )

    reviewer_id = getattr(cr, "assigned_reviewer_id", None)
    if reviewer_id is not None and str(actor_id) != str(reviewer_id):
        if not any(str(role).lower() == "admin" for role in _actor_roles(actor)):
            return GateVerdict(
                code=EC_ROLE_DENIED,
                message=(
                    f"Change request is assigned to reviewer {reviewer_id}; "
                    "only that reviewer or a user with the 'admin' role may "
                    f"set it to '{to_state}'."
                ),
                details={"reason": "separation_of_duties"},
            )
    return None


def predict_separation_of_duties(
    *,
    item_type: str,
    item_id: Any,
    to_states: Iterable[str],
    actor: Any,
) -> dict[str, str]:
    """#2503: which of *to_states* the SoD rule will refuse, and why.

    The transition surface must not make a client spend a call to learn
    something it can be told up front: take a CCB decision as the requestor and
    ``ChangeRequestService.transition_status`` answers **403**
    (``details.reason == "separation_of_duties"``, see the gate at
    :func:`separation_of_duties`). This asks the SAME rule instead of restating
    it, so the advertised answer cannot drift from the refusal — the
    ``approval_workflows`` rigor gate and the admin override for an assigned
    reviewer included.

    Deliberately reports the refused state instead of dropping it: a client has
    to see that the decision exists and *why* it is not available to this actor,
    otherwise the workflow looks as if the edge were missing from the graph.

    Only ``ChangeRequest`` carries the columns the rule reads; every other
    artifact type answers ``{}`` ("nothing predicted").

    Scope note: the rule is gated on ``approval_workflows`` (extended tier),
    exactly like ``ChangeRequestService._enforce_separation_of_duties``. On a
    hand-configured workspace where ``approval_workflows`` is on but
    ``structured_change_impact`` is off, the CR's own ``/transition/`` route
    still refuses this move while the generic ``/transitions/`` POST would not
    re-check it (``evaluate_change_impact_gate`` returns early when the impact
    feature is off). The preview follows the *rule*, not one route: announcing
    ``allowed`` for a move the CCB rule forbids is the worse error, and the
    stock tiers never diverge (``extended`` enables both).

    Args:
        item_type: Type of the item the transitions belong to.
        item_id: The ENTITY id — the ``ChangeRequest`` primary key, not the
            backing ``Artifact`` id (the rule reads ``requestor_id`` and
            ``assigned_reviewer_id`` off the entity row).
        to_states: Candidate target states of the transition surface.
        actor: ``AuthContext`` or ``TransitionRequest``; both carriers are read
            by :func:`_actor_roles`, so a user and an API-key/agent principal
            are treated exactly like the refusal treats them.

    Returns:
        ``{target_state: reason}`` for every state the rule refuses. A state
        missing from the mapping is not blocked by separation of duties.
    """
    if item_type != "ChangeRequest":
        return {}
    # Not a ``get_object_or_404``: the transition list is a read, and an id
    # with no ChangeRequest row behind it simply has nothing to predict
    # (``evaluate_change_impact_gate`` treats a missing CR the same way).
    cr = ChangeRequest.objects.filter(id=item_id).first()
    if cr is None:
        return {}

    blocked: dict[str, str] = {}
    for to_state in to_states:
        verdict = separation_of_duties(cr, to_state=to_state, actor=actor)
        if verdict is not None:
            blocked[str(to_state)] = str(
                verdict.details.get("reason") or verdict.code
            )
    return blocked


def evaluate_change_impact_gate(
    *,
    workspace_id: UUID | str,
    item_id: UUID,
    from_state: str,
    to_state: str,
    transition: Any,
    actor: Any = None,
) -> GateVerdict | None:
    """Evaluate the structured change-impact gate for one transition.

    Only called by ``TransitionValidator`` when the matched transition carries
    ``change_impact_gate`` or ``change_impact_refresh``. Returns ``None`` when
    the gate is satisfied (or the feature is off for this workspace), otherwise
    the first refusal in the spec's precedence.

    Args:
        workspace_id: Workspace of the change request.
        item_id: ChangeRequest primary key.
        from_state: Current workflow state (for messages/context).
        to_state: Requested target state (drives SoD scope).
        transition: Matched ``TransitionDefinitionDTO`` (marker carrier).
        actor: Validator request (``user_id``/``active_roles``), or ``None``.
    """
    try:
        from presets.services import structured_change_impact_enabled_strict

        enabled = structured_change_impact_enabled_strict(str(workspace_id))
    except Exception:  # noqa: BLE001 — fail-closed seam (spec §4.5)
        logger.exception(
            "change_impact_gate: policy lookup failed for ws=%s — blocking",
            workspace_id,
        )
        return GateVerdict(
            code=EC_CHANGE_IMPACT_POLICY_UNAVAILABLE,
            message=(
                "The structured change-impact feature could not be resolved "
                "for this workspace; the gate stays closed."
            ),
            details={"reason": "policy_unavailable"},
        )

    if not enabled:
        # minimal/standard: no block and no hint (spec §4.5, AC-6/7).
        return None

    cr = ChangeRequest.objects.filter(id=item_id, workspace_id=workspace_id).first()
    if cr is None:
        # Existence is the structural rules' concern; do not invent a refusal.
        return None

    # (a) roles/separation of duties first — an unauthorised caller gets a
    # permission denial, never an impact code (spec §4.5).
    sod = separation_of_duties(cr, to_state=to_state, actor=actor)
    if sod is not None:
        return sod

    affected_ids = {
        str(value)
        for value in ChangeRequestAffectedItem.objects.filter(
            change_request_id=cr.id
        ).values_list("item_id", flat=True)
    }
    if not affected_ids:
        return GateVerdict(
            code=EC_CHANGE_IMPACT_INCOMPLETE,
            message=(
                "The change set is empty: record at least one affected item "
                "before submitting this change request."
            ),
            details={"reason": "change_set"},
        )

    # (b) an in-flight run blocks.
    latest_run = (
        ChangeImpactRun.objects.filter(change_request_id=cr.id)
        .order_by("-created_at", "-id")
        .first()
    )
    if latest_run is not None and latest_run.status in (
        ChangeImpactRun.Status.PENDING,
        ChangeImpactRun.Status.RUNNING,
    ):
        return GateVerdict(
            code=EC_CHANGE_IMPACT_RUNNING,
            message=(
                "A change-impact analysis is still running for this change "
                "request. Wait for it to finish before submitting."
            ),
            details={"run_id": str(latest_run.id), "status": latest_run.status},
        )

    completed = latest_completed_run(cr.id)

    # (c)/(d) no usable completed run.
    if completed is None:
        failed_exists = ChangeImpactRun.objects.filter(
            change_request_id=cr.id,
            status=ChangeImpactRun.Status.FAILED,
        ).exists()
        return GateVerdict(
            code=EC_CHANGE_IMPACT_MISSING,
            message=(
                "No completed change-impact analysis exists for this change "
                "request. Run the analysis before submitting it."
            ),
            details={"reason": "failed" if failed_exists else "never"},
        )

    # (c) truncated run blocks unless a valid waiver names it.
    if completed.truncated and not _truncation_waiver_valid(
        cr, completed, now=timezone.now()
    ):
        return GateVerdict(
            code=EC_CHANGE_IMPACT_INCOMPLETE,
            message=(
                "The change-impact analysis was truncated at a cap. Approve "
                "the truncation explicitly or re-run with a wider scope."
            ),
            details={
                "reason": "truncated",
                "run_id": str(completed.id),
                "truncated_reason": completed.truncated_reason or "",
            },
        )

    # (e) root binding: the completed run must cover exactly the change set.
    root_ids = {str(value) for value in (completed.root_item_ids or [])}
    if (
        not completed.gate_eligible
        or completed.roots_source != ChangeImpactRun.RootsSource.CHANGE_SET
        or root_ids != affected_ids
    ):
        return GateVerdict(
            code=EC_CHANGE_IMPACT_MISSING,
            message=(
                "The completed analysis does not cover this change set: its "
                "roots are not exactly the affected items. Re-run the "
                "analysis from the change set."
            ),
            details={"reason": "roots"},
        )

    # (f) freshness — recompute the gate fingerprint over the stored frontier.
    # Any incompleteness inside the re-check answers stale (fail-closed).
    try:
        fingerprint_ok = ChangeImpactEngine().recheck_gate_fingerprint(completed)
    except Exception:  # fail-closed gate seam
        logger.warning(
            "change_impact_gate: fingerprint re-check failed for run=%s — blocking",
            completed.id,
            exc_info=True,
        )
        fingerprint_ok = False
    if not fingerprint_ok:
        return GateVerdict(
            code=EC_CHANGE_IMPACT_STALE,
            message=(
                "The change-impact analysis is stale: the graph, the change "
                "set or the policy changed after it ran. Re-run the analysis."
            ),
            details={"reason": "fingerprint", "run_id": str(completed.id)},
        )

    # (g) open blocking findings.
    blocking_ids = sorted(
        str(finding.artifact_id)
        for finding in ChangeImpactFinding.objects.filter(
            run_id=completed.id,
            severity=ChangeImpactFinding.Severity.BLOCKING,
        )
        if finding.gate_open
    )
    if blocking_ids:
        return GateVerdict(
            code=EC_CHANGE_IMPACT_OPEN_FINDINGS,
            message=(
                "The change-impact analysis reports open blocking findings. "
                "Resolve or waive them before submitting."
            ),
            details={
                "finding_ids": blocking_ids,
                "count": len(blocking_ids),
                "run_id": str(completed.id),
            },
        )

    # (h) summary must belong to the latest completed run (not latest run).
    if not (cr.impact_summary or "").strip() or cr.summary_run_id != completed.id:
        return GateVerdict(
            code=EC_CHANGE_IMPACT_INCOMPLETE,
            message=(
                "The change-impact summary is missing or out of date for the "
                "latest completed analysis. Regenerate it."
            ),
            details={"reason": "summary", "run_id": str(completed.id)},
        )

    return None


__all__ = [
    "CCB_DECISION_STATES",
    "EC_ROLE_DENIED",
    "GateVerdict",
    "evaluate_change_impact_gate",
    "predict_separation_of_duties",
    "separation_of_duties",
]
