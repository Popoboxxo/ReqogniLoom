"""
ARCH-L1-005 WorkflowEngine — Public service facade.

leaf_id : ARCH-L1-005
req_id  : REQ-L2-WE-001 … REQ-L2-WE-009

This module is the ONLY public import surface for downstream systems:
    application, rest_api, mcp_server, se_metrics.

All four internal components (WorkflowDefinitionStore, TransitionValidator,
StateLifecycleManager, SignatureGateVerifier) are accessed exclusively through
these functions.

Import paths for downstream consumers:

    from workflow.services import transition, initialize_workflow_states
    from workflow.services import get_definition, create_default_workflow
    from workflow.services import check_downgrade_compatibility
    from workflow.services import WorkflowTransitionError, WorkflowNotConfigurableError
    from workflow.services import TransitionResult            # typed return value

Public API surface (IF-WE-EXT-IN-001):
    transition(item_id, target_state, change_reason, ctx, *, credential, item_type,
               workspace_id, expected_version=None) -> TransitionResult
    outdate(item_id, item_type, workspace_id, ctx, *, reason) -> TransitionResult
    reactivate(item_id, item_type, workspace_id, ctx) -> TransitionResult

Public API surface (IF-WE-EXT-IN-002):
    initialize_workflow_states(item_ids, item_type, workspace_id, ctx) -> list

Public API surface (IF-WE-EXT-IN-003 / definition management):
    get_definition(workspace_id, item_type) -> WorkflowDefinitionDTO
    create_default_workflow(workspace_id, preset, item_type) -> WorkflowDefinitionDTO
    update_custom_workflow(workspace_id, item_type, states, transitions)
        -> WorkflowDefinitionDTO
    check_downgrade_compatibility(workspace_id, target_preset, item_type) -> None

Architecture:
    docs/se/L1/Gesamtsystem/L2/WorkflowEngineSystem/
        L2_WorkflowEngineSystem_Architecture.md
"""
from __future__ import annotations

import logging
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from django.db import transaction
from django.db.models import QuerySet

from auth_tenancy.context import AuthContext
from persistence.artifact_backing import model_for
from persistence.models import Artifact, LifecycleStatus

from .definition_store import (
    NoGlobalSourceError,
    OrphanedStateError,
    PresetDowngradeBlockedError,
    StateReferencedError,
    TransitionDefinitionDTO,
    WorkflowDefinitionDTO,
    WorkflowDefinitionError,
    WorkflowDefinitionStore,
    get_state_meta,
)
from .item_types import (
    WORK_ITEM_PRESET_BY_TIER,
    WORK_ITEM_TIERS,
    WORKFLOW_ITEM_TYPE_PRESETS,
)
from .lifecycle_manager import (
    StateLifecycleManager,
    TransitionOutcome,
    WorkflowConflictError,
    WorkflowStateError,
)
from .models import WorkflowHistoryEntry, WorkflowItemState
from .state_reader import (
    OUTDATED_STATUS,
    current_state,
    current_states,
    item_ids_in_state,
    outdated_ids,
)
from .transition_validator import (
    EC_AGENT_SELF_CONFIRM,
    EC_CHANGE_REASON_REQUIRED,
    EC_ROLE_NOT_ALLOWED,
    EC_SIGNATURE_INVALID,
    EC_SIGNATURE_REQUIRED,
    EC_TRANSITION_NOT_ALLOWED,
    TransitionValidator,
    ValidationRequest,
)

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Public exception types
# ---------------------------------------------------------------------------


class WorkflowTransitionError(Exception):
    """Raised when a transition is rejected by the validator.

    Attributes:
        error_code:    Short code (EC_* constants from transition_validator).
        error_message: Human-readable description.
        details:       Optional machine-readable failure payload. Carried to
                       the transport layers unchanged. The document release
                       gates publish a list of ``{"gate": ..., "message": ...}``
                       entries; the structured change-impact gate publishes a
                       ``dict`` (``reason``, ``run_id``/``status``,
                       ``finding_ids``/``count``). Empty for every other rule.
    """

    def __init__(
        self,
        error_code: str,
        error_message: str,
        details: dict | list[dict] | None = None,
    ) -> None:
        self.error_code = error_code
        self.error_message = error_message
        if details is None:
            self.details: dict | list[dict] = []
        else:
            self.details = details
        super().__init__(error_message)


class WorkflowNotConfigurableError(Exception):
    """Raised when a workflow customisation is attempted on a locked preset."""


class WorkflowDowngradeBlockedError(Exception):
    """Raised when a preset downgrade is blocked by item states."""


class WorkflowItemNotFoundError(Exception):
    """Raised by ``outdate(..., allow_lazy_init=False)`` when no
    ``WorkflowItemState`` exists yet for the given item (#577)."""


# ---------------------------------------------------------------------------
# Typed return value
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class TransitionResult:
    """Result of a successful workflow transition.

    Attributes:
        item_id:         UUID of the transitioned item.
        previous_state:  State before the transition.
        new_state:       State after the transition.
        history_entry_id: UUID of the new history entry, or ``None`` when the
            call changed no workflow state and therefore wrote no history —
            the case for :func:`outdate`/:func:`reactivate` since
            Datenmodell-Konsolidierung Phase 4 (Decision D-3).
        signature_seal:  HMAC-SHA256 seal (non-None when SignatureGate used).
    """

    item_id: UUID
    previous_state: str
    new_state: str
    history_entry_id: UUID | None
    signature_seal: str | None = None


@dataclass(frozen=True)
class AvailableTransitions:
    """Allowed next transitions for an item (REQ-143).

    Attributes:
        current_state: The item's current workflow state, or None when the item
            has no WorkflowItemState yet (no workflow initialised).
        states:        All valid states of the active definition (empty when no
            definition exists for the workspace/item_type).
        transitions:   Transitions whose ``from_state`` equals ``current_state``
            — i.e. the moves the caller may perform right now.
    """

    current_state: str | None
    states: tuple[str, ...]
    transitions: tuple[TransitionDefinitionDTO, ...]


# ---------------------------------------------------------------------------
# Module-level singleton components (lazy init — no Django startup cost)
# ---------------------------------------------------------------------------

_definition_store: WorkflowDefinitionStore | None = None
_transition_validator: TransitionValidator | None = None
_lifecycle_manager: StateLifecycleManager | None = None

#: Reaction-rules hook (SPEC-reaction-rules 6.6). Registered by
#: ``ApplicationConfig.ready``; receives ``(ctx, entity, item_type, from_state,
#: to_state)`` and returns a ``RuleOutcome`` (or raises ``RuleBlocked``).
TransitionHook = Callable[[AuthContext, Any, str, str, str], Any]
_transition_hook: TransitionHook | None = None


def register_transition_hook(hook: TransitionHook) -> None:
    """Set the hook that runs the reaction rules on a workflow transition.

    Called once from :class:`application.apps.ApplicationConfig` so the workflow
    engine (Layer 1) never imports the application layer itself.
    """
    global _transition_hook
    _transition_hook = hook


def _run_transition_hook(
    ctx: AuthContext,
    item_id: UUID,
    item_type: str,
    from_state: str,
    to_state: str,
) -> Any:
    """Evaluate the registered transition hook for one item, if any.

    Raises whatever the hook raises (a ``RuleBlocked`` rolls back the caller's
    transaction). Unbacked or missing rows have no rules and are skipped.
    """
    if _transition_hook is None:
        return None
    try:
        model = model_for(item_type)
    except KeyError:
        return None
    entity = (
        model.objects.select_related("artifact")
        .filter(pk=item_id)
        .first()
    )
    if entity is None:
        return None
    return _transition_hook(ctx, entity, item_type, from_state, to_state)


def _get_store() -> WorkflowDefinitionStore:
    global _definition_store
    if _definition_store is None:
        _definition_store = WorkflowDefinitionStore()
    return _definition_store


def _get_validator() -> TransitionValidator:
    global _transition_validator
    if _transition_validator is None:
        _transition_validator = TransitionValidator(
            definition_store=_get_store()
        )
    return _transition_validator


def _get_lifecycle() -> StateLifecycleManager:
    global _lifecycle_manager
    if _lifecycle_manager is None:
        _lifecycle_manager = StateLifecycleManager(
            definition_store=_get_store()
        )
    return _lifecycle_manager


def _proposing_actor(item_state: WorkflowItemState) -> str:
    """Return the identity that authored *item_state*'s proposal, or ``""``.

    An agent-authored artifact records "who proposed this" in the append-only
    genesis history entry written by
    :meth:`StateLifecycleManager.initialize_workflow_states` (``from_state=""``,
    ``to_state="proposed"``, ``transitioned_by=agent_label or user_id``). That
    entry survives the human confirmation, which is exactly what makes it a
    stable authorship signal after the artifact has left the ``proposed``
    state (GH-913). Items that were never proposed have no such entry, and an
    empty result must be read as "not agent-proposed" — the caller only uses
    it to close the escalation gate for the agent that wrote the proposal.
    """
    from .definition_store import PROPOSED_STATE

    entry = (
        WorkflowHistoryEntry.objects.filter(
            item_state=item_state, to_state=PROPOSED_STATE
        )
        .order_by("transitioned_at")
        .first()
    )
    return entry.transitioned_by if entry is not None else ""


# ---------------------------------------------------------------------------
# Public facade functions
# ---------------------------------------------------------------------------


def transition(
    item_id: UUID | str,
    target_state: str,
    change_reason: str,
    ctx: AuthContext,
    *,
    credential: str = "",
    item_type: str = "Requirement",
    workspace_id: UUID | str,
    expected_version: int | None = None,
) -> TransitionResult:
    """Execute a workflow transition for an item (IF-WE-EXT-IN-001).

    Orchestrates the full pipeline:
      1. Lock the item's WorkflowItemState row ONCE and read the current state
         from that locked row (CR-08).
      2. Validate via TransitionValidator (all four rules) against the locked
         state.
      3. Perform atomic state mutation + history write via StateLifecycleManager,
         handing it the already-locked row (m1) so it never re-locks.

    Steps 1-3 run inside one ``transaction.atomic()`` block, so the row lock is
    held from the state read until the history entry is committed. The history
    entry therefore always records a ``from_state`` the edge was actually
    validated for — two concurrent transitions can no longer both validate
    against the same stale state and each append their own (possibly invalid)
    edge. There is deliberately no second "did the row move on?" hook here: a
    re-check would compare the locked row against a value read *from that same
    locked row*, so it could never fire. The lock-read in step 1 is the whole
    fix.

    Args:
        item_id:      UUID of the item to transition.
        target_state: Requested new state.
        change_reason: Required when the transition has requires_change_reason=True.
        ctx:          Fully resolved AuthContext from AuthAndTenancy.
        credential:   Password or TOTP token for SignatureGate transitions.
        item_type:    Entity type (default "Requirement").
        workspace_id: Workspace UUID.
        expected_version: Caller's last-seen ``WorkflowItemState.version``. When
            supplied, a concurrent transition that already bumped the version
            answers WorkflowConflictError (409) instead of overwriting it. When
            ``None`` (the historical behaviour), the row lock plus the CAS
            update on the locked version still serialise concurrent writers, but
            inside that lock the write is plain LAST-WRITER-WINS: a caller that
            asserts no revision cannot detect that someone else moved the item
            on and will overwrite it. The caller has to supply the revision to
            get the 409; this function never rejects a revision-less caller.
            (``WorkflowFacade.transition`` documents the same semantics.)

    Returns:
        TransitionResult with the transition details.

    Raises:
        WorkflowTransitionError:  Validation failed (wrong role, missing reason, …).
        WorkflowConflictError:    Concurrent transition detected (409).
        WorkflowStateError:       Item has no workflow state record.
        WorkflowDefinitionError:  No definition found for workspace/type.
    """
    item_id_uuid = UUID(str(item_id))
    workspace_uuid = UUID(str(workspace_id))

    lifecycle = _get_lifecycle()
    validator = _get_validator()

    # CR-08: the state read, the graph validation and the state write must all
    # observe the same row under the same lock. Nesting inside the caller's
    # transaction (the facade opens one) keeps the audit/outbox writes atomic
    # with this transition, exactly as before.
    with transaction.atomic():
        # CR-08: read the state from the locked row, never from an unlocked read.
        item_state = lifecycle.lock_item_state(item_id_uuid, item_type, workspace_uuid)

        current_state = item_state.current_state

        # CR-08, precedence: a caller that asserted a revision gets its
        # precondition answered *before* the graph is consulted. Once the locked
        # row shows a newer version the request is a lost race, and "409, re-read
        # the item" is the only useful answer — validating first would report
        # "transition not allowed" for an edge that was perfectly valid when the
        # client formed the request, which reads like bad input, not a conflict.
        if expected_version is not None and item_state.version != expected_version:
            raise WorkflowConflictError(
                f"Concurrent transition detected for item_id={item_id} "
                f"(409 Conflict): expected version {expected_version}, "
                f"found {item_state.version}"
            )

        # GH-913: an agent may not approve/verify an artifact it proposed, even
        # after a human confirmed it out of the "proposed" state. The authorship
        # signal lives in the proposal's genesis history entry, so it is resolved
        # here (the validator itself stays free of persistence concerns) and only
        # for agents -- a human transition never pays for the extra lookup.
        proposal_author = (
            _proposing_actor(item_state) if ctx.actor_type == "agent" else ""
        )

        # Validate (COMP-WE-002) against the locked current state.
        req = ValidationRequest(
            item_id=item_id_uuid,
            workspace_id=workspace_uuid,
            item_type=item_type,
            current_state=current_state,
            target_state=target_state,
            user_id=ctx.user_id,
            user_roles=ctx.active_roles,
            tenant_id=ctx.tenant_id,
            actor_type=ctx.actor_type,
            agent_label=ctx.agent_label,
            proposal_author=proposal_author,
            change_reason=change_reason,
            credential=credential,
        )
        result = validator.validate(req)

        if not result.valid:
            raise WorkflowTransitionError(
                error_code=result.error_code or "UNKNOWN",
                error_message=result.error_message or "Transition rejected",
                details=result.details,
            )

        # Perform transition (COMP-WE-003)
        # The already-locked ``item_state`` is handed down (m1) so the row is
        # locked once per transition instead of twice. The version compare below
        # still runs on the very row this lock covers, so nothing is weakened.
        # Issue #1578: the transition, its outbox event and the pending-review
        # notification share one transaction. ``perform_transition`` opens its
        # own atomic block, so without this wrapper the event INSERT would run
        # after that block committed (the bus refuses to publish outside a
        # transaction).
        with transaction.atomic():
            outcome: TransitionOutcome = lifecycle.perform_transition(
                item_id=item_id_uuid,
                item_type=item_type,
                workspace_id=workspace_uuid,
                target_state=target_state,
                transitioned_by=str(ctx.user_id),
                validation_result=result,
                change_reason=change_reason,
                expected_version=expected_version,
                item_state=item_state,
            )
            _run_transition_hook(
                ctx,
                item_id_uuid,
                item_type,
                outcome.previous_state,
                outcome.new_state,
            )
            _publish_transitioned_event(
                item_id=item_id_uuid,
                item_type=item_type,
                workspace_id=workspace_uuid,
                previous_state=outcome.previous_state,
                new_state=outcome.new_state,
                change_reason=change_reason,
            )

            # Menschen-im-System spec §5.1: the single seam for
            # transition_pending. This is the only non-test caller of
            # perform_transition, so hooking here covers every transition —
            # including `proposed -> draft`/`-> rejected` from the
            # KI-Vorschlag-als-Zustand spec, which need no special case.
            # Local import: the workflow engine must not import Layer 2 at
            # module load.
            from application.notification_service import notify_transition_pending

            notify_transition_pending(
                item_id=item_id_uuid,
                item_type=item_type,
                workspace_id=workspace_uuid,
                new_state=outcome.new_state,
                tenant_id=ctx.tenant_id,
                actor_user_id=ctx.user_id,
            )

            try:
                from memory.capture import capture_decision
                art_id = _artifact_id_for(item_id_uuid, item_type)
                if art_id:
                    alternatives = ""
                    title = ""
                    try:
                        from persistence.models import Artifact
                        art = Artifact.objects.filter(id=art_id).only("custom_fields").first()
                        if art is not None:
                            alternatives = str((art.custom_fields or {}).get("alternatives") or "")
                    except Exception as exc:  # noqa: BLE001
                        logger.warning(
                            "memory_capture_transition_alt_lookup_failed workspace_id=%s artifact_id=%s action=transition error=%s",
                            workspace_uuid,
                            art_id,
                            type(exc).__name__,
                            exc_info=True,
                        )
                        alternatives = ""
                    try:
                        model = model_for(item_type)
                        entity = model.objects.filter(pk=item_id_uuid).first()
                        if entity is not None:
                            title = str(getattr(entity, "title", "") or getattr(entity, "term", "") or "")
                            entity_alt = getattr(entity, "alternatives", None)
                            if entity_alt and not alternatives:
                                alternatives = str(entity_alt)
                    except Exception as exc:  # noqa: BLE001
                        logger.warning(
                            "memory_capture_transition_entity_lookup_failed workspace_id=%s artifact_id=%s action=transition error=%s",
                            workspace_uuid,
                            art_id,
                            type(exc).__name__,
                            exc_info=True,
                        )
                    capture_decision(
                        ctx,
                        workspace_id=workspace_uuid,
                        artifact_id=art_id,
                        artifact_type=item_type,
                        action="transition",
                        title=title,
                        rationale=change_reason or "",
                        status=str(outcome.new_state),
                        alternatives=alternatives,
                        extra=f"from={outcome.previous_state}",
                    )
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "memory_capture_transition_failed workspace_id=%s item_id=%s item_type=%s action=transition error=%s",
                    workspace_uuid,
                    item_id_uuid,
                    item_type,
                    type(exc).__name__,
                    exc_info=True,
                )

    return TransitionResult(
        item_id=item_id_uuid,
        previous_state=outcome.previous_state,
        new_state=outcome.new_state,
        history_entry_id=outcome.history_entry_id,
        signature_seal=outcome.signature_seal,
    )


def _publish_transitioned_event(
    *,
    item_id: UUID,
    item_type: str,
    workspace_id: UUID,
    previous_state: str,
    new_state: str,
    change_reason: str = "",
) -> None:
    """Publish ``WorkflowTransitioned`` inside the transition's transaction.

    Issue #1578: consumers (auto-assessment first) need one event per
    transition. The entity id is the *entity* id (Requirement/TestCase/...),
    not the Artifact id — the same key the workflow state uses.
    """
    from application.event_bus import publish_entity_event
    from application.models import DomainEventOutbox

    publish_entity_event(
        DomainEventOutbox.EventType.WORKFLOW_TRANSITIONED.value,
        entity_id=item_id,
        workspace_id=workspace_id,
        payload={
            "item_type": item_type,
            "item_id": str(item_id),
            "workspace_id": str(workspace_id),
            "from_state": previous_state,
            "to_state": new_state,
            "change_reason": change_reason or "",
        },
    )


def _artifact_id_for(item_id: UUID, item_type: str) -> UUID | None:
    """Resolve the backing Artifact id of an entity, or ``None`` if unbacked.

    Args:
        item_id:   Primary key of the specialised entity row.
        item_type: Entity type string, e.g. ``"Requirement"``.

    Returns:
        The ``artifact_id`` FK value, or ``None`` when *item_type* is not a
        backed type or the row does not exist.
    """
    try:
        model = model_for(item_type)
    except KeyError:
        return None
    return (
        model.objects.filter(pk=item_id).values_list("artifact_id", flat=True).first()
    )


def _set_lifecycle_status(item_id: UUID, item_type: str, value: str) -> None:
    """Write the orthogonal soft-delete flag on the backing Artifact.

    Uses the tenant-scoped ``objects`` manager on purpose. ``outdate`` and
    ``reactivate`` already require an active ``TenantContext`` — every path
    into them goes through ``StateLifecycleManager``, which reads
    ``WorkflowItemState.objects`` — so scoping here adds no new precondition
    and keeps the tenant filter as the *first* isolation layer rather than
    leaning on the ``pl_artifact`` RLS policy alone (ADR-PL-03
    defence-in-depth). ``unscoped`` would also be RLS-safe, but silently
    weaker.

    Datenmodell-Konsolidierung Phase 4 (Task 24) removed the per-entity
    ``lifecycle_status`` mirror columns and every reader that used to consult
    them (``GlossaryTermSerializer``, ``baseline.state_capture``) now reads
    ``Artifact.lifecycle_status`` directly, so this is the only write left.

    A no-op for unbacked types: the caller's workflow bookkeeping still runs.

    Args:
        item_id:   Primary key of the specialised entity row.
        item_type: Entity type string, e.g. ``"Requirement"``.
        value:     A :class:`persistence.models.LifecycleStatus` value.
    """
    artifact_id = _artifact_id_for(item_id, item_type)
    if artifact_id is None:
        return
    Artifact.objects.filter(pk=artifact_id).update(lifecycle_status=value)


def assert_agent_may_not_remove_proposal(
    ctx: AuthContext, current_state: str | None
) -> None:
    """Rule 0: an AI agent may not make its own proposal disappear.

    Every path that *removes* an item — the ``outdate`` soft-delete escape
    hatch and the two hard deletes (:meth:`ArtifactService.delete_artifact`,
    :meth:`TraceLinkService.delete_trace_link`) — bypasses the
    :class:`~workflow.transition_validator.TransitionValidator`, and therefore
    bypasses the Rule-0 check that lives inside it. Deleting a proposal is
    materially the same act as discarding it: the human review vanishes either
    way, and hard-deleting is strictly worse because it leaves no trace.

    Args:
        ctx: The caller's identity. Only ``actor_type == "agent"`` is gated.
        current_state: The item's current workflow state, or ``None`` when it
            has none (nothing to protect).

    Raises:
        WorkflowTransitionError: The caller is an agent and the item sits in
            :data:`~workflow.definition_store.PROPOSED_STATE`.
    """
    from .definition_store import PROPOSED_STATE

    if getattr(ctx, "actor_type", "user") != "agent":
        return
    if current_state != PROPOSED_STATE:
        return
    raise WorkflowTransitionError(
        EC_AGENT_SELF_CONFIRM,
        "An AI agent may not discard a proposal. A human principal must "
        "confirm or reject it.",
    )


def _item_id_for_artifact(artifact_id: UUID, item_type: str) -> UUID | None:
    """Inverse of :func:`_artifact_id_for`: specialised row id for an Artifact.

    ``WorkflowItemState.item_id`` is the *specialised* entity's primary key
    (Requirement.id, Risk.id, ...), never the backing Artifact's, so a caller
    holding only an artifact id has to walk the FK backwards before it can ask
    for a workflow state.
    """
    try:
        model = model_for(item_type)
    except KeyError:
        return None
    return (
        model.objects.filter(artifact_id=artifact_id).values_list("pk", flat=True).first()
    )


def assert_agent_may_not_delete_proposed_artifact(
    ctx: AuthContext,
    artifact_id: UUID | str,
    item_type: str,
    workspace_id: UUID | str,
) -> None:
    """Apply Rule 0 to the hard delete of an :class:`Artifact`-backed item.

    Resolves the artifact's specialised row, looks up its workflow state and
    delegates to :func:`assert_agent_may_not_remove_proposal`. An item with no
    resolvable state (unbacked type, or never registered with the engine) is
    not a proposal and passes through — the guard must not turn into a blanket
    deny for ordinary deletes.
    """
    if getattr(ctx, "actor_type", "user") != "agent":
        return  # cheap exit: the guard only ever fires for agents
    try:
        item_id = _item_id_for_artifact(UUID(str(artifact_id)), item_type)
        if item_id is None:
            return
        state = _get_lifecycle().get_item_state(
            item_id, item_type, UUID(str(workspace_id))
        )
    except Exception:  # noqa: BLE001 — see docstring: never deny on lookup failure
        logger.debug(
            "Rule-0 delete guard: no resolvable workflow state for %s artifact %s",
            item_type,
            artifact_id,
        )
        return
    if state is not None:
        assert_agent_may_not_remove_proposal(ctx, state.current_state)


def _item_artifact_id(item_id: UUID, item_type: str) -> UUID | None:
    """Backing Artifact id for an entity id, or ``None`` for unknown types."""
    from persistence.tenancy import TenantContext

    if not TenantContext.is_set():
        return None
    try:
        model = model_for(item_type)
    except Exception:  # noqa: BLE001 — an unknown type is not a permission decision
        return None
    return (
        model.objects.filter(id=item_id)
        .values_list("artifact_id", flat=True)
        .first()
    )


def outdate(
    item_id: UUID | str,
    item_type: str,
    workspace_id: UUID | str,
    ctx: AuthContext,
    *,
    reason: str = "",
    allow_lazy_init: bool = True,
) -> TransitionResult:
    """Mark an item as outdated (soft-delete), regardless of its current
    workflow state or which preset it uses.

    Always available — this is the system-level escape hatch, not a
    business-process transition, so it bypasses the normal preset-transition
    validation (COMP-WE-002) entirely.

    **Datenmodell-Konsolidierung Phase 4 (Decision D-3): soft-delete is a flag
    on the backing Artifact, not a workflow state.** The item keeps whatever
    state it had, so an approved artifact stays approved while hidden — and
    :func:`reactivate` no longer has to reconstruct the previous state from
    ``WorkflowHistoryEntry``. Before Phase 4 this forced
    ``current_state = "outdated"``, destroying the item's real state.

    Idempotent: outdating an already-outdated item rewrites the same flag
    value and returns the same unchanged workflow state.

    Self-healing (Phase 0 follow-up): a ``WorkflowItemState`` row is still
    lazily created at the definition's initial state via
    ``StateLifecycleManager.ensure_item_state`` (idempotent, race-safe) for a
    legacy item created before the workflow engine was wired in for its type
    (previously only known for ``GlossaryTerm``, but nothing prevents it for
    any type). The row is needed so the transitions API can offer moves after
    the item is reactivated.

    Args:
        item_id:      UUID of the item to outdate.
        item_type:    Entity type (e.g. "Requirement").
        workspace_id: Workspace UUID.
        ctx:          AuthContext (``user_id`` is recorded as the actor).
        reason:       Unused since Phase 4 — kept for signature compatibility.
            No ``WorkflowHistoryEntry`` is written anymore because no workflow
            transition happens; the soft-delete itself is recorded by the
            calling service's ``AuditEntry``.
        allow_lazy_init: When ``False``, skip the self-healing above and raise
            :class:`WorkflowItemNotFoundError` instead of creating a state row
            for an item that was never registered with the workflow engine
            (#577). Every ``<type>.outdate`` MCP tool relies on the default
            ``True`` for its legacy-item self-healing; ``review.reject`` is
            the one caller that must NOT treat "no state yet" as "silently
            fine" — every item it is meant to act on was already surfaced by
            ``review.list_pending``, which only lists items that already have
            a registered state, so "no state" there means the caller passed
            an ``item_id`` that was never real to begin with, not a
            legitimate pre-workflow-engine item.

    Returns:
        TransitionResult describing the **lifecycle** transition that actually
        happened: ``previous_state`` is the item's (unchanged) workflow state,
        ``new_state`` is ``"outdated"``. ``history_entry_id`` is ``None``
        because no workflow transition, and therefore no history entry, was
        written.

        Reporting the lifecycle move rather than the workflow state is
        deliberate. Returning ``previous_state == new_state`` would tell every
        caller "nothing happened", which is both untrue and a breaking change
        for the REST/MCP wire contract (GH-443:
        ``POST .../reactivate/`` answers ``previous_state == "outdated"``, and
        ``WorkflowTransitionsMixin`` echoes these fields verbatim). D-1 pins
        that contract. The orthogonality D-3 buys is in *storage* — the
        workflow state is preserved on the row — not in this return value.

    Raises:
        WorkflowItemNotFoundError: no state exists and ``allow_lazy_init`` is
            ``False``.
        WorkflowTransitionError: ``ctx.actor_type == "agent"`` and the item's
            current workflow state is ``PROPOSED_STATE`` — an agent may not
            discard its own proposal via the soft-delete escape hatch.
    """
    item_id_uuid = UUID(str(item_id))
    workspace_uuid = UUID(str(workspace_id))

    # Issue #2577 (system audit 2026-12-20): soft-delete is a write. The
    # recovery path (`reactivate`) already enforces the item-level write rule;
    # the hiding path must not be weaker, or a caller holding only `read`
    # could remove an artifact it cannot restore.
    from application.base import ServiceBase

    ServiceBase._assert_item_write_permission(
        ctx, _item_artifact_id(item_id_uuid, item_type), workspace_id=workspace_uuid
    )

    lifecycle = _get_lifecycle()
    with transaction.atomic():
        state = lifecycle.get_item_state(item_id_uuid, item_type, workspace_uuid)

        # Spec §4.3: outdate() deliberately bypasses the TransitionValidator
        # (it is the system-level escape hatch), so Rule 0 never fires here — an
        # agent could otherwise soft-delete its own proposal and make the human
        # review disappear. Guard it explicitly.
        if state is not None:
            assert_agent_may_not_remove_proposal(ctx, state.current_state)

        if state is None:
            if not allow_lazy_init:
                raise WorkflowItemNotFoundError(
                    f"No workflow-tracked {item_type} {item_id_uuid} in workspace "
                    f"{workspace_uuid}."
                )
            dto = _get_store().get_definition(workspace_uuid, item_type)
            state = lifecycle.ensure_item_state(
                item_id_uuid, item_type, workspace_uuid, dto.initial_state
            )

        _set_lifecycle_status(item_id_uuid, item_type, OUTDATED_STATUS)
        # Outdate counts as a transition for the reaction rules (SPEC 4.4/6.6):
        # the rule sees the workflow state it leaves and the system state
        # "outdated" it enters.
        _run_transition_hook(
            ctx,
            item_id_uuid,
            item_type,
            state.current_state,
            OUTDATED_STATUS,
        )

        # #2743: capture rejection/outdate rationale into memory (best-effort).
        # review.reject uses this escape hatch and passes the reason; without
        # this capture the rationale/alternatives would be lost.
        try:
            from memory.capture import capture_decision

            art_id = _artifact_id_for(item_id_uuid, item_type)
            if art_id:
                alternatives = ""
                title = ""
                try:
                    from persistence.models import Artifact

                    art = Artifact.objects.filter(id=art_id).only("custom_fields").first()
                    if art is not None:
                        alternatives = str((art.custom_fields or {}).get("alternatives") or "")
                except Exception as exc:  # noqa: BLE001
                    logger.warning(
                        "memory_capture_outdate_alt_lookup_failed workspace_id=%s artifact_id=%s action=outdated error=%s",
                        workspace_uuid,
                        art_id,
                        type(exc).__name__,
                        exc_info=True,
                    )
                    alternatives = ""
                try:
                    model = model_for(item_type)
                    entity = model.objects.filter(pk=item_id_uuid).first()
                    if entity is not None:
                        title = str(getattr(entity, "title", "") or getattr(entity, "term", "") or "")
                        # ADR stores alternatives as a field in some deployments; prefer explicit field.
                        entity_alt = getattr(entity, "alternatives", None)
                        if entity_alt and not alternatives:
                            alternatives = str(entity_alt)
                except Exception as exc:  # noqa: BLE001
                    logger.warning(
                        "memory_capture_outdate_entity_lookup_failed workspace_id=%s artifact_id=%s action=outdated error=%s",
                        workspace_uuid,
                        art_id,
                        type(exc).__name__,
                        exc_info=True,
                    )
                capture_decision(
                    ctx,
                    workspace_id=workspace_uuid,
                    artifact_id=art_id,
                    artifact_type=item_type,
                    action="outdated",
                    title=title,
                    rationale=reason or "",
                    status=OUTDATED_STATUS,
                    alternatives=alternatives,
                    extra=f"from={state.current_state}",
                )
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "memory_capture_outdate_failed workspace_id=%s item_id=%s item_type=%s action=outdated error=%s",
                workspace_uuid,
                item_id_uuid,
                item_type,
                type(exc).__name__,
                exc_info=True,
            )

    return TransitionResult(
        item_id=item_id_uuid,
        previous_state=state.current_state,
        new_state=OUTDATED_STATUS,
        history_entry_id=None,
        signature_seal=None,
    )


def reactivate(
    item_id: UUID | str,
    item_type: str,
    workspace_id: UUID | str,
    ctx: AuthContext,
) -> TransitionResult:
    """Clear an item's soft-delete flag, leaving its workflow state alone.

    Datenmodell-Konsolidierung Phase 4 (Decision D-3): the two axes are
    orthogonal, so there is nothing to "restore" — the item never lost its
    state in the first place. This replaces the pre-Phase-4 behaviour, which
    walked ``WorkflowHistoryEntry`` back to the state the item held before
    :func:`outdate` overwrote it.

    Args:
        item_id:      UUID of the item to reactivate.
        item_type:    Entity type (e.g. "Requirement").
        workspace_id: Workspace UUID.
        ctx:          AuthContext. Not used for the transition itself since
            Phase 4 (no history entry is written), but it *is* the identity
            the item-level write gate resolves — see below.

    Returns:
        TransitionResult describing the **lifecycle** transition:
        ``previous_state`` is ``"outdated"``, ``new_state`` is the workflow
        state the item kept throughout — except for ``GlossaryTerm`` (#2020),
        whose wire ``status`` mirrors the lifecycle flag and therefore reports
        ``"active"`` instead. See :func:`outdate` for why the lifecycle axis
        rather than the workflow axis is reported here.

    Raises:
        ValueError: The item has no backing Artifact, or is not currently
            flagged as outdated.
        PermissionDeniedError: An explicit item-level rule grants the caller
            only ``read`` on the artifact.
        NotFoundError: An explicit item-level ``none`` rule applies (the rule
            must not double as an existence oracle).
    """
    item_id_uuid = UUID(str(item_id))
    workspace_uuid = UUID(str(workspace_id))

    artifact_id = _artifact_id_for(item_id_uuid, item_type)
    if artifact_id is None:
        raise ValueError("item has no backing artifact")

    # Soft-delete and restore are two halves of the same write, so they must
    # answer to the same gate. ``delete_*`` in every CRUD service enforces the
    # item-level rule set (#1716), but a restore used to check only the coarse
    # workspace RBAC of the transport above it — a caller holding an explicit
    # ``read`` (or ``none``) rule on one artifact could therefore re-publish
    # the very artifact it may only read.
    #
    # The gate lives HERE, in the one function every transport funnels through,
    # and not in ``WorkflowFacade.reactivate``: the REST action goes through
    # the facade, but six MCP tool groups (generic, requirements, needs,
    # architecture, tests, diagram) call this function directly, so a
    # facade-only guard would leave the whole MCP surface open — and the same
    # guard copied into each of those handlers would drift.
    #
    # ``ServiceBase._assert_item_write_permission`` is reused verbatim so the
    # verdict cannot diverge from the delete path: ``read`` → 403
    # ``PermissionDeniedError``, explicit ``none`` → 404 ``NotFoundError``, no
    # rule → RBAC alone decides. Imported lazily: ``application.base`` pulls in
    # the event bus and the ORM, and the layer below must stay importable
    # without it (same pattern as the notification import in ``transition``).
    from application.base import ServiceBase

    ServiceBase._assert_item_write_permission(
        ctx, artifact_id, workspace_id=workspace_uuid
    )

    with transaction.atomic():
        current_flag = (
            Artifact.objects.filter(pk=artifact_id)
            .values_list("lifecycle_status", flat=True)
            .first()
        )
        if current_flag != OUTDATED_STATUS:
            raise ValueError("item is not outdated")

        _set_lifecycle_status(item_id_uuid, item_type, LifecycleStatus.ACTIVE)

        state = _get_lifecycle().get_item_state(
            item_id_uuid, item_type, workspace_uuid
        )
        # #2020: GlossaryTerm is the one workflow-tracked item type whose wire
        # ``status`` is derived from the backing Artifact's soft-delete flag
        # ("active"/"outdated", see GlossaryTermDTO.from_orm) instead of from
        # WorkflowItemState.current_state — its workflow states are
        # draft/in_review/approved/deprecated. Reporting the preserved workflow
        # state here made ``glossary.reactivate`` answer ``status="draft"`` while
        # ``glossary.get``/``glossary.query`` answer ``status="active"`` for the
        # very same term. Align only the reported value: the state row and the
        # workflow definition (including ``glossary_term_default.states[0]``)
        # stay untouched.
        new_state = (
            LifecycleStatus.ACTIVE.value
            if item_type == "GlossaryTerm"
            else (state.current_state if state is not None else "")
        )
        # Reactivate counts as a transition for the reaction rules (SPEC
        # 4.4/6.6): the rule sees "outdated" and the workflow state the item
        # returns to. The hook receives the real workflow state even for
        # GlossaryTerm, whose reported wire value above is "active".
        _run_transition_hook(
            ctx,
            item_id_uuid,
            item_type,
            OUTDATED_STATUS,
            state.current_state if state is not None else "",
        )
    return TransitionResult(
        item_id=item_id_uuid,
        previous_state=OUTDATED_STATUS,
        new_state=new_state,
        history_entry_id=None,
        signature_seal=None,
    )


def initial_state_for(
    ctx: AuthContext, item_type: str, workspace_id: UUID | str
) -> str:
    """Return the workflow state a newly created item must start in (spec §4.2).

    An artifact created by an ``actor_type="agent"`` principal starts in
    ``"proposed"`` — but only when the workspace's resolved graph for this item
    type actually knows that state. A ``minimal``-preset workspace, or one whose
    admin removed the state from its customized definition, keeps the normal
    initial state; graph membership is the ONLY switch (no preset lookup here).

    This is the single seam the spec's risk section demands: every ``create_X()``
    service reaches the workflow engine through
    :func:`initialize_workflow_states`, which calls this. There is no per-service
    copy to forget.

    Never raises: the ``create_X()`` callers swallow workflow-init exceptions, so
    a raise here would silently produce artifacts with no workflow state at all.
    An unresolvable definition degrades to ``"draft"``, which is what the caller
    would have got before this feature existed.

    Args:
        ctx: The resolved request identity.
        item_type: Entity type (e.g. "Requirement").
        workspace_id: Workspace the item belongs to.

    Returns:
        The state name to seed ``WorkflowItemState.current_state`` with.
    """
    from .definition_store import PROPOSED_STATE

    try:
        dto = _get_store().get_definition(UUID(str(workspace_id)), item_type)
    except Exception:  # noqa: BLE001 — see the docstring: never raise
        return "draft"

    if ctx.actor_type == "agent" and PROPOSED_STATE in dto.states:
        return PROPOSED_STATE
    return dto.initial_state


def initialize_workflow_states(
    item_ids: list[UUID | str],
    item_type: str,
    workspace_id: UUID | str,
    ctx: AuthContext,
) -> list[WorkflowItemState]:
    """Create initial workflow states for a list of items (IF-WE-EXT-IN-002).

    REQ-L2-WE-005.

    Args:
        item_ids:     List of item UUIDs (or UUID strings).
        item_type:    Entity type.
        workspace_id: Workspace UUID.
        ctx:          AuthContext (tenant_id extracted for scoping).

    Returns:
        List of created WorkflowItemState instances (empty list for empty input).

    Raises:
        WorkflowDefinitionError: No definition found for workspace/type.
        WorkflowStateError:      ORM error during batch create.
    """
    uuid_ids = [UUID(str(i)) for i in item_ids]
    workspace_uuid = UUID(str(workspace_id))
    resolved_initial = initial_state_for(ctx, item_type, workspace_uuid)
    return _get_lifecycle().initialize_workflow_states(
        item_ids=uuid_ids,
        item_type=item_type,
        workspace_id=workspace_uuid,
        initial_state=resolved_initial,
        proposed_by=ctx.agent_label or str(ctx.user_id),
    )


def is_approval_gate(transition_dto: TransitionDefinitionDTO) -> bool:
    """True if *transition_dto* is a genuine human approval decision.

    A transition an ``editor`` can already take unsupervised (its
    ``allowed_roles`` includes ``"editor"``) is a self-service submission step
    (e.g. ``draft -> in_review``), not an approval. A transition restricted to
    ``approver``/``admin`` (no ``editor``) is the real "someone signed off on
    this" gate. Shared by ``AiDerivationService._auto_approve`` (Phase 3) and
    the ``review.*`` MCP tool group (Phase 5) so neither layer imports from
    the other for this concept.
    """
    return "editor" not in transition_dto.allowed_roles


def get_definition(
    workspace_id: UUID | str, item_type: str
) -> WorkflowDefinitionDTO:
    """Return the active WorkflowDefinitionDTO for a workspace/type.

    IF-WE-INT-001 exposed at the service boundary for downstream read access.

    Raises:
        WorkflowDefinitionError: No definition found.
    """
    return _get_store().get_definition(workspace_id, item_type)


def get_workflow_json(workspace_id: UUID | str, item_type: str) -> dict[str, Any]:
    """Return the raw ``workflow_json`` document, or ``{}`` when unconfigured.

    Exposed at the service boundary (ADR-01, issue #124) for the ``review.*``
    MCP tools, which pair it with :func:`workflow.definition_store.get_state_meta`
    to read per-state metadata such as ``auto_approve_target``. That metadata is
    intentionally absent from :class:`WorkflowDefinitionDTO`, so
    :func:`get_definition` cannot serve this need.

    Never raises for "not configured" — an unconfigured workspace yields ``{}``,
    which ``get_state_meta`` handles as "no metadata".
    """
    return _get_store().get_workflow_json(workspace_id, item_type)


def resolve_item_type(workspace_id: UUID | str, item_type: str) -> str | None:
    """Resolve *item_type* to the workspace's stored spelling (issue #1356).

    Exposed at the service boundary (ADR-01) for the ``review.*`` MCP tools:
    their ``item_type`` parameter is a free string, while every engine lookup
    (``get_definition``, ``get_available_transitions``' item-state read,
    ``list_item_states``) matches it exactly — a case-mismatched value found
    nothing, degraded to ``current_state=None`` and produced the misleading
    "No approval-shaped transition is available from 'None'". The MCP layer
    resolves the caller's spelling through this seam before calling the
    facade; see :meth:`WorkflowDefinitionStore.resolve_item_type` for the
    matching rules.

    Requires an active ``TenantContext`` (tenant-scoped ORM read).

    Returns:
        The stored ``item_type`` spelling, or ``None`` when this workspace has
        no definition for that type.
    """
    return _get_store().resolve_item_type(workspace_id, item_type)


def list_item_states(
    workspace_id: UUID | str,
    *,
    tenant_id: UUID | str,
    item_type: str | None = None,
) -> QuerySet[WorkflowItemState]:
    """Return the tracked workflow states of a workspace's items.

    Exposed at the service boundary (ADR-01, issue #124) for
    ``review.list_pending``, which walks every tracked item to find those
    sitting in front of an approval gate.

    Args:
        workspace_id: Workspace to scope to.
        item_type:    Optional entity-type filter (e.g. ``"Requirement"``);
                      ``None`` returns every tracked type.
        tenant_id:    Explicit tenant filter, applied on top of the
                      tenant-scoped ``objects`` manager — keyword-only so a
                      caller cannot silently pass it positionally and end up
                      with a cross-tenant read.

    Returns:
        Lazy ``QuerySet`` of ``WorkflowItemState`` rows.
    """
    qs = WorkflowItemState.objects.filter(
        tenant_id=tenant_id, workspace_id=workspace_id
    )
    if item_type:
        qs = qs.filter(item_type=item_type)
    return qs


def get_available_transitions(
    item_id: UUID | str,
    item_type: str,
    workspace_id: UUID | str,
) -> AvailableTransitions:
    """Return the current state and allowed next transitions for an item (REQ-143).

    Used by the REST/MCP layers to drive a transition-aware UI: the caller
    renders only the returned ``transitions`` as available moves and shows
    ``current_state`` read-only when the list is empty.

    REQ-160: when the item has no ``WorkflowItemState`` yet but a workflow
    definition exists for its workspace/type, the state is lazily created at the
    definition's initial state instead of returning a dead, empty transition
    list. This is idempotent and race-safe (see
    ``StateLifecycleManager.ensure_item_state``), so a subsequent call is a
    no-op and never resets an existing state. The tenant context must be active
    (the WorkflowFacade sets it before delegating here).

    Never raises for the "no definition configured" case — it returns an
    ``AvailableTransitions`` with an empty ``transitions`` tuple so callers can
    treat "not configured" and "no move available" uniformly.

    Args:
        item_id:      UUID of the item.
        item_type:    Entity type (e.g. "Requirement").
        workspace_id: Workspace UUID.

    Returns:
        AvailableTransitions(current_state, states, transitions).
    """
    item_id_uuid = UUID(str(item_id))
    workspace_uuid = UUID(str(workspace_id))

    lifecycle = _get_lifecycle()
    item_state = lifecycle.get_item_state(item_id_uuid, item_type, workspace_uuid)

    try:
        dto = _get_store().get_definition(workspace_uuid, item_type)
    except WorkflowDefinitionError:
        # No workflow configured at all for this workspace/type — cannot
        # initialise a state without a definition. Degrade to a read-only view.
        current_state = item_state.current_state if item_state is not None else None
        return AvailableTransitions(
            current_state=current_state, states=(), transitions=()
        )

    # REQ-160: lazily auto-initialise a missing state to the initial state.
    # Best-effort: a failure to create (e.g. no active tenant context in a
    # direct low-level call) must not break the read — fall back to the
    # definition's initial state for display without persisting.
    if item_state is None:
        try:
            item_state = lifecycle.ensure_item_state(
                item_id_uuid, item_type, workspace_uuid, dto.initial_state
            )
        except Exception:  # noqa: BLE001 — read path must never hard-fail
            item_state = None

    current_state = (
        item_state.current_state if item_state is not None else dto.initial_state
    )
    allowed = tuple(
        t for t in dto.transitions if t.from_state == current_state
    )
    return AvailableTransitions(
        current_state=current_state, states=dto.states, transitions=allowed
    )


def get_history(
    item_id: UUID | str,
    item_type: str,
    workspace_id: UUID | str,
) -> list[WorkflowHistoryEntry]:
    """Return the append-only transition history for an item (REQ-144).

    Read-only. Used by the REST/MCP layers to render a "History" view of
    workflow transitions (state changes, actor, timestamp, whether the
    transition passed a SignatureGate). Never raises for the "no state yet"
    case — returns an empty list so callers can treat "not configured" and
    "no history yet" uniformly.

    Args:
        item_id:      UUID of the item.
        item_type:    Entity type (e.g. "Requirement").
        workspace_id: Workspace UUID.

    Returns:
        WorkflowHistoryEntry list ordered oldest-first (chronological).
    """
    item_id_uuid = UUID(str(item_id))
    workspace_uuid = UUID(str(workspace_id))

    return _get_lifecycle().get_history(
        item_id_uuid, item_type, workspace_uuid
    )


def outdated_item_ids(
    item_type: str, *, tenant_id: UUID | str | None = None
) -> QuerySet[UUID]:
    """Return the entity ids currently soft-deleted for *item_type*.

    Datenmodell-Konsolidierung Phase 4 (Decision D-3): reads
    ``Artifact.lifecycle_status``, which is now the **single** soft-delete
    flag. It still returns *entity* ids (not Artifact ids), so every existing
    caller keeps working unchanged.

    **This is the only correct way to ask "is it soft-deleted?".** Its former
    sibling ``workflow.state_reader.item_ids_in_state(item_type, "outdated",
    ...)`` no longer answers that question: :func:`outdate` stopped writing
    ``current_state = "outdated"`` in Phase 4, so that call now matches
    nothing. Use :func:`item_ids_with_status` when the state name is a runtime
    value that *might* be ``"outdated"``.

    **Contract: this matches the soft-delete flag and nothing else —
    deliberately.** Do not "generalise" it to also match states flagged
    ``is_outdated_equivalent`` in the workflow definition's ``state_meta``:
    that flag marks a preset's terminal dead-end (``"deprecated"``,
    ``"Rejected"``, ``"Wontfix"``, ``"Closed"``) so that automatic policies
    never transition *into* it — it is not a visibility marker. Honouring it
    here would hide every ``deprecated`` ArchitectureElement / GlossaryTerm /
    Diagram from lists, audit rules, validators and the workspace context.
    It would also cost the laziness of the returned queryset, which callers
    embed as an ``id__in=`` subquery: ``state_meta`` is per workspace, so the
    state names could no longer be resolved without a second, materialised
    query.

    Args:
        item_type: Entity type key (e.g. ``"ArchitectureElement"``). An
            unbacked type yields an empty queryset rather than raising, so a
            caller filtering on a type with no Artifact backing degrades to
            "nothing is soft-deleted" instead of a 500.
        tenant_id: When given, queries via the ``unscoped`` manager with an
            explicit tenant filter — for call sites that run outside a
            request-scoped ``TenantContext`` and already do explicit
            tenant filtering (mirrors the ``Model.unscoped.filter(tenant_id=...)``
            pattern used throughout ``traceability/audit/``). When ``None``
            (default), uses the tenant-scoped ``objects`` manager, which
            relies on the active thread-local ``TenantContext`` — the normal
            case for request-scoped service calls.

    Returns:
        Lazy ``QuerySet`` of entity UUIDs — pass to
        ``qs.exclude(id__in=outdated_item_ids(...))``.
    """
    return outdated_ids(item_type, tenant_id=tenant_id)


def item_ids_with_status(
    item_type: str, status: str, *, tenant_id: UUID | str | None = None
) -> QuerySet[UUID]:
    """Return the entity ids whose wire-level ``status`` equals *status*.

    Since Datenmodell-Konsolidierung Phase 4 the wire value ``"outdated"``
    lives on a different axis than every other status value: it is
    ``Artifact.lifecycle_status``, not ``WorkflowItemState.current_state``
    (Decision D-3). Every other value is still a genuine workflow state.

    Use this — not ``state_reader.item_ids_in_state`` — whenever *status* is a
    **runtime value** (a REST/MCP query parameter) that could be
    ``"outdated"``. ``item_ids_in_state`` deliberately stays a literal
    workflow-state match, so passing ``"outdated"`` to it silently matches
    nothing.

    Args:
        item_type: Entity type key (e.g. ``"Adr"``).
        status:    Wire-level status value to match.
        tenant_id: Optional explicit tenant filter, keyword-only. Same
            semantics as :func:`outdated_item_ids`.

    Returns:
        Lazy ``QuerySet`` of entity UUIDs, usable as an ``__in`` subquery.
    """
    if status == OUTDATED_STATUS:
        return outdated_item_ids(item_type, tenant_id=tenant_id)
    return item_ids_in_state(item_type, status, tenant_id=tenant_id)


@dataclass(frozen=True)
class DerivedStateSets:
    """The workflow states of one item type, grouped by what they mean for KPIs.

    A single derivation feeds every "how many are still open?" question, so the
    three sets can never disagree with each other:

    * ``terminal_positive`` — states that count as *done, successfully* (what
      :func:`terminal_positive_states` returns; SYSTEMAUDIT SA-56).
    * ``outdated_equivalent`` — states flagged ``is_outdated_equivalent``
      (e.g. "deprecated", "wontfix", "rejected"): dead ends, not completions.
    * ``awaiting_approval`` — states that are neither the initial state, nor
      terminal-positive, nor outdated-equivalent: work that has been submitted
      and is waiting for a human decision (for ``ccb_approval`` that is exactly
      ``{"submitted", "under_review"}``, for a review lifecycle ``in_review``).
      Derived from the workspace's actual graph, never a hardcoded literal.
    """

    terminal_positive: frozenset[str]
    outdated_equivalent: frozenset[str]
    awaiting_approval: frozenset[str]


def _terminal_positive_from_parts(
    states: Sequence[str],
    transitions: Iterable[tuple[str, str, Iterable[str]]],
    workflow_json: dict,
) -> frozenset[str]:
    """Pure core of :func:`terminal_positive_states` (no DB access).

    Args:
        states:        Every state name declared by the definition.
        transitions:   ``(from_state, to_state, allowed_roles)`` triples.
        workflow_json: The raw definition document (for ``state_meta``).

    Returns:
        The terminal-positive subset of *states*.
    """
    if not states:
        return frozenset()

    transitions = list(transitions)

    def _is_outdated_equivalent(state: str) -> bool:
        return bool(get_state_meta(workflow_json, state).get("is_outdated_equivalent"))

    adjacency: dict[str, list[str]] = {}
    gate_targets: set[str] = set()
    for from_state, to_state, allowed_roles in transitions:
        adjacency.setdefault(from_state, []).append(to_state)
        # Mirrors :func:`is_approval_gate` — a transition without "editor"
        # is a genuine approver/admin sign-off.
        if "editor" not in set(allowed_roles):
            gate_targets.add(to_state)

    def _reachable_from(start: str) -> set[str]:
        seen = {start}
        stack = [start]
        while stack:
            current = stack.pop()
            for nxt in adjacency.get(current, ()):
                if nxt not in seen:
                    seen.add(nxt)
                    stack.append(nxt)
        return seen

    if gate_targets:
        candidates: set[str] = set()
        for target in gate_targets:
            candidates |= _reachable_from(target)
    else:
        candidates = {s for s in states if not adjacency.get(s)}

    # SYSTEMAUDIT AP-7 review MEDIUM-2: a naive forward-reachability walk from
    # each gate target is fooled by back-edges. If the workflow has a rework
    # transition that leads from *any* state reachable-from-the-gate back to
    # (or past) the initial_state — e.g. a ccb_approval-style
    # "rejected -> draft" edge sitting downstream of "under_review -> rejected"
    # — `_reachable_from(gate_target)` walks straight through it and pulls in
    # practically the entire graph, because `_is_outdated_equivalent` only
    # filters the literal "rejected"/"deprecated" state, not everything
    # reachable *from* it. Such a state is not a genuine terminal-positive
    # completion: it can still cycle back to square one, so it must keep
    # counting as "open". Fix: drop every candidate from which initial_state
    # is (still) reachable — i.e. every state that sits on a cycle back to the
    # start, not just a true dead end. This also naturally excludes
    # initial_state itself if it ever ended up in `candidates` (it trivially
    # reaches itself), which is correct — the starting state is never
    # terminal-positive. With the 3 current requirement presets this is a
    # no-op (verified — no preset has a cycle back to its initial_state from
    # gate-reachable territory), but it is one Workflow-Editor click away from
    # silently breaking count_open_requirements (SA-56) for a custom/
    # extended-tier workflow with a rework transition.
    initial_state = states[0]
    candidates = {s for s in candidates if initial_state not in _reachable_from(s)}

    return frozenset(s for s in candidates if not _is_outdated_equivalent(s))


def state_sets_from_workflow_json(workflow_json: dict) -> DerivedStateSets:
    """Derive :class:`DerivedStateSets` from a raw ``workflow_json`` document.

    Pure (no DB access) so a bulk reader can fetch every workspace definition
    in ONE query and derive the per-workspace sets in memory — the constant-cost
    path the workspace overview (Issue #2131) needs. An empty/unconfigured
    document yields three empty sets, exactly like
    :func:`terminal_positive_states` degrading to "nothing is terminal
    positive".

    Args:
        workflow_json: A ``WorkflowEngineDefinition.workflow_json`` document.

    Returns:
        The derived state sets.
    """
    states = tuple(workflow_json.get("states", ()) or ())
    if not states:
        return DerivedStateSets(frozenset(), frozenset(), frozenset())

    transitions = tuple(
        (
            t.get("from_state", ""),
            t.get("to_state", ""),
            t.get("allowed_roles", ()),
        )
        for t in workflow_json.get("transitions", ()) or ()
    )
    terminal = _terminal_positive_from_parts(states, transitions, workflow_json)
    outdated = frozenset(
        s
        for s in states
        if get_state_meta(workflow_json, s).get("is_outdated_equivalent")
    )
    initial_state = states[0]
    awaiting = frozenset(
        s
        for s in states
        if s != initial_state and s not in terminal and s not in outdated
    )
    return DerivedStateSets(terminal, outdated, awaiting)


def terminal_positive_states(
    workspace_id: UUID | str, item_type: str
) -> frozenset[str]:
    """Return the states of *item_type*'s active workflow that count as
    "done, successfully" — i.e. **not** open work-in-progress (SYSTEMAUDIT
    SA-56).

    Naively defining "open" as ``status != "approved"`` is preset-blind: it
    silently mislabels every state that lies *beyond* "approved" (Extended's
    "implemented"/"verified") as still-open, and mislabels every state in a
    preset that has no "approved" state at all (Minimal's "done") as
    permanently open. Both are wrong the same way — the check must be
    evaluated against the workspace's *actual* active preset/workflow, not a
    hardcoded literal.

    This derives the answer generically from the workflow definition instead
    of hardcoding per-preset state name lists (which would silently rot the
    moment a preset's states are edited via the Workflow Editor, extended-tier
    custom workflows, or a future preset):

    1. A transition is a genuine approval gate iff :func:`is_approval_gate`
       says so (``allowed_roles`` excludes ``"editor"`` — reused verbatim, the
       same concept ``AiDerivationService._auto_approve`` and the ``review.*``
       MCP tools already rely on).
    2. Every state reachable (forwards, through any transition) from a gate's
       ``to_state`` — including the gate target itself — has already passed
       formal sign-off, so it is "terminal positive" territory (this also
       correctly covers Extended's "implemented"/"verified", which sit past
       the "approved" gate on the V-model's right-hand side).
    3. Presets with no approval gate at all (Minimal: every transition allows
       ``"editor"``) fall back to graph sinks — states with no outgoing
       transition — since "done" is still a real finished state even without
       a formal approver role.
    4. States flagged ``is_outdated_equivalent`` (e.g. "deprecated") are never
       terminal-positive: they are a dead end, not a successful completion,
       so they stay counted as "open" — unchanged from the pre-fix behaviour
       for that state.

    Never raises: an unconfigured workspace/item_type yields an empty
    frozenset, so callers degrade to "nothing is terminal positive" (i.e.
    every status counts as open) rather than failing the read.

    Args:
        workspace_id: Workspace whose active workflow definition is inspected.
        item_type:    Entity type key (e.g. ``"Requirement"``).

    Returns:
        Frozen set of state-name strings that are not "open".
    """
    try:
        definition = _get_store().get_definition(workspace_id, item_type)
    except WorkflowDefinitionError:
        return frozenset()
    if not definition.states:
        return frozenset()

    workflow_json = _get_store().get_workflow_json(workspace_id, item_type)
    return _terminal_positive_from_parts(
        definition.states,
        ((t.from_state, t.to_state, t.allowed_roles) for t in definition.transitions),
        workflow_json,
    )


def create_default_workflow(
    workspace_id: UUID | str,
    preset: str,
    item_type: str = "Requirement",
    tenant_id: UUID | str | None = None,
) -> WorkflowDefinitionDTO:
    """Create the preset-default workflow for a workspace (REQ-L2-WE-002).

    Typically called during workspace creation.

    Args:
        workspace_id: Target workspace UUID.
        preset:       "minimal" | "standard" | "extended".
        item_type:    Entity type (default "Requirement").
        tenant_id:    Explicit tenant UUID for bootstrap scenarios.

    Returns:
        WorkflowDefinitionDTO for the created definition.

    Raises:
        WorkflowDefinitionError: Unknown preset.
    """
    return _get_store().create_workspace_default_workflow(
        workspace_id=workspace_id,
        preset=preset,
        item_type=item_type,
        tenant_id=tenant_id,
    )


def update_custom_workflow(
    workspace_id: UUID | str,
    item_type: str,
    states: list[str],
    transitions: list[dict[str, Any]],
) -> WorkflowDefinitionDTO:
    """Validate and persist a custom workflow definition (REQ-L2-WE-002).

    Only allowed in Extended preset (REQ-L3-WE001-002).

    Args:
        workspace_id: Target workspace UUID.
        item_type:    Entity type.
        states:       New state list (minimum 2).
        transitions:  New transition list (minimum 1).

    Returns:
        Persisted WorkflowDefinitionDTO.

    Raises:
        WorkflowNotConfigurableError: Preset does not allow custom workflows.
        WorkflowDefinitionError:      Structural validation failure.
        OrphanedStateError:           Items exist in states being removed.
    """
    try:
        dto = _get_store().validate_and_persist_custom(
            workspace_id=workspace_id,
            item_type=item_type,
            states=states,
            transitions=transitions,
        )
    except WorkflowDefinitionError as exc:
        msg = str(exc)
        if "not configurable" in msg or "only allowed in extended" in msg:
            raise WorkflowNotConfigurableError(msg) from exc
        raise
    # Invalidate validator cache after definition change
    _get_validator().invalidate_cache(str(workspace_id), item_type)
    return dto


# ---------------------------------------------------------------------------
# Edit-mode definition mutations (REQ-177 — Workflow Editor Phase 2)
#
# Thin wrappers over the store's granular mutations. Each invalidates the
# validator cache (the definition changed) and remaps the preset-gate error to
# WorkflowNotConfigurableError, mirroring update_custom_workflow. Structural /
# reference / orphan errors propagate unchanged so the REST layer can map them
# to precise HTTP statuses (400 vs 409).
# ---------------------------------------------------------------------------

# Entity types provisioned with a fixed per-entity preset (canonical registry:
# ``workflow.item_types.WORKFLOW_ITEM_TYPE_PRESETS``, Plan F F2-T2).
# "Requirement" and "WorkItem" use the workspace tier instead and are resolved
# dynamically in initialize_definition.
_ENTITY_DEFAULT_PRESET: dict[str, str] = dict(WORKFLOW_ITEM_TYPE_PRESETS)


def _resolve_workspace_tier(workspace_id: UUID | str) -> str:
    """Return a valid workflow tier for *workspace_id*.

    The persisted preset config is authoritative. Legacy workspaces without a
    usable config fall back to their denormalized ``Workspace.preset`` tier,
    then to ``standard``. Invalid values never reach the preset store.
    """
    from persistence.models import Workspace
    from presets.models import WorkspacePresetConfig

    config = (
        WorkspacePresetConfig.objects.filter(workspace_id=str(workspace_id))
        .only("active_tier")
        .first()
    )
    if config is not None and config.active_tier in WORK_ITEM_TIERS:
        return config.active_tier

    workspace = Workspace.objects.filter(id=str(workspace_id)).only("preset").first()
    if workspace is not None and isinstance(workspace.preset, dict):
        tier = workspace.preset.get("tier")
        if tier in WORK_ITEM_TIERS:
            return tier

    return "standard"


def resolve_default_preset(workspace_id: UUID | str, item_type: str) -> str:
    """Resolve the preset a workspace would use for *item_type*.

    The single source of truth shared by the initializer below and the
    read-only workflow-definition endpoint (P1.5 / M-7): an uninitialized
    definition must name the preset it *would* be seeded with instead of
    answering ``preset: null``.

    Resolution order:

    1. A fixed per-entity preset from the canonical registry
       (:data:`_ENTITY_DEFAULT_PRESET`) — e.g. ``Adr`` → ``adr_default``.
    2. Otherwise the workspace's valid active tier: ``Requirement`` uses the
       tier name itself, ``WorkItem`` maps it to ``work_item_<tier>``. Invalid
       or missing tier configuration falls back to ``standard`` so the value
       is always usable.

    Requires an active ``TenantContext`` (the preset config and workspace
    reads are tenant-scoped).
    """
    preset = _ENTITY_DEFAULT_PRESET.get(item_type)
    if preset is not None:
        return preset

    tier = _resolve_workspace_tier(workspace_id)
    if item_type == "WorkItem":
        return WORK_ITEM_PRESET_BY_TIER[tier]

    # Requirement and custom item types retain the tier-name graph fallback.
    return tier


def _persist_edit(fn_name: str, workspace_id: UUID | str, item_type: str, *args, **kwargs):
    """Call a store mutation, remap the preset gate, invalidate the cache."""
    store = _get_store()
    try:
        dto = getattr(store, fn_name)(workspace_id, item_type, *args, **kwargs)
    except WorkflowDefinitionError as exc:
        msg = str(exc)
        if "not configurable" in msg or "only allowed in extended" in msg:
            raise WorkflowNotConfigurableError(msg) from exc
        raise
    _get_validator().invalidate_cache(str(workspace_id), item_type)
    return dto


def add_definition_state(
    workspace_id: UUID | str, item_type: str, name: str
) -> WorkflowDefinitionDTO:
    """Append a state to the definition (REQ-177)."""
    return _persist_edit("add_state", workspace_id, item_type, name)


def rename_definition_state(
    workspace_id: UUID | str, item_type: str, old_name: str, new_name: str
) -> WorkflowDefinitionDTO:
    """Rename a state and rewire its transitions (REQ-177)."""
    return _persist_edit(
        "rename_state", workspace_id, item_type, old_name, new_name
    )


def delete_definition_state(
    workspace_id: UUID | str, item_type: str, name: str
) -> WorkflowDefinitionDTO:
    """Delete a fully-disconnected state (REQ-177)."""
    return _persist_edit("delete_state", workspace_id, item_type, name)


def add_definition_transition(
    workspace_id: UUID | str,
    item_type: str,
    from_state: str,
    to_state: str,
    allowed_roles: list[str] | None = None,
    requires_change_reason: bool = False,
    signature_gate: bool = False,
    change_impact_gate: bool = False,
    change_impact_refresh: bool = False,
    change_set_freeze: bool = False,
) -> WorkflowDefinitionDTO:
    """Add a transition between two existing states (REQ-177)."""
    return _persist_edit(
        "add_transition",
        workspace_id,
        item_type,
        from_state,
        to_state,
        allowed_roles,
        requires_change_reason,
        signature_gate,
        change_impact_gate,
        change_impact_refresh,
        change_set_freeze,
    )


def update_definition_transition(
    workspace_id: UUID | str,
    item_type: str,
    from_state: str,
    to_state: str,
    *,
    allowed_roles: list[str] | None = None,
    requires_change_reason: bool | None = None,
    signature_gate: bool | None = None,
    change_impact_gate: bool | None = None,
    change_impact_refresh: bool | None = None,
    change_set_freeze: bool | None = None,
) -> WorkflowDefinitionDTO:
    """Edit an existing transition's rule metadata (REQ-177)."""
    return _persist_edit(
        "update_transition",
        workspace_id,
        item_type,
        from_state,
        to_state,
        allowed_roles=allowed_roles,
        requires_change_reason=requires_change_reason,
        signature_gate=signature_gate,
        change_impact_gate=change_impact_gate,
        change_impact_refresh=change_impact_refresh,
        change_set_freeze=change_set_freeze,
    )


def delete_definition_transition(
    workspace_id: UUID | str, item_type: str, from_state: str, to_state: str
) -> WorkflowDefinitionDTO:
    """Delete a transition (REQ-177)."""
    return _persist_edit(
        "delete_transition", workspace_id, item_type, from_state, to_state
    )


def initialize_definition(
    workspace_id: UUID | str,
    item_type: str,
    tenant_id: UUID | str | None = None,
) -> WorkflowDefinitionDTO:
    """Create the preset-default workflow for an entity type that has none (REQ-177).

    Idempotent: if a definition already exists it is returned unchanged. Fixed
    entity types use the canonical registry, Requirement uses the workspace's
    valid active tier, and WorkItem maps that tier to ``work_item_<tier>``.
    Custom item types retain the tier-name fallback.
    """
    preset = resolve_default_preset(workspace_id, item_type)
    dto = _get_store().create_workspace_default_workflow(
        workspace_id=workspace_id,
        preset=preset,
        item_type=item_type,
        tenant_id=tenant_id,
    )
    _get_validator().invalidate_cache(str(workspace_id), item_type)
    return dto


def reset_definition_to_global(
    workspace_id: UUID | str, item_type: str
) -> WorkflowDefinitionDTO:
    """Reset a workspace definition to its inherited global default (REQ-180).

    Raises:
        WorkflowDefinitionError: No workspace definition exists.
        NoGlobalSourceError: ``source_global`` is null (nothing to reset to).
    """
    dto = _get_store().reset_to_global(workspace_id, item_type)
    _get_validator().invalidate_cache(str(workspace_id), item_type)
    return dto


def check_downgrade_compatibility(
    workspace_id: UUID | str,
    target_preset: str,
    item_type: str = "Requirement",
) -> None:
    """Check whether a preset downgrade is safe (REQ-L2-WE-007).

    Raises:
        WorkflowDowngradeBlockedError: Items in incompatible states.
        WorkflowDefinitionError:       Unknown target preset.
    """
    try:
        _get_store().check_downgrade_compatibility(
            workspace_id=workspace_id,
            target_preset=target_preset,
            item_type=item_type,
        )
    except PresetDowngradeBlockedError as exc:
        raise WorkflowDowngradeBlockedError(str(exc)) from exc


# ---------------------------------------------------------------------------
# Public surface declaration
# ---------------------------------------------------------------------------

__all__ = [
    "transition",
    "outdate",
    "assert_agent_may_not_remove_proposal",
    "assert_agent_may_not_delete_proposed_artifact",
    "reactivate",
    "initialize_workflow_states",
    "initial_state_for",
    "get_definition",
    "get_workflow_json",
    "resolve_item_type",
    "get_available_transitions",
    "is_approval_gate",
    "list_item_states",
    "get_history",
    "outdated_item_ids",
    "item_ids_with_status",
    "OUTDATED_STATUS",
    "terminal_positive_states",
    "DerivedStateSets",
    "state_sets_from_workflow_json",
    "create_default_workflow",
    "update_custom_workflow",
    "resolve_default_preset",
    "add_definition_state",
    "rename_definition_state",
    "delete_definition_state",
    "add_definition_transition",
    "update_definition_transition",
    "delete_definition_transition",
    "initialize_definition",
    "reset_definition_to_global",
    "check_downgrade_compatibility",
    "TransitionResult",
    "AvailableTransitions",
    "WorkflowTransitionError",
    "WorkflowNotConfigurableError",
    "WorkflowDowngradeBlockedError",
    # Re-export for downstream convenience
    "WorkflowConflictError",
    "WorkflowStateError",
    "WorkflowDefinitionError",
    "OrphanedStateError",
    "StateReferencedError",
    "NoGlobalSourceError",
    "current_state",
    "current_states",
    "item_ids_in_state",
]
