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

``impact_on_submit`` (D5, 2026-12-03) selects *how* the automatic run executes:
``inline`` (default) is exactly the behaviour described above; ``async`` is an
explicit refresh opt-in that enqueues a follow-up run after the submit commits
and never creates a run the gate could see (see
:func:`_schedule_refresh_on_commit`).
"""
from __future__ import annotations

import logging
import time
from typing import Any
from uuid import UUID

from django.db import transaction

from auth_tenancy.context import AuthContext

logger = logging.getLogger(__name__)

#: Soft wall-clock budget for the ``on_submit`` auto-analysis. The traversal is
#: already bounded by the node cap; this bound exists so a policy-induced slow
#: run cannot silently pass for a fast one — a breach blocks (409
#: ``CHANGE_IMPACT_TIMEOUT``) instead of allowing the transition.
ON_SUBMIT_ANALYSIS_BUDGET_SECONDS: float = 120.0


def _schedule_refresh_on_commit(
    *, item_uuid: UUID, ctx: AuthContext, effective: dict[str, Any]
) -> None:
    """Schedule one ``async`` refresh **after** the submit transaction commits.

    D5 (option B): this never creates a run the gate could see. Both the
    pre-check and the callback re-check that a ``completed`` run exists, so a
    workspace without one keeps the plain ``CHANGE_IMPACT_MISSING`` behaviour
    and the submit gate is never bypassed.

    The callback runs after commit, in the request thread, but touches the ORM
    itself (it creates the ``pending`` placeholder). It therefore re-arms the
    caller's tenant explicitly and restores the previous context afterwards —
    the same pattern ``application.quality_auto_assess.run_sweep`` uses for
    background work that must not rely on ambient thread state.
    """
    from application.change_impact_summary import latest_completed_run

    if latest_completed_run(item_uuid) is None:
        return

    def _refresh() -> None:
        from application.change_impact_dispatch import dispatch_async_run
        from application.models import ChangeRequest
        from persistence.middleware import clear_request_tenant, set_request_tenant
        from persistence.tenancy import TenantContext

        was_set = TenantContext.is_set()
        previous = TenantContext.get_tenant() if was_set else None
        try:
            set_request_tenant(ctx.tenant_id)
            # Re-check at apply time: the run may have been purged or replaced
            # between the pre-check and the commit.
            if latest_completed_run(item_uuid) is None:
                return
            cr = ChangeRequest.objects.filter(id=item_uuid).first()
            if cr is None:
                return
            dispatch_async_run(
                cr, ctx, trigger="on_submit", parameters=dict(effective)
            )
        except Exception:  # noqa: BLE001 — the submit already succeeded
            logger.exception(
                "change_impact_on_submit: async refresh failed for cr=%s",
                item_uuid,
            )
        finally:
            if was_set and previous is not None:
                try:
                    set_request_tenant(previous)
                except Exception:  # noqa: BLE001
                    logger.warning(
                        "change_impact_on_submit: could not restore tenant context",
                        exc_info=True,
                    )
            else:
                clear_request_tenant()

    transaction.on_commit(_refresh)


def schedule_deferred_refresh(deferred: dict[str, Any] | None) -> None:
    """Register a deferred async refresh inside the caller's transaction.

    Must be called from within the transition's ``transaction.atomic()`` block:
    only then does ``transaction.on_commit`` run after the submit commits.
    """
    if deferred:
        _schedule_refresh_on_commit(**deferred)


def maybe_auto_analyze_on_submit(
    *,
    item_uuid: UUID,
    ws_uuid: UUID,
    item_type: str,
    target_state: str,
    ctx: AuthContext,
) -> dict[str, Any] | None:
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
        return None

    from workflow import state_reader
    from workflow.definition_store import (
        WorkflowDefinitionError,
        WorkflowDefinitionStore,
    )

    try:
        current_state = state_reader.current_state("ChangeRequest", item_uuid)
        if current_state is None:
            return None
        definition = WorkflowDefinitionStore().get_definition(
            str(ws_uuid), "ChangeRequest"
        )
    except WorkflowDefinitionError:
        return None

    edge = definition.get_transition(current_state, target_state)
    if edge is None or not edge.change_impact_gate:
        return None

    from application.change_impact_policy import (
        IMPACT_ON_SUBMIT_DEFAULT,
        IMPACT_ON_SUBMIT_KEY,
        TRIGGER_KEY,
        resolved_policy,
    )

    try:
        policy = resolved_policy(tenant_id=ctx.tenant_id, workspace_id=ws_uuid)
    except Exception:  # noqa: BLE001 — the gate answers POLICY_UNAVAILABLE
        return None
    if policy["effective"].get(TRIGGER_KEY) != "on_submit":
        return None

    # D5 (2026-12-03, option B): ``impact_on_submit=async`` is a **refresh**
    # opt-in, never a gate bypass. It only schedules a follow-up run after the
    # submit commits, and only when a completed run already exists; the gate
    # keeps validating that completed run exactly as in ``inline`` mode.
    mode = policy["effective"].get(IMPACT_ON_SUBMIT_KEY, IMPACT_ON_SUBMIT_DEFAULT)
    if mode == "async":
        # BE-03: do NOT register on_commit here. This function runs *before*
        # the transition transaction, so Django would execute the callback
        # immediately (there is no open transaction). Return the deferred
        # payload; WorkflowFacade registers it inside the transition's atomic
        # block, so the refresh only starts after a successful commit.
        return {
            "item_uuid": item_uuid,
            "ctx": ctx,
            "effective": policy["effective"],
        }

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
