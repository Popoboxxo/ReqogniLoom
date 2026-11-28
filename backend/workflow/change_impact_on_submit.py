"""``on_submit`` change-impact auto-analysis for the ChangeRequest gate edge.

Spec §4.5 / plan S5.2b: when the change-impact policy trigger is
``on_submit``, submitting a ChangeRequest runs the impact analysis
automatically; ``manual`` blocks with ``CHANGE_IMPACT_MISSING`` until a human
starts it, and ``on_write``/``scheduled`` never run here.

Why this lives in the ``workflow`` package (R2S-009 boundary)
-------------------------------------------------------------
The orchestrator was a private method on
:class:`application.workflow_facade.WorkflowFacade`, which made the facade
import :mod:`application.change_impact_engine`,
:mod:`application.change_impact_policy` and
:mod:`application.change_impact_summary`. Those three modules depend on the
application core (``application.base`` / ``ai_derivation_service`` /
``preference_service``), which in turn reaches back to the facade — the edge
pair formed one strongly connected component and tripped the R2S-009
architecture gate.

The transition precondition for the same edge already lives in the workflow
layer (:func:`workflow.precondition_rules.check_change_impact_gate`), so the
auto-run is hostable there without a new layer inversion. Moving the seam out
of ``application`` makes the dependency direction one-way again:
``application`` (facade) -> ``workflow`` -> ``application.change_impact_*``,
with the back edges deferred to call time exactly as before.

Behaviour is unchanged: same trigger check, same time budget, same
transaction boundary, same exception mapping and the same message text.
"""
from __future__ import annotations

import logging
import time
from uuid import UUID

from django.db import transaction

from auth_tenancy.context import AuthContext

logger = logging.getLogger(__name__)

#: Soft wall-clock budget for the ``on_submit`` auto-analysis. The traversal is
#: already bounded by the node cap; this bound exists so a policy-induced slow
#: run cannot silently pass for a fast one — a breach blocks (409
#: ``CHANGE_IMPACT_TIMEOUT``) instead of allowing the transition.
ON_SUBMIT_ANALYSIS_BUDGET_SECONDS: float = 120.0


def maybe_auto_analyze_on_submit(
    *,
    item_uuid: UUID,
    ws_uuid: UUID,
    item_type: str,
    target_state: str,
    ctx: AuthContext,
) -> None:
    """Run the ``on_submit`` change-impact analysis on the gate edge.

    No-op unless *item_type* is ``ChangeRequest``, the transition is the
    policy's ``change_impact_gate`` edge, and the resolved policy trigger is
    ``on_submit``.

    Runs in its **own** transaction before the transition and therefore
    contains the graph walk, ``bulk_create`` and any LLM call — the transition
    transaction itself only re-checks the fingerprint.

    Raises:
        ChangeImpactMissingError: The run failed unexpectedly; the transition
            is blocked rather than silently allowed.
        ChangeImpactTimeoutError: The run exceeded the soft time budget.
        PermissionDeniedError/NotFoundError: Propagate from the engine
            unchanged (authorization/existence, not a gate verdict).
    """
    if item_type != "ChangeRequest":
        return

    from workflow import state_reader
    from workflow.definition_store import (
        WorkflowDefinitionError,
        WorkflowDefinitionStore,
    )

    try:
        current_state = state_reader.current_state("ChangeRequest", item_uuid)
        if current_state is None:
            return
        definition = WorkflowDefinitionStore().get_definition(
            str(ws_uuid), "ChangeRequest"
        )
    except WorkflowDefinitionError:
        return

    edge = definition.get_transition(current_state, target_state)
    if edge is None or not edge.change_impact_gate:
        return

    from application.change_impact_policy import TRIGGER_KEY, resolved_policy

    try:
        policy = resolved_policy(tenant_id=ctx.tenant_id, workspace_id=ws_uuid)
    except Exception:  # noqa: BLE001 — the gate answers POLICY_UNAVAILABLE
        return
    if policy["effective"].get(TRIGGER_KEY) != "on_submit":
        return

    from application.base import (
        ChangeImpactMissingError,
        ChangeImpactTimeoutError,
        NotFoundError,
        PermissionDeniedError,
    )
    from application.change_impact_engine import ChangeImpactEngine
    from application.change_impact_summary import (
        generate_summary,
        latest_completed_run,
    )

    started = time.monotonic()
    try:
        with transaction.atomic():
            run = ChangeImpactEngine().analyze(
                item_uuid, ctx, trigger="on_submit"
            )
            if run.status == "completed":
                # S5.4 generator: the gate requires the summary to belong to
                # the latest completed run, so a successful auto-run must
                # leave one behind.
                generate_summary(item_uuid, ctx=ctx, run_id=run.id)
    except (PermissionDeniedError, NotFoundError):
        raise
    except Exception:  # noqa: BLE001 — a failed auto-run must block
        logger.exception(
            "workflow_facade: on_submit impact analysis failed for cr=%s",
            item_uuid,
        )
        raise ChangeImpactMissingError(
            "The automatic change-impact analysis for this change request "
            "failed. Run the analysis manually before submitting."
        ) from None

    elapsed = time.monotonic() - started
    if elapsed > ON_SUBMIT_ANALYSIS_BUDGET_SECONDS:
        raise ChangeImpactTimeoutError(
            "The automatic change-impact analysis exceeded its time "
            f"budget ({ON_SUBMIT_ANALYSIS_BUDGET_SECONDS:.0f}s). Re-run "
            "the analysis before submitting."
        )

    if run.status != "completed" and latest_completed_run(item_uuid) is None:
        raise ChangeImpactMissingError(
            "No completed change-impact analysis exists after the "
            "automatic run. Re-run the analysis before submitting."
        )
