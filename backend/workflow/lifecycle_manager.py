"""
COMP-WE-003 StateLifecycleManager — Atomic state init, mutation, append-only history.

leaf_id : COMP-WE-003
req_id  : REQ-L2-WE-003, REQ-L2-WE-005, REQ-L2-WE-006
          REQ-L3-WE003-001, REQ-L3-WE003-002, REQ-L3-WE003-003

IF-WE-EXT-IN-002 : incoming from ApplicationService — initialize(item_ids[], …)
IF-WE-INT-002    : incoming ValidationResult from TransitionValidator
IF-WE-INT-003    : outgoing to WorkflowDefinitionStore — StateQuery for initial_state
IF-WE-EXT-OUT-001: outgoing to PersistenceLayer — ORM writes on WorkflowItemState,
                   WorkflowHistoryEntry

Architecture:
    docs/se/L1/Gesamtsystem/L2/WorkflowEngineSystem/Components/
    COMP-WE-003_StateLifecycleManager/
    L3_COMP-WE-003_StateLifecycleManager_Architecture.md
"""
from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import UUID

from django.db import transaction

from .definition_store import WorkflowDefinitionStore
from .models import WorkflowEngineDefinition, WorkflowHistoryEntry, WorkflowItemState
from .transition_validator import ValidationResult

# ---------------------------------------------------------------------------
# Custom exceptions
# ---------------------------------------------------------------------------


class WorkflowConflictError(Exception):
    """Raised when Optimistic Locking detects a concurrent update (409).

    REQ-L2-WE-003 (atomicity), ADR-L3-WE003-02.
    """


class WorkflowStateError(Exception):
    """Generic domain error from StateLifecycleManager."""


# ---------------------------------------------------------------------------
# COMP-WE-003  StateLifecycleManager
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class TransitionOutcome:
    """Result returned by perform_transition.

    Attributes:
        item_state_id: PK of the updated WorkflowItemState.
        history_entry_id: PK of the new WorkflowHistoryEntry.
        previous_state: State before the transition.
        new_state: State after the transition.
        signature_seal: HMAC-SHA256 seal if SignatureGate was used.
    """

    item_state_id: UUID
    history_entry_id: UUID
    previous_state: str
    new_state: str
    signature_seal: str | None = None


class StateLifecycleManager:
    """Manages WorkflowItemState lifecycle and append-only history.

    COMP-WE-003 (REQ-L2-WE-003, REQ-L2-WE-005, REQ-L2-WE-006).

    All operations are tenant-scoped; the caller must have set
    TenantContext before invoking any method.
    """

    def __init__(
        self, definition_store: WorkflowDefinitionStore | None = None
    ) -> None:
        self._store = definition_store or WorkflowDefinitionStore()

    # -- Initialization (REQ-L2-WE-005, REQ-L3-WE003-001) --------------------

    @transaction.atomic
    def initialize_workflow_states(
        self,
        item_ids: list[UUID],
        item_type: str,
        workspace_id: UUID,
        initial_state: str | None = None,
        proposed_by: str = "",
    ) -> list[WorkflowItemState]:
        """Create initial WorkflowItemState records for all item_ids.

        IF-WE-EXT-IN-002.

        All records are created in a single atomic transaction.  If any insert
        fails the whole batch is rolled back (REQ-L3-WE003-001).

        Args:
            item_ids:     List of item UUIDs to initialise.
            item_type:    Entity type string.
            workspace_id: Workspace UUID.
            initial_state: Overrides the definition's own initial state. Used
                by the agent-proposal path (spec §4.2), which seeds "proposed"
                instead. None keeps the historical behaviour for every other
                caller.

        Returns:
            List of created WorkflowItemState instances.

        Raises:
            WorkflowStateError: No WorkflowDefinition found, or no item_ids.
        """
        if not item_ids:
            return []

        # IF-WE-INT-003 — query COMP-WE-001 for initial_state
        dto = self._store.get_definition(workspace_id, item_type)
        if initial_state is None:
            initial_state = dto.initial_state

        # Resolve the definition ORM record for the FK
        definition_record = WorkflowEngineDefinition.objects.filter(
            workspace_id=str(workspace_id), item_type=item_type
        ).first()
        if definition_record is None:
            raise WorkflowStateError(
                f"No WorkflowDefinition found for workspace={workspace_id}, "
                f"item_type={item_type}"
            )

        created: list[WorkflowItemState] = []
        seeded_off_default = initial_state != dto.initial_state
        for item_id in item_ids:
            state = WorkflowItemState.objects.create(
                item_id=item_id,
                item_type=item_type,
                workspace_id=workspace_id,
                definition=definition_record,
                current_state=initial_state,
            )
            created.append(state)

            if not seeded_off_default:
                continue

            # Spec §4.2: "wer hat vorgeschlagen" lives in the history entry.
            # Nothing wrote one at initialization before this — a plain
            # initialization is not a transition and needs no record, but a
            # proposal does, because it is the only provenance the artifact has.
            # ``from_state=""`` marks "came into existence here".
            #
            # Plan deviation: no status/lifecycle mirror sync here (the plan's
            # text called for one). Datenmodell-Konsolidierung Phase 1/Task 24
            # (merged since the plan was written) removed the per-entity status
            # mirror columns entirely -- WorkflowItemState.current_state is now
            # the sole store, so there is nothing left to keep in sync. The
            # history entry alone (same shape perform_transition already
            # writes, `.unscoped.create` + explicit tenant_id) is now the full
            # scope of this task.
            WorkflowHistoryEntry.unscoped.create(
                item_state=state,
                from_state="",
                to_state=initial_state,
                transitioned_by=proposed_by or "agent",
                transitioned_at=datetime.now(UTC),
                change_reason="",
                workspace_id=workspace_id,
                tenant_id=state.tenant_id,
            )

        return created

    @transaction.atomic
    def ensure_item_state(
        self,
        item_id: UUID,
        item_type: str,
        workspace_id: UUID,
        initial_state: str,
    ) -> WorkflowItemState:
        """Idempotently return the item's WorkflowItemState, creating it if absent.

        REQ-160: an artifact that never received a WorkflowItemState (legacy /
        seeded rows, or a create-time init that was skipped) must not be a dead
        end. This lazily provisions the state at ``initial_state`` so the
        transitions API can expose the allowed moves instead of an empty list.

        Idempotent and race-safe: if a row already exists — or a concurrent
        writer wins the insert (violating the unique (tenant, item_id,
        item_type) constraint) — the existing row is returned unchanged, so no
        state or version is ever reset (no breaking change for initialised
        items).

        Args:
            item_id:       UUID of the item.
            item_type:     Entity type string.
            workspace_id:  Workspace UUID.
            initial_state: State to seed a freshly created row with (the
                           definition's initial state).

        Returns:
            The existing or newly created WorkflowItemState.

        Raises:
            WorkflowStateError: No WorkflowDefinition record for the FK.
        """
        existing = self.get_item_state(item_id, item_type, workspace_id)
        if existing is not None:
            return existing

        definition_record = WorkflowEngineDefinition.objects.filter(
            workspace_id=str(workspace_id), item_type=item_type
        ).first()
        if definition_record is None:
            raise WorkflowStateError(
                f"No WorkflowDefinition found for workspace={workspace_id}, "
                f"item_type={item_type}"
            )

        from django.db import IntegrityError

        try:
            # H-78: the insert runs in its own savepoint. Without it the
            # IntegrityError of the losing side of an insert race marks the
            # OUTER transaction rollback-only, so the recovery read below
            # raised TransactionManagementError instead of returning the
            # winner's row. The savepoint rolls back only the failed insert.
            with transaction.atomic():
                return WorkflowItemState.objects.create(
                    item_id=item_id,
                    item_type=item_type,
                    workspace_id=workspace_id,
                    definition=definition_record,
                    current_state=initial_state,
                )
        except IntegrityError:
            # A concurrent request created the row first — return that one.
            row = self.get_item_state(item_id, item_type, workspace_id)
            if row is None:
                raise
            return row

    # -- State mutation (REQ-L2-WE-003, REQ-L3-WE003-002) ---------------------

    def lock_item_state(
        self, item_id: UUID, item_type: str, workspace_id: UUID
    ) -> WorkflowItemState:
        """SELECT ... FOR UPDATE the item's state row and return it (CR-08).

        The row-level lock is held until the end of the surrounding
        transaction, so everything the caller derives from the returned row
        (current state, version) is guaranteed to still be true when it acts
        on it. This is the single place that read is expressed, so the lock and
        the section that must observe the locked row cannot drift apart.

        Args:
            item_id:       UUID of the item.
            item_type:     Entity type string.
            workspace_id:  Workspace UUID.

        Returns:
            The locked WorkflowItemState instance.

        Raises:
            WorkflowStateError: No state row exists for that item.
            TransactionManagementError: Called outside a transaction. This is a
                hard precondition, not a style rule: under autocommit on
                PostgreSQL ``SELECT ... FOR UPDATE`` is legal SQL and the lock is
                released again at the end of that single statement, so the method
                returns a row that is already unlocked by the time the caller acts
                on it — the exact race this method exists to prevent, silently.
                Django only surfaces it as an error when the backend
                ``supports_select_for_update_in_autocommit`` is False (true for
                SQLite, false for PostgreSQL), so on the production database the
                misuse raises nothing at all.
        """
        item_state = (
            WorkflowItemState.objects.select_for_update()
            .filter(item_id=item_id, item_type=item_type, workspace_id=workspace_id)
            .first()
        )
        if item_state is None:
            raise WorkflowStateError(
                f"No WorkflowItemState found for item_id={item_id}, "
                f"item_type={item_type}"
            )
        return item_state

    @transaction.atomic
    def perform_transition(
        self,
        item_id: UUID,
        item_type: str,
        workspace_id: UUID,
        target_state: str,
        transitioned_by: str,
        validation_result: ValidationResult,
        change_reason: str = "",
        expected_version: int | None = None,
        item_state: WorkflowItemState | None = None,
    ) -> TransitionOutcome:
        """Atomically mutate state and append a history entry.

        Uses Optimistic Locking: reads the WorkflowItemState inside the
        transaction and checks ``version``.  If ``expected_version`` is
        supplied and does not match the DB value, raises WorkflowConflictError
        (409).  Without ``expected_version`` the UPDATE acts as compare-and-swap
        on the version read inside this transaction.

        IF-WE-INT-002 (ValidationResult carries the optional seal from COMP-WE-004).

        Args:
            item_id:           UUID of the item to transition.
            item_type:         Entity type string.
            workspace_id:      Workspace UUID.
            target_state:      Requested new state (already validated).
            transitioned_by:   User UUID string or AI-agent client identifier.
            validation_result: Pre-validated result from TransitionValidator
                               (must have valid=True).
            change_reason:     Optional audit reason string.
            expected_version:  Caller's last-seen version number.  When supplied,
                               the UPDATE is guarded by ``version=expected_version``
                               so that any concurrent increment raises 409 Conflict
                               (REQ-L2-WE-003, ADR-L3-WE003-02).
            item_state:        The caller's ALREADY-locked ``WorkflowItemState``
                               row (``lock_item_state``), reused instead of
                               issuing a second ``SELECT ... FOR UPDATE`` for
                               the same row in the same transaction. Optional:
                               when ``None`` (every direct caller, incl. the
                               tests) the row is locked here as before. The lock
                               this method relies on must already be held by the
                               OUTERMOST transaction — that is the caller's
                               contract, unchanged by this parameter.

        Returns:
            TransitionOutcome with all transition details.

        Raises:
            WorkflowStateError:   Item state record not found, or ValidationResult
                                  indicates invalid.
            WorkflowConflictError: Optimistic locking conflict (409).
        """
        if not validation_result.valid:
            raise WorkflowStateError(
                "Cannot perform transition: ValidationResult is not valid"
            )

        # SELECT FOR UPDATE to acquire a row-level lock for the duration of this
        # transaction, preventing lost-update races on concurrent requests.
        # Skipped when the caller already holds that exact lock (m1): the row
        # was read for the graph validation under the same lock, so a second
        # round trip would return the identical row and lock nothing new.
        if item_state is None:
            item_state = self.lock_item_state(item_id, item_type, workspace_id)

        previous_state = item_state.current_state

        # Optimistic Lock: compare the caller's expected version against the
        # locked DB value.  When expected_version is provided, use it as the
        # guard; otherwise fall back to the just-read version (idempotent when
        # no concurrent writer exists).
        from django.db.models import F

        version_guard = (
            expected_version if expected_version is not None else item_state.version
        )

        # Early conflict check when the caller supplied an expected version
        # and the DB already shows a newer one.
        if expected_version is not None and item_state.version != expected_version:
            raise WorkflowConflictError(
                f"Concurrent transition detected for item_id={item_id} "
                f"(409 Conflict): expected version {expected_version}, "
                f"found {item_state.version}"
            )

        updated_count = WorkflowItemState.objects.filter(
            pk=item_state.pk,
            version=version_guard,  # guard against concurrent transition
        ).update(
            current_state=target_state,
            version=F("version") + 1,
        )

        if updated_count == 0:
            raise WorkflowConflictError(
                f"Concurrent transition detected for item_id={item_id} "
                f"(409 Conflict)"
            )

        # Append-only history entry (REQ-L2-WE-003, ADR-L3-WE003-03).
        # Use the unscoped manager to bypass TenantManager.get_queryset()
        # during INSERT (tenant_id comes from item_state.tenant_id).
        now = datetime.now(UTC)
        history = WorkflowHistoryEntry.unscoped.create(
            item_state=item_state,
            from_state=previous_state,
            to_state=target_state,
            transitioned_by=transitioned_by,
            transitioned_at=now,
            change_reason=change_reason or "",
            signature_seal=validation_result.seal or "",
            workspace_id=workspace_id,
            tenant_id=item_state.tenant_id,
        )

        return TransitionOutcome(
            item_state_id=item_state.pk,
            history_entry_id=history.pk,
            previous_state=previous_state,
            new_state=target_state,
            signature_seal=validation_result.seal,
        )

    def _allowed_roles_from(
        self, current_state: str, workspace_id: UUID, item_type: str
    ) -> set[str]:
        """Return the union of roles any declared transition out of
        *current_state* permits (lower-cased).

        Used by :meth:`force_transition` as a graph-informed role gate that
        still works when the forced edge itself is not modeled. An empty set
        means the workspace has no definition / no outgoing edge and callers
        fall back to their own explicit role requirement.
        """
        from .definition_store import WorkflowDefinitionError

        try:
            definition = self._store.get_definition(workspace_id, item_type)
        except WorkflowDefinitionError:
            return set()
        allowed: set[str] = set()
        for transition in definition.transitions:
            if transition.from_state == current_state:
                allowed.update(str(r).lower() for r in transition.allowed_roles)
        return allowed

    @transaction.atomic
    def force_transition(
        self,
        item_id: UUID,
        item_type: str,
        workspace_id: UUID,
        target_state: str,
        change_reason: str,
        actor: str,
        *,
        actor_roles: Iterable[str] | None = None,
        allow_system: bool = False,
    ) -> TransitionOutcome:
        """Transition an item to ``target_state`` bypassing normal
        preset-transition validation.

        This is the system-level escape hatch: it can move an item from ANY
        current state on ANY preset, including edges the preset never modeled.
        It must therefore not be a silent, role-free state writer
        (AUD-2026-09-170). Two gates are enforced independently of the graph:

        * ``change_reason`` must be a non-empty string -- a forced move always
          has to be explainable in the append-only history.
        * Unless the caller explicitly passes ``allow_system=True`` (a
          TTL/maintenance housekeeping path such as the interview
          auto-abandon), ``actor_roles`` must be supplied and, when the
          workspace definition declares any transition out of the current
          state, the actor must hold at least one of the roles that edge
          allows. A caller that cannot name a permitted role is rejected.

        Args:
            item_id:       UUID of the item to transition.
            item_type:     Entity type string.
            workspace_id:  Workspace UUID.
            target_state:  New state to force onto the item.
            change_reason: Audit reason string for the history entry (required).
            actor:         User UUID string or AI-agent client identifier.
            actor_roles:   Effective roles of the acting principal. Required
                           unless ``allow_system`` is True.
            allow_system:  Mark the call as system housekeeping that has no
                           user role context (e.g. the stale-session sweep).
                           Still requires a non-empty ``change_reason``.

        Returns:
            TransitionOutcome with the transition details.

        Raises:
            WorkflowStateError: Missing/blank ``change_reason``, a caller
                                without ``allow_system`` that names no
                                ``actor_roles``, or a role not permitted for
                                the forced edge.
            WorkflowItemState.DoesNotExist: No item state record found.
        """
        if not (change_reason or "").strip():
            raise WorkflowStateError(
                "force_transition requires a non-empty change_reason"
            )

        item_state = (
            WorkflowItemState.objects.select_for_update()
            .get(item_id=item_id, item_type=item_type, workspace_id=workspace_id)
        )
        previous_state = item_state.current_state

        if not allow_system:
            roles = {str(r).lower() for r in (actor_roles or ())}
            if not roles:
                raise WorkflowStateError(
                    "force_transition requires an explicit actor_roles set "
                    "(or allow_system=True for system housekeeping)"
                )
            allowed_roles = self._allowed_roles_from(previous_state, workspace_id, item_type)
            if allowed_roles and not (allowed_roles & roles):
                raise WorkflowStateError(
                    f"force_transition role not allowed: leaving "
                    f"{previous_state!r} requires one of {sorted(allowed_roles)}, "
                    f"actor has {sorted(roles)}"
                )

        item_state.current_state = target_state
        item_state.version += 1
        item_state.save(update_fields=["current_state", "version"])

        # Use the unscoped manager to bypass TenantManager.get_queryset()
        # during INSERT (tenant_id comes from item_state.tenant_id), mirroring
        # perform_transition's history-append pattern above.
        now = datetime.now(UTC)
        history = WorkflowHistoryEntry.unscoped.create(
            item_state=item_state,
            from_state=previous_state,
            to_state=target_state,
            transitioned_by=actor,
            transitioned_at=now,
            change_reason=change_reason or "",
            workspace_id=workspace_id,
            tenant_id=item_state.tenant_id,
        )

        return TransitionOutcome(
            item_state_id=item_state.pk,
            history_entry_id=history.pk,
            previous_state=previous_state,
            new_state=target_state,
            signature_seal=None,
        )

    # -- Read helpers ---------------------------------------------------------

    def get_item_state(
        self, item_id: UUID, item_type: str, workspace_id: UUID
    ) -> WorkflowItemState | None:
        """Return current WorkflowItemState or None (tenant-scoped).

        REQ-L2-WE-006: all queries are filtered by the TenantManager.
        """
        return WorkflowItemState.objects.filter(
            item_id=item_id, item_type=item_type, workspace_id=workspace_id
        ).first()

    def get_history(
        self, item_id: UUID, item_type: str, workspace_id: UUID
    ) -> list[WorkflowHistoryEntry]:
        """Return history entries in chronological order (REQ-L2-WE-003)."""
        item_state = self.get_item_state(item_id, item_type, workspace_id)
        if item_state is None:
            return []
        return list(
            WorkflowHistoryEntry.objects.filter(item_state=item_state).order_by(
                "transitioned_at"
            )
        )


__all__ = [
    "StateLifecycleManager",
    "TransitionOutcome",
    "WorkflowConflictError",
    "WorkflowStateError",
]
