"""
COMP-WE-002 TransitionValidator — Four-rule sequential validation gateway.

leaf_id : COMP-WE-002
req_id  : REQ-L2-WE-001, REQ-L2-WE-008
          REQ-L3-WE002-001, REQ-L3-WE002-002, REQ-L3-WE002-003

IF-WE-EXT-IN-001 : incoming from ApplicationService — transition request
IF-WE-EXT-IN-004 : incoming from AuthAndTenancy — role context (via ctx)
IF-WE-EXT-IN-005 : incoming from ApplicationService — credential for SignatureGate
IF-WE-INT-001    : outgoing to/from WorkflowDefinitionStore — fetch WorkflowDefinitionDTO
IF-WE-INT-002    : outgoing to StateLifecycleManager — ValidationResult
IF-WE-INT-004    : outgoing to SignatureGateVerifier — CredentialVerificationRequest

Performance contract: validation <= 10 ms (REQ-L2-WE-008, REQ-L3-WE002-003).
DefinitionCache reduces IF-WE-INT-001 round-trips (ADR-L3-WE002-02).

Architecture:
    docs/se/L1/Gesamtsystem/L2/WorkflowEngineSystem/Components/
    COMP-WE-002_TransitionValidator/
    L3_COMP-WE-002_TransitionValidator_Architecture.md
"""
from __future__ import annotations

import threading
from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import UUID

from .definition_store import (
    WorkflowDefinitionDTO,
    WorkflowDefinitionError,
    WorkflowDefinitionStore,
)
from .precondition_rules import (
    EC_DOCUMENT_GATE_FAILED,
    EC_MANDATORY_FIELDS_MISSING,
    EC_REQUIREMENT_VERIFICATION_MISSING,
    EC_TEST_STEPS_MISSING,
    EC_VERIFICATION_EVIDENCE_MISSING,
    EC_VERIFIES_LINK_MISSING,
    check_change_impact_gate,
    check_document_gates,
    check_mandatory_fields,
    check_requirement_verification_evidence,
    check_testcase_steps,
    check_verification_evidence,
    check_verifies_link,
    check_work_item_preconditions,
    is_approval_transition,
    is_verification_transition,
)
from .signature_gate import CredentialVerificationRequest, SignatureGateVerifier

# ---------------------------------------------------------------------------
# Error codes (REQ-L3-WE002-001)
# ---------------------------------------------------------------------------

EC_TRANSITION_NOT_ALLOWED = "TRANSITION_NOT_ALLOWED"
EC_ROLE_NOT_ALLOWED = "ROLE_NOT_ALLOWED"
EC_CHANGE_REASON_REQUIRED = "CHANGE_REASON_REQUIRED"
EC_SIGNATURE_REQUIRED = "SIGNATURE_REQUIRED"
EC_SIGNATURE_INVALID = "SIGNATURE_INVALID"
EC_DEFINITION_NOT_FOUND = "DEFINITION_NOT_FOUND"
EC_AGENT_SELF_CONFIRM = "AGENT_SELF_CONFIRM_FORBIDDEN"

# Preset *tier* names (presets.registry). Entity-specific workflow schema keys
# such as "goal_default" live in the same ``preset`` field but are not tiers.
_PRESET_TIERS = frozenset({"minimal", "standard", "extended"})


# ---------------------------------------------------------------------------
# DTOs (IF-WE-EXT-IN-001, IF-WE-INT-002)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ValidationRequest:
    """Full request payload for transition validation (IF-WE-EXT-IN-001).

    Attributes:
        item_id:       UUID of the item being transitioned.
        workspace_id:  Workspace UUID.
        item_type:     Entity type string (e.g. "Requirement").
        current_state: Current state of the item.
        target_state:  Requested new state.
        user_id:       UUID of the requesting user.
        user_roles:    Effective roles of the requesting user.
        tenant_id:     Active tenant UUID (for scoped queries).
        actor_type:    "user" or "agent" (AuthContext.actor_type). Drives
                       rule 0 -- an agent may never move an item out of the
                       "proposed" state, nor escalate beyond the human
                       confirmation gate an artifact it authored (GH-913).
        agent_label:   Display name of the calling agent (AuthContext.
                       agent_label); empty for humans. Part of the caller's
                       identity string for the rule-0 authorship check --
                       the same value :func:`workflow.services.
                       initialize_workflow_states` records for the proposal.
        proposal_author: Identity string of the actor that authored the
                       item's proposal ("" when the item was not proposed).
                       Resolved by the caller from the append-only
                       ``-> "proposed"`` history entry, which survives the
                       human confirmation -- that is what lets rule 0 keep
                       applying after the item left the ``proposed`` state.
        change_reason: Optional non-empty string; required when the transition
                       has requires_change_reason=True.
        credential:    Optional password or TOTP token string for SignatureGate
                       transitions (IF-WE-EXT-IN-005).
        timestamp:     Request timestamp; defaults to UTC now if omitted.
    """

    item_id: UUID
    workspace_id: UUID
    item_type: str
    current_state: str
    target_state: str
    user_id: UUID
    user_roles: tuple[str, ...]
    tenant_id: UUID
    actor_type: str = "user"
    agent_label: str = ""
    proposal_author: str = ""
    change_reason: str = ""
    credential: str = ""
    timestamp: datetime | None = None


@dataclass(frozen=True)
class ValidationResult:
    """Outcome of transition validation (IF-WE-INT-002).

    Attributes:
        valid:         True when all four rules are satisfied.
        error_code:    Short code for programmatic handling on failure.
        error_message: Human-readable explanation on failure.
        seal:          HMAC-SHA256 signature seal; non-None only when
                       valid=True and the transition had a SignatureGate.
        details:       Optional machine-readable failure detail. Carried to the
                       transport layers unchanged so a client can show *which*
                       gate blocked the transition rather than parsing a
                       sentence. Two shapes are published by the existing
                       callers: a list of ``{"gate": …, "message": …}`` entries
                       for the document release gates (Plan F F2-T4) and a
                       ``dict`` for the structured change-impact gate (spec
                       §4.5: ``reason``, ``run_id``/``status``,
                       ``finding_ids``/``count``). ``None`` for every other
                       rule.
    """

    valid: bool
    error_code: str | None = None
    error_message: str | None = None
    seal: str | None = None
    details: dict | list[dict] | None = None


# ---------------------------------------------------------------------------
# In-memory definition cache (ADR-L3-WE002-02, REQ-L3-WE002-003)
# ---------------------------------------------------------------------------


class _DefinitionCache:
    """In-process bounded cache for WorkflowDefinitionDTOs.

    Keyed on ``(workspace_id, item_type)``.  Invalidation is performed
    explicitly via :meth:`invalidate` when a definition is updated.

    Thread safety
    -------------
    Every dict access is guarded by one :class:`threading.Lock`, so concurrent
    ``put``/``get``/``invalidate``/``clear`` calls cannot interleave the
    size check, the ``next(iter(...))`` eviction pick and the ``del``/
    assignment (which used to surface as ``RuntimeError`` or ``KeyError``).

    The lock is deliberately held only around the dict operation itself — never
    around the definition-store load in
    :meth:`TransitionValidator._load_definition` — so a slow database round-trip
    cannot serialise every validator thread on the process.  A plain ``Lock``
    (not an ``RLock``) is sufficient: no method here calls another.

    Cross-process invalidation remains **out of scope**: a definition update in
    one worker process does not evict the entry cached by another.  That is a
    pre-existing constraint of the process-local cache, unrelated to this lock;
    a shared-store/last-write barrier would be required to lift it.
    """

    _MAX_ENTRIES = 256

    def __init__(self) -> None:
        self._cache: dict[tuple[str, str], WorkflowDefinitionDTO] = {}
        self._lock = threading.Lock()

    def get(
        self, workspace_id: str, item_type: str
    ) -> WorkflowDefinitionDTO | None:
        with self._lock:
            return self._cache.get((workspace_id, item_type))

    def put(
        self, workspace_id: str, item_type: str, dto: WorkflowDefinitionDTO
    ) -> None:
        key = (workspace_id, item_type)
        with self._lock:
            if len(self._cache) >= self._MAX_ENTRIES and key not in self._cache:
                # Evict oldest key (insertion-order dict, Python 3.7+).
                oldest = next(iter(self._cache))
                del self._cache[oldest]
            self._cache[key] = dto

    def invalidate(self, workspace_id: str, item_type: str) -> None:
        with self._lock:
            self._cache.pop((workspace_id, item_type), None)

    def clear(self) -> None:
        with self._lock:
            self._cache.clear()


_definition_cache = _DefinitionCache()


# ---------------------------------------------------------------------------
# COMP-WE-002  TransitionValidator
# ---------------------------------------------------------------------------


class TransitionValidator:
    """Four-rule sequential gateway for workflow state transitions (COMP-WE-002).

    Rules (executed in order, fail-fast):
      0. Agent guard: an agent may neither confirm/discard its own proposal
         nor approve/verify an artifact it proposed (GH-913).
      1. Transition exists in the active WorkflowDefinition.
      2. Requesting user has an allowed role.
      3. change_reason is present when required.
      5. Mandatory-field completeness on approval transitions (tier-driven).
      7. TestCase verifies-link coverage on approval (Extended).
      8. Extended approval preconditions (#1267/#1269): Requirement verification
         evidence, and non-empty TestCase steps unless it is an inspection/
         analysis/demonstration.
      9. Document release gates G-1…G-4 (Plan F F2-T4): only when a ``Document``
         enters the state its workflow marks with ``freeze_on_enter``.
      11. Structured change-impact gate (spec 2026-11-28 §4.5): only on
         ``ChangeRequest`` edges marked ``change_impact_gate``/
         ``change_impact_refresh``; fail-closed on an unresolvable policy.
      6. Verification evidence on "-> verified" transitions (V&V §3 "Passed").
      4. SignatureGate: credential present and valid.

    Rules 5 and 6 are data preconditions (see
    :mod:`workflow.precondition_rules`) and run *before* the signature gate —
    countersigning an incomplete or unverified artifact is pointless. They are
    no-ops for every transition that is not an approval / verification gate,
    and fail open when they cannot be evaluated.

    Performance: < 10 ms for rules 1–3 + SignatureGate delegation is
    excluded from the budget (ADR-L3-WE002-01, REQ-L2-WE-008). Rules 5 and 6
    are likewise outside that budget: they only run on approval / verification
    transitions (a small minority of all transitions) and each issues a
    bounded, indexed handful of queries — rule 5 one primary-key lookup plus
    the cached preset read, rule 6 one trace-link scan plus the existing
    coverage aggregation.
    """

    def __init__(
        self,
        definition_store: WorkflowDefinitionStore | None = None,
        signature_verifier: SignatureGateVerifier | None = None,
    ) -> None:
        self._store = definition_store or WorkflowDefinitionStore()
        self._verifier = signature_verifier or SignatureGateVerifier()

    def _load_definition(
        self, workspace_id: str, item_type: str
    ) -> WorkflowDefinitionDTO | None:
        """Load from cache or definition store (REQ-L3-WE002-003)."""
        cached = _definition_cache.get(workspace_id, item_type)
        if cached is not None:
            return cached
        try:
            dto = self._store.get_definition(workspace_id, item_type)
            _definition_cache.put(workspace_id, item_type, dto)
            return dto
        except WorkflowDefinitionError:
            return None

    @staticmethod
    def _resolve_preset_tier(
        workspace_id: str, definition: WorkflowDefinitionDTO
    ) -> str | None:
        """Return the workspace's active preset tier, or ``None`` if unknown.

        Issue #270 finding 1: the change_reason error message used to claim
        "extended preset" unconditionally, sending users of Minimal/Standard
        workspaces hunting for a setting they never made. The tier is read
        from the PresetConfigEngine (IF-PC-EXT-IN-001) instead.

        ``definition.preset`` is only a usable fallback when it happens to be
        a tier name — every entity-specific schema ("goal_default",
        "risk_default", ...) drives one entity type and says nothing about
        the workspace's tier.
        """
        tier: str | None = None
        try:
            from presets.services import get_preset

            tier = get_preset(workspace_id).preset
        except Exception:  # noqa: BLE001 — never fail a validation on a label
            tier = None
        if tier in _PRESET_TIERS:
            return tier
        if definition.preset in _PRESET_TIERS:
            return definition.preset
        return None

    @classmethod
    def _change_reason_message(
        cls, workspace_id: str, definition: WorkflowDefinitionDTO
    ) -> str:
        """Build the CHANGE_REASON_REQUIRED message with real preset context."""
        tier = cls._resolve_preset_tier(workspace_id, definition)
        scope = f"This workspace ({tier} preset)" if tier else "This workspace"
        return (
            f"{scope} requires a change_reason for this transition. "
            "Please describe your change."
        )

    def validate(self, request: ValidationRequest) -> ValidationResult:
        """Run four-rule sequential validation (REQ-L3-WE002-001).

        IF-WE-EXT-IN-001 → IF-WE-INT-002.

        Args:
            request: Full ValidationRequest.

        Returns:
            ValidationResult with valid=True and optional seal on success, or
            valid=False with error_code and error_message on first rule failure.
        """
        ws_str = str(request.workspace_id)

        # ---- Rule 0: an agent never confirms or approves its own proposal ----
        # (spec §4.3, GH-913)
        # Checked here, not via allowed_roles, so a workspace admin who
        # accidentally grants an agent-held role on the proposed-> transitions
        # cannot switch the control off. Runs before the definition load
        # because it needs no definition and must not be reachable past any
        # rule that could pass first.
        from .definition_store import PROPOSED_STATE

        if request.actor_type == "agent":
            if request.current_state == PROPOSED_STATE:
                return ValidationResult(
                    valid=False,
                    error_code=EC_AGENT_SELF_CONFIRM,
                    error_message=(
                        "An AI agent may not confirm or discard a proposal. "
                        "A human principal must perform this transition."
                    ),
                )
            # GH-913: tying the guard to the state name alone left the gate
            # open for good. Once a human confirmed the proposal the item is an
            # ordinary artifact, so the *same* agent that wrote it could walk
            # it to "approved"/"verified" itself — the exact self-approval the
            # release note promises cannot happen. The gate therefore hangs on
            # the author, not on the state: as long as the item's proposal was
            # authored by the calling agent, the escalation transitions stay
            # closed to it, whatever state the human confirmation left behind.
            # A human principal (actor_type != "agent") is never affected, and
            # an agent escalating an item it did not propose is not either.
            if (
                request.proposal_author
                and (
                    is_approval_transition(request.target_state)
                    or is_verification_transition(request.target_state)
                )
                and request.proposal_author
                == (request.agent_label or str(request.user_id))
            ):
                return ValidationResult(
                    valid=False,
                    error_code=EC_AGENT_SELF_CONFIRM,
                    error_message=(
                        "An AI agent may not approve or verify an artifact it "
                        "proposed. A human principal must perform this "
                        "transition."
                    ),
                )

        # ---- Load WorkflowDefinition (IF-WE-INT-001) -------------------------
        definition = self._load_definition(ws_str, request.item_type)
        if definition is None:
            return ValidationResult(
                valid=False,
                error_code=EC_DEFINITION_NOT_FOUND,
                error_message=(
                    f"No WorkflowDefinition found for workspace={request.workspace_id}, "
                    f"item_type={request.item_type}"
                ),
            )

        # ---- Rule 1: Transition exists ---------------------------------------
        transition = definition.get_transition(
            request.current_state, request.target_state
        )
        if transition is None:
            # Central hint for every caller of the engine (document.transition,
            # artifact.bulk_transition and the goal wrapper alike): an unknown
            # target is actionable only when the reachable states are named
            # (#2025). Read them from the same definition that refused the edge —
            # the transition rules themselves are untouched.
            targets = list(
                dict.fromkeys(
                    t.to_state
                    for t in definition.transitions
                    if t.from_state == request.current_state
                )
            )
            if targets:
                hint = (
                    f" Valid target states from {request.current_state!r}: "
                    f"{', '.join(targets)}."
                )
            else:
                hint = (
                    f" No target state is reachable from "
                    f"{request.current_state!r} in this workspace's workflow."
                )
            return ValidationResult(
                valid=False,
                error_code=EC_TRANSITION_NOT_ALLOWED,
                error_message=(
                    f"Transition not allowed: {request.current_state!r} → "
                    f"{request.target_state!r} is not defined.{hint}"
                ),
            )

        # ---- Rule 2: Role allowed --------------------------------------------
        allowed = {r.lower() for r in transition.allowed_roles}
        user_role_set = {r.lower() for r in request.user_roles}
        if not (allowed & user_role_set):
            return ValidationResult(
                valid=False,
                error_code=EC_ROLE_NOT_ALLOWED,
                error_message=(
                    f"Role not allowed: transition requires one of "
                    f"{sorted(allowed)}, user has {sorted(user_role_set)}"
                ),
            )

        # ---- Rule 3: change_reason -------------------------------------------
        if transition.requires_change_reason and not (request.change_reason or "").strip():
            return ValidationResult(
                valid=False,
                error_code=EC_CHANGE_REASON_REQUIRED,
                error_message=self._change_reason_message(ws_str, definition),
            )

        # ---- Rule 11: structured change-impact gate (spec §4.5, S5.2b) -------
        # Only ChangeRequest edges the definition explicitly marks with
        # ``change_impact_gate``/``change_impact_refresh``. Placed after the
        # structural role/change_reason rules so an unauthorised caller sees
        # PERMISSION_DENIED instead of an impact code (spec §4.5 precedence).
        violation = check_change_impact_gate(
            workspace_id=ws_str,
            item_type=request.item_type,
            item_id=request.item_id,
            from_state=request.current_state,
            to_state=request.target_state,
            transition=transition,
            actor_ctx=request,
        )
        if violation is not None:
            return ValidationResult(
                valid=False,
                error_code=violation[0],
                error_message=violation[1],
                details=violation[2],
            )

        # ---- Rule 5: mandatory-field completeness (SE lever 1) ---------------
        # Only fires on approval transitions; tier-driven via
        # presets.registry.mandatory_fields. See workflow.precondition_rules.
        violation = check_mandatory_fields(
            workspace_id=ws_str,
            item_type=request.item_type,
            item_id=request.item_id,
            target_state=request.target_state,
            change_reason=request.change_reason,
        )
        if violation is not None:
            return ValidationResult(
                valid=False, error_code=violation[0], error_message=violation[1]
            )

        # ---- Rule 7: TestCase verifies-link coverage (#584) ------------------
        # Only fires when approving a TestCase on a tier that declares
        # "traceability_target" (Extended). Placed before rule 6 because both
        # are graph checks and a TestCase never reaches "verified" anyway.
        violation = check_verifies_link(
            workspace_id=ws_str,
            item_type=request.item_type,
            item_id=request.item_id,
            target_state=request.target_state,
        )
        if violation is not None:
            return ValidationResult(
                valid=False, error_code=violation[0], error_message=violation[1]
            )

        # ---- Rule 8: verification evidence on approval (#1267/#1269) ---------
        # Extended-only approval preconditions, driven by the
        # ``require_verification_on_approval`` feature flag: a Requirement
        # needs a verifies link or a non-test verification method, a TestCase
        # needs non-empty steps (unless it is an inspection/analysis/
        # demonstration).
        for _rule in (
            check_requirement_verification_evidence,
            check_testcase_steps,
        ):
            violation = _rule(
                workspace_id=ws_str,
                item_type=request.item_type,
                item_id=request.item_id,
                target_state=request.target_state,
            )
            if violation is not None:
                return ValidationResult(
                    valid=False,
                    error_code=violation[0],
                    error_message=violation[1],
                )

        # ---- Rule 10: WorkItem preconditions (Plan F F3-T2) ------------------
        # Only fires on a transition into "blocked" for a WorkItem: the state
        # requires a non-empty blocked_reason (spec §4). The extended "done"
        # approval gate is structural (approver-only in_review -> done edge).
        violation = check_work_item_preconditions(
            workspace_id=ws_str,
            item_type=request.item_type,
            item_id=request.item_id,
            target_state=request.target_state,
        )
        if violation is not None:
            return ValidationResult(
                valid=False, error_code=violation[0], error_message=violation[1]
            )

        # ---- Rule 9: document release gates G-1…G-4 (Plan F F2-T4) ----------
        # Only fires when a Document enters the state its workflow marks with
        # ``freeze_on_enter`` (spec §4). All violated gates are reported
        # together via ``details``, so the caller sees the whole list.
        violation = check_document_gates(
            workspace_id=ws_str,
            item_type=request.item_type,
            item_id=request.item_id,
            target_state=request.target_state,
        )
        if violation is not None:
            return ValidationResult(
                valid=False,
                error_code=violation[0],
                error_message=violation[1],
                details=violation[2],
            )

        # ---- Rule 6: verification evidence (SE lever 3) ----------------------
        # Only fires on "-> verified"; derives the V&V strategy §3 "Passed"
        # state from the actual trace links + latest test-run results.
        violation = check_verification_evidence(
            item_type=request.item_type,
            item_id=request.item_id,
            target_state=request.target_state,
        )
        if violation is not None:
            return ValidationResult(
                valid=False, error_code=violation[0], error_message=violation[1]
            )

        # ---- Rule 4: SignatureGate -------------------------------------------
        seal: str | None = None
        if transition.signature_gate:
            if not (request.credential or "").strip():
                return ValidationResult(
                    valid=False,
                    error_code=EC_SIGNATURE_REQUIRED,
                    error_message="Signature required",
                )

            # Delegate to COMP-WE-004 (IF-WE-INT-004)
            ts = request.timestamp or datetime.now(UTC)
            verification_req = CredentialVerificationRequest(
                transition_id=f"{request.item_id}:{request.current_state}:{request.target_state}",
                user_id=request.user_id,
                credential=request.credential,
                timestamp=ts,
                tenant_id=request.tenant_id,
            )
            result = self._verifier.verify_credential(verification_req)  # IF-WE-INT-004

            if not result.valid:
                return ValidationResult(
                    valid=False,
                    error_code=EC_SIGNATURE_INVALID,
                    error_message="Signature invalid",
                )
            seal = result.seal  # IF-WE-INT-005 propagated through

        return ValidationResult(valid=True, seal=seal)

    def invalidate_cache(self, workspace_id: str, item_type: str) -> None:
        """Invalidate cached definition (call after definition update)."""
        _definition_cache.invalidate(workspace_id, item_type)


__all__ = [
    "EC_CHANGE_REASON_REQUIRED",
    "EC_DEFINITION_NOT_FOUND",
    "EC_DOCUMENT_GATE_FAILED",
    "EC_MANDATORY_FIELDS_MISSING",
    "EC_REQUIREMENT_VERIFICATION_MISSING",
    "EC_ROLE_NOT_ALLOWED",
    "EC_SIGNATURE_INVALID",
    "EC_SIGNATURE_REQUIRED",
    "EC_TEST_STEPS_MISSING",
    "EC_TRANSITION_NOT_ALLOWED",
    "EC_VERIFICATION_EVIDENCE_MISSING",
    "EC_VERIFIES_LINK_MISSING",
    "TransitionValidator",
    "ValidationRequest",
    "ValidationResult",
]
