"""
COMP-WE-001 WorkflowDefinitionStore — CRUD, Preset Defaults, Orphaned-State,
Downgrade-Blockade, signature_gate management.

leaf_id : COMP-WE-001
req_id  : REQ-L2-WE-002, REQ-L2-WE-004, REQ-L2-WE-007
          REQ-L3-WE001-001, REQ-L3-WE001-002, REQ-L3-WE001-003, REQ-L3-WE001-004

IF-WE-EXT-IN-003 : PresetConfigEngine (get_preset / get_workflow_configurability)
IF-WE-EXT-OUT-001: PersistenceLayer (Django ORM on WorkflowEngineDefinition,
                   WorkflowItemState)
IF-WE-INT-001    : outgoing to TransitionValidator — WorkflowDefinition payload
IF-WE-INT-003    : incoming from StateLifecycleManager — StateQuery for initial_state

Architecture:
    docs/se/L1/Gesamtsystem/L2/WorkflowEngineSystem/Components/
    COMP-WE-001_WorkflowDefinitionStore/
    L3_COMP-WE-001_WorkflowDefinitionStore_Architecture.md
"""
from __future__ import annotations

import copy
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from presets.services import get_workflow_configurability

from .item_types import (
    WORK_ITEM_PRESET_BY_TIER,
    WORKFLOW_ITEM_TYPE_PRESETS,
)
from .models import (
    GlobalWorkflowDefinition,
    WorkflowEngineDefinition,
    WorkflowItemState,
)

# ---------------------------------------------------------------------------
# DTOs (IF-WE-INT-001)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class TransitionDefinitionDTO:
    """Single transition in a workflow (IF-WE-INT-001).

    Attributes:
        from_state: Source state name.
        to_state:   Target state name.
        allowed_roles: Role names that may execute this transition.
        requires_change_reason: When True the caller must supply a non-empty
            change_reason string.
        signature_gate: When True a credential (password or TOTP) is required
            before the transition is accepted (REQ-L2-WE-009).
        change_impact_gate: When True this edge requires a fresh, complete
            change-impact analysis before the transition is accepted (spec
            §4.5). Exactly one transition of a ChangeRequest definition carries
            it.
        change_impact_refresh: When True the freshness of the change-impact
            analysis is re-checked on this edge (zero or more transitions of a
            ChangeRequest definition).
        change_set_freeze: When True the Change Set is frozen from this edge on
            (spec §4.5). Exactly one transition of a ChangeRequest definition
            carries it.
    """

    from_state: str
    to_state: str
    allowed_roles: tuple[str, ...]
    requires_change_reason: bool = False
    signature_gate: bool = False
    change_impact_gate: bool = False
    change_impact_refresh: bool = False
    change_set_freeze: bool = False


@dataclass(frozen=True)
class WorkflowDefinitionDTO:
    """Full workflow definition delivered via IF-WE-INT-001 to TransitionValidator.

    Attributes:
        states: All valid state names.
        transitions: Ordered list of transition definitions.
        workspace_id: Owning workspace.
        item_type: Entity type this definition applies to.
        preset: Active preset tier.
        is_custom: True when the definition was user-supplied.
    """

    states: tuple[str, ...]
    transitions: tuple[TransitionDefinitionDTO, ...]
    workspace_id: UUID
    item_type: str
    preset: str
    is_custom: bool = False
    # REQ-180 — on-default/customized signal + inherited-global link. Distinct
    # from ``is_custom`` (legacy "user-supplied Extended custom" flag).
    is_customized: bool = False
    source_global_id: str | None = None

    def get_transition(
        self, from_state: str, to_state: str
    ) -> TransitionDefinitionDTO | None:
        """Return the matching transition or None if not defined."""
        for t in self.transitions:
            if t.from_state == from_state and t.to_state == to_state:
                return t
        return None

    @property
    def initial_state(self) -> str:
        """Return the first state in the definition (conventional initial state)."""
        return self.states[0] if self.states else "draft"


# ---------------------------------------------------------------------------
# Preset default schemas (ADR-L3-WE001-01, REQ-L3-WE001-001)
# ---------------------------------------------------------------------------


def _minimal_transitions() -> list[dict[str, Any]]:
    return [
        {
            "from_state": "draft",
            "to_state": "done",
            "allowed_roles": ["editor", "admin"],
            "requires_change_reason": False,
            "signature_gate": False,
        }
    ]


def _standard_transitions() -> list[dict[str, Any]]:
    return [
        {
            "from_state": "draft",
            "to_state": "approved",
            "allowed_roles": ["approver", "admin"],
            "requires_change_reason": False,
            "signature_gate": False,
        },
        {
            # ADR-028 A1: the release edge. Entering "released" freezes the
            # content position (state_meta.freeze_on_enter).
            "from_state": "approved",
            "to_state": "released",
            "allowed_roles": ["approver", "admin"],
            "requires_change_reason": True,
            "signature_gate": False,
        },
        {
            "from_state": "released",
            "to_state": "deprecated",
            "allowed_roles": ["admin"],
            "requires_change_reason": True,
            "signature_gate": False,
        },
        {
            "from_state": "approved",
            "to_state": "deprecated",
            "allowed_roles": ["approver", "admin"],
            "requires_change_reason": False,
            "signature_gate": False,
        },
        {
            "from_state": "draft",
            "to_state": "deprecated",
            "allowed_roles": ["admin"],
            "requires_change_reason": False,
            "signature_gate": False,
        },
    ]


def _extended_transitions() -> list[dict[str, Any]]:
    return [
        {
            "from_state": "draft",
            "to_state": "in_review",
            "allowed_roles": ["editor", "approver", "admin"],
            "requires_change_reason": True,
            "signature_gate": False,
        },
        {
            "from_state": "in_review",
            "to_state": "approved",
            "allowed_roles": ["approver", "admin"],
            "requires_change_reason": True,
            "signature_gate": False,
        },
        {
            "from_state": "approved",
            "to_state": "deprecated",
            "allowed_roles": ["approver", "admin"],
            "requires_change_reason": True,
            "signature_gate": False,
        },
        {
            "from_state": "in_review",
            "to_state": "draft",
            "allowed_roles": ["editor", "approver", "admin"],
            "requires_change_reason": True,
            "signature_gate": False,
        },
        # REQ-L2-WE-011: V-model right-hand side — after approval, a
        # requirement is implemented and then verified. RBAC only defines
        # admin/editor/viewer/approver (auth_tenancy/models.py); "developer"
        # and "reviewer/verifier" are not distinct roles in this system, so
        # "editor" (implementation work) and "approver" (review/verification,
        # already used for the in_review->approved gate) are the closest
        # existing-role mapping.
        {
            "from_state": "approved",
            "to_state": "implemented",
            "allowed_roles": ["editor", "admin"],
            "requires_change_reason": True,
            "signature_gate": False,
        },
        {
            "from_state": "implemented",
            "to_state": "verified",
            "allowed_roles": ["approver", "admin"],
            "requires_change_reason": True,
            "signature_gate": False,
        },
        # Issue #338: "verified" was a dead-end state — no transition led out
        # of it, so a verified artifact could never be retired. Mirrors the
        # existing approved->deprecated gate (same allowed_roles/
        # requires_change_reason shape) since deprecating a verified artifact
        # is an equivalent-weight governance action.
        {
            # ADR-028 A1: release after verification.
            "from_state": "verified",
            "to_state": "released",
            "allowed_roles": ["approver", "admin"],
            "requires_change_reason": True,
            "signature_gate": False,
        },
        {
            # An approved requirement may be released without the V-model tail.
            "from_state": "approved",
            "to_state": "released",
            "allowed_roles": ["approver", "admin"],
            "requires_change_reason": True,
            "signature_gate": False,
        },
        {
            "from_state": "released",
            "to_state": "deprecated",
            "allowed_roles": ["admin"],
            "requires_change_reason": True,
            "signature_gate": False,
        },
        {
            "from_state": "verified",
            "to_state": "deprecated",
            "allowed_roles": ["approver", "admin"],
            "requires_change_reason": True,
            "signature_gate": False,
        },
    ]


# ---------------------------------------------------------------------------
# REQ-165/REQ-166: per-entity-type default workflows.
#
# Each preset below drives ONE entity type. The state name strings are
# byte-identical to that entity's ``Status.choices`` VALUE strings, because
# StateLifecycleManager._sync_status_mirror writes ``current_state`` verbatim
# into the entity's ``status`` column (a denormalized read-only mirror). The
# first state in each ``states`` list is the definition's initial_state and MUST
# equal the model field default so a freshly created row and its WorkflowItemState
# agree. Role names use the existing RBAC set (admin/editor/viewer/approver from
# auth_tenancy/models.py). ChangeRequest intentionally has no entry here — it
# reuses the existing ``ccb_approval`` preset.
# ---------------------------------------------------------------------------


def _need_transitions() -> list[dict[str, Any]]:
    # StakeholderNeed.status has no Status enum (free-text CharField, default
    # "draft"); there is no "rejected" state, so review rejection routes back to
    # "draft" instead.
    return [
        {
            "from_state": "draft",
            "to_state": "in_review",
            "allowed_roles": ["editor", "approver", "admin"],
            "requires_change_reason": False,
            "signature_gate": False,
        },
        {
            "from_state": "in_review",
            "to_state": "approved",
            "allowed_roles": ["approver", "admin"],
            "requires_change_reason": True,
            "signature_gate": False,
        },
        {
            "from_state": "in_review",
            "to_state": "draft",
            "allowed_roles": ["editor", "approver", "admin"],
            "requires_change_reason": True,
            "signature_gate": False,
        },
        {
            "from_state": "approved",
            "to_state": "deprecated",
            "allowed_roles": ["approver", "admin"],
            "requires_change_reason": False,
            "signature_gate": False,
        },
    ]


def _architecture_transitions() -> list[dict[str, Any]]:
    # REQ-171: ArchitectureElement has no denormalized ``status`` mirror column
    # (it is not wired into _STATUS_MIRROR_MODELS, so the mirror write is a
    # silent no-op); the workflow state lives solely in WorkflowItemState. State
    # names use a lowercase lifecycle (draft -> in_review -> approved ->
    # deprecated), mirroring the StakeholderNeed lifecycle since an architecture
    # element follows the same design/review/approve/retire path. "draft" is the
    # initial_state; review rejection routes back to "draft" (no dedicated
    # "rejected" state).
    return [
        {
            "from_state": "draft",
            "to_state": "in_review",
            "allowed_roles": ["editor", "approver", "admin"],
            "requires_change_reason": False,
            "signature_gate": False,
        },
        {
            "from_state": "in_review",
            "to_state": "approved",
            "allowed_roles": ["approver", "admin"],
            "requires_change_reason": True,
            "signature_gate": False,
        },
        {
            "from_state": "in_review",
            "to_state": "draft",
            "allowed_roles": ["editor", "approver", "admin"],
            "requires_change_reason": True,
            "signature_gate": False,
        },
        {
            "from_state": "approved",
            "to_state": "deprecated",
            "allowed_roles": ["approver", "admin"],
            "requires_change_reason": False,
            "signature_gate": False,
        },
        {
            # ADR-028 A1: element release freezes position and allocation.
            "from_state": "approved",
            "to_state": "released",
            "allowed_roles": ["approver", "admin"],
            "requires_change_reason": True,
            "signature_gate": False,
        },
        {
            "from_state": "released",
            "to_state": "deprecated",
            "allowed_roles": ["admin"],
            "requires_change_reason": True,
            "signature_gate": False,
        },
    ]


def _design_lifecycle_transitions() -> list[dict[str, Any]]:
    # REQ-173: shared draft -> in_review -> approved -> deprecated lifecycle for
    # Icd, Diagram and GlossaryTerm — all follow the same design/review/approve/
    # retire path with no denormalized status mirror column (workflow state lives
    # solely in WorkflowItemState). "draft" is the initial_state; review rejection
    # routes back to "draft" (no dedicated "rejected" state). Mirrors the
    # ArchitectureElement lifecycle. Returns a fresh list per call so the preset
    # schemas never share a mutable reference.
    return [
        {
            "from_state": "draft",
            "to_state": "in_review",
            "allowed_roles": ["editor", "approver", "admin"],
            "requires_change_reason": False,
            "signature_gate": False,
        },
        {
            "from_state": "in_review",
            "to_state": "approved",
            "allowed_roles": ["approver", "admin"],
            "requires_change_reason": True,
            "signature_gate": False,
        },
        {
            "from_state": "in_review",
            "to_state": "draft",
            "allowed_roles": ["editor", "approver", "admin"],
            "requires_change_reason": True,
            "signature_gate": False,
        },
        {
            "from_state": "approved",
            "to_state": "deprecated",
            "allowed_roles": ["approver", "admin"],
            "requires_change_reason": False,
            "signature_gate": False,
        },
    ]


def _adr_transitions() -> list[dict[str, Any]]:
    # State values match application.models.Adr.Status.
    return [
        {
            "from_state": "Draft",
            "to_state": "In Review",
            "allowed_roles": ["editor", "approver", "admin"],
            "requires_change_reason": False,
            "signature_gate": False,
        },
        {
            "from_state": "In Review",
            "to_state": "Approved",
            "allowed_roles": ["approver", "admin"],
            "requires_change_reason": True,
            "signature_gate": False,
        },
        {
            "from_state": "In Review",
            "to_state": "Rejected",
            "allowed_roles": ["approver", "admin"],
            "requires_change_reason": True,
            "signature_gate": False,
        },
        {
            "from_state": "In Review",
            "to_state": "Draft",
            "allowed_roles": ["editor", "approver", "admin"],
            "requires_change_reason": False,
            "signature_gate": False,
        },
        {
            "from_state": "Approved",
            "to_state": "Superseded",
            "allowed_roles": ["approver", "admin"],
            "requires_change_reason": True,
            "signature_gate": False,
        },
    ]


def _goal_transitions() -> list[dict[str, Any]]:
    # State values match application.models.Goal.status / MainGoal.status
    # (denormalized mirror columns, both default "Entwurf"). "Entwurf" is the
    # initial_state (states[0], REQ-165/REQ-166 convention). Mirrors the
    # adr_default shape: an approver/admin-gated approval, a reversible
    # rework-path back to "Entwurf", an archive step and a reactivation path.
    return [
        {
            "from_state": "Entwurf",
            "to_state": "Freigegeben",
            "allowed_roles": ["approver", "admin"],
            "requires_change_reason": True,
            "signature_gate": False,
        },
        {
            "from_state": "Freigegeben",
            "to_state": "Archiviert",
            "allowed_roles": ["approver", "admin"],
            "requires_change_reason": False,
            "signature_gate": False,
        },
        {
            # Issue #216: goal.outdate archives a Goal version regardless of
            # its current state. Without this edge only an already-approved
            # version could be archived — a Draft first had to detour through
            # Freigegeben, which is neither how archiving is expected to work
            # nor how the sibling adr/risk/issue soft-delete escape hatch
            # (workflow.services.outdate(), state-agnostic) behaves.
            "from_state": "Entwurf",
            "to_state": "Archiviert",
            "allowed_roles": ["approver", "admin"],
            "requires_change_reason": False,
            "signature_gate": False,
        },
        {
            "from_state": "Freigegeben",
            "to_state": "Entwurf",
            "allowed_roles": ["editor", "approver", "admin"],
            "requires_change_reason": False,
            "signature_gate": False,
        },
        {
            "from_state": "Archiviert",
            "to_state": "Entwurf",
            "allowed_roles": ["approver", "admin"],
            "requires_change_reason": True,
            "signature_gate": False,
        },
    ]


def _document_transitions() -> list[dict[str, Any]]:
    """Plan F F2-T2 / ADR-026 — the Document lifecycle (spec §4).

    States use the German house vocabulary; "Entwurf" is ``states[0]`` (the
    definition's ``initial_state``). Freeze/gate behaviour is not encoded here:
    entry into "Freigegeben" is signalled via ``state_meta.freeze_on_enter``
    and the G-1…G-4 gates arrive with ``DocumentService`` in F2-T4.
    """
    return [
        {
            "from_state": "Entwurf",
            "to_state": "In Prüfung",
            "allowed_roles": ["editor", "approver", "admin"],
            "requires_change_reason": False,
            "signature_gate": False,
        },
        {
            # F-1: entry freezes the content fields (state_meta.freeze_on_enter).
            "from_state": "In Prüfung",
            "to_state": "Freigegeben",
            "allowed_roles": ["approver", "admin"],
            "requires_change_reason": True,
            "signature_gate": False,
        },
        {
            # Rejection / rework path.
            "from_state": "In Prüfung",
            "to_state": "Entwurf",
            "allowed_roles": ["editor", "approver", "admin"],
            "requires_change_reason": False,
            "signature_gate": False,
        },
        {
            # F-5: reopening an approved document starts a new version and
            # lifts the freeze; the rationale is the mandatory change reason.
            "from_state": "Freigegeben",
            "to_state": "In Prüfung",
            "allowed_roles": ["editor", "approver", "admin"],
            "requires_change_reason": True,
            "signature_gate": False,
        },
        {
            # F-6: the document is replaced by a successor (new Document +
            # "references" link with rationale "supersedes").
            "from_state": "Freigegeben",
            "to_state": "Abgelöst",
            "allowed_roles": ["approver", "admin"],
            "requires_change_reason": True,
            "signature_gate": False,
        },
        {
            "from_state": "Freigegeben",
            "to_state": "Archiviert",
            "allowed_roles": ["approver", "admin"],
            "requires_change_reason": False,
            "signature_gate": False,
        },
        {
            "from_state": "Abgelöst",
            "to_state": "Archiviert",
            "allowed_roles": ["approver", "admin"],
            "requires_change_reason": False,
            "signature_gate": False,
        },
    ]


def _test_plan_transitions() -> list[dict[str, Any]]:
    """Issue #2329 — the TestPlan lifecycle (ISTQB CTAL-TM test strategy).

    States use the German house vocabulary like ``document_default``;
    "Entwurf" is ``states[0]`` (the definition's ``initial_state``). The plan
    is a strategy document: "In Prüfung" is the review step, "Freigegeben" the
    approved strategy a campaign runs against, "Archiviert" the terminal
    dead-end. Freeze/gate behaviour is not encoded here; entry into
    "Freigegeben" is signalled via ``state_meta.freeze_on_enter`` exactly like
    the document lifecycle.
    """
    return [
        {
            "from_state": "Entwurf",
            "to_state": "In Prüfung",
            "allowed_roles": ["editor", "approver", "admin"],
            "requires_change_reason": False,
            "signature_gate": False,
        },
        {
            "from_state": "In Prüfung",
            "to_state": "Freigegeben",
            "allowed_roles": ["approver", "admin"],
            "requires_change_reason": True,
            "signature_gate": False,
        },
        {
            # Rejection / rework path.
            "from_state": "In Prüfung",
            "to_state": "Entwurf",
            "allowed_roles": ["editor", "approver", "admin"],
            "requires_change_reason": False,
            "signature_gate": False,
        },
        {
            # Re-opening an approved plan starts a new revision; the rationale
            # is the mandatory change reason.
            "from_state": "Freigegeben",
            "to_state": "In Prüfung",
            "allowed_roles": ["editor", "approver", "admin"],
            "requires_change_reason": True,
            "signature_gate": False,
        },
        {
            "from_state": "Freigegeben",
            "to_state": "Archiviert",
            "allowed_roles": ["approver", "admin"],
            "requires_change_reason": False,
            "signature_gate": False,
        },
    ]


def _work_item_minimal_transitions() -> list[dict[str, Any]]:
    """Plan F F3-T2 — the smallest work-item lifecycle (concept §5.2, E8).

    ``work_item_minimal`` deliberately carries only the execution state:
    ``todo -> in_progress -> done`` plus the ``dropped`` terminal. The
    ``blocked``/``in_review`` states belong to the tiered schemas
    (``work_item_standard``/``work_item_extended``), not to a superset here —
    each preset is provisioned independently.
    """
    return [
        {
            "from_state": "todo",
            "to_state": "in_progress",
            "allowed_roles": ["editor", "admin"],
            "requires_change_reason": False,
            "signature_gate": False,
        },
        {
            "from_state": "in_progress",
            "to_state": "done",
            "allowed_roles": ["editor", "admin"],
            "requires_change_reason": False,
            "signature_gate": False,
        },
        {
            "from_state": "todo",
            "to_state": "dropped",
            "allowed_roles": ["editor", "admin"],
            "requires_change_reason": False,
            "signature_gate": False,
        },
        {
            "from_state": "in_progress",
            "to_state": "dropped",
            "allowed_roles": ["editor", "admin"],
            "requires_change_reason": False,
            "signature_gate": False,
        },
    ]


def _work_item_standard_transitions() -> list[dict[str, Any]]:
    """``work_item_minimal`` plus the ``blocked`` state (concept §5.2).

    Entering ``blocked`` is additionally guarded by the data precondition
    ``blocked_reason`` (``workflow.precondition_rules``, rule 10); the graph
    itself only carries the role/reason structure every other transition has.
    """
    transitions = _work_item_minimal_transitions()
    transitions.extend(
        [
            {
                "from_state": "in_progress",
                "to_state": "blocked",
                "allowed_roles": ["editor", "admin"],
                "requires_change_reason": False,
                "signature_gate": False,
            },
            {
                "from_state": "blocked",
                "to_state": "in_progress",
                "allowed_roles": ["editor", "admin"],
                "requires_change_reason": False,
                "signature_gate": False,
            },
            {
                "from_state": "blocked",
                "to_state": "dropped",
                "allowed_roles": ["editor", "admin"],
                "requires_change_reason": False,
                "signature_gate": False,
            },
        ]
    )
    return transitions


def _work_item_extended_transitions() -> list[dict[str, Any]]:
    """``work_item_standard`` plus a human approval gate before ``done``.

    The extended lifecycle deliberately declares **no** direct
    ``in_progress -> done`` edge: ``done`` can only be reached from
    ``in_review`` and only by an ``approver``/``admin`` (spec §4). That is the
    structural half of "done in extended requires a human sign-off"; the
    service that performs the transition records ``approved_by``/
    ``approved_at`` (F3-T4), signalled by
    ``state_meta["done"]["requires_approval"]``.
    """
    transitions = [
        t
        for t in _work_item_standard_transitions()
        if (t["from_state"], t["to_state"]) != ("in_progress", "done")
    ]
    transitions.extend(
        [
            {
                "from_state": "in_progress",
                "to_state": "in_review",
                "allowed_roles": ["editor", "approver", "admin"],
                "requires_change_reason": False,
                "signature_gate": False,
            },
            {
                "from_state": "in_review",
                "to_state": "in_progress",
                "allowed_roles": ["editor", "admin"],
                "requires_change_reason": False,
                "signature_gate": False,
            },
            {
                # Human sign-off: the only edge into "done" in this preset.
                "from_state": "in_review",
                "to_state": "done",
                "allowed_roles": ["approver", "admin"],
                "requires_change_reason": False,
                "signature_gate": False,
            },
            {
                "from_state": "in_review",
                "to_state": "dropped",
                "allowed_roles": ["editor", "admin"],
                "requires_change_reason": False,
                "signature_gate": False,
            },
        ]
    )
    return transitions


def _risk_transitions() -> list[dict[str, Any]]:
    # State values match application.models.Risk.RiskStatus.
    return [
        {
            "from_state": "Identified",
            "to_state": "Monitored",
            "allowed_roles": ["editor", "admin"],
            "requires_change_reason": False,
            "signature_gate": False,
        },
        {
            "from_state": "Identified",
            "to_state": "Accepted",
            "allowed_roles": ["approver", "admin"],
            "requires_change_reason": True,
            "signature_gate": False,
        },
        {
            "from_state": "Monitored",
            "to_state": "Mitigated",
            "allowed_roles": ["editor", "admin"],
            "requires_change_reason": False,
            "signature_gate": False,
        },
        {
            "from_state": "Monitored",
            "to_state": "Accepted",
            "allowed_roles": ["approver", "admin"],
            "requires_change_reason": True,
            "signature_gate": False,
        },
        {
            "from_state": "Mitigated",
            "to_state": "Closed",
            "allowed_roles": ["approver", "admin"],
            "requires_change_reason": False,
            "signature_gate": False,
        },
        {
            "from_state": "Accepted",
            "to_state": "Closed",
            "allowed_roles": ["approver", "admin"],
            "requires_change_reason": False,
            "signature_gate": False,
        },
    ]


def _issue_transitions() -> list[dict[str, Any]]:
    # State values match persistence.models.Issue.IssueStatus values.
    #
    # GH-1881: lowercased (was "Open"/"In Progress"/"Resolved"/"Closed"/
    # "Wontfix"). Issue was the last artifact workflow spelled in Title Case,
    # which meant its graph mixed two vocabularies as soon as the engine
    # injected the lowercase "proposed"/"rejected" states — clients POSTing
    # ``in_progress`` got "Transition not allowed: 'Open' → 'in_progress' is
    # not defined" and only the exact label with a space worked. Same fix and
    # same rationale as GH-453 for TestCase; the human-readable spelling lives
    # in Issue.IssueStatus's *label* and in the frontend label map, not in the
    # value.
    return [
        {
            "from_state": "open",
            "to_state": "in_progress",
            "allowed_roles": ["editor", "admin"],
            "requires_change_reason": False,
            "signature_gate": False,
        },
        {
            "from_state": "in_progress",
            "to_state": "resolved",
            "allowed_roles": ["editor", "admin"],
            "requires_change_reason": False,
            "signature_gate": False,
        },
        {
            "from_state": "in_progress",
            "to_state": "wontfix",
            "allowed_roles": ["approver", "admin"],
            "requires_change_reason": True,
            "signature_gate": False,
        },
        {
            "from_state": "resolved",
            "to_state": "closed",
            "allowed_roles": ["approver", "admin"],
            "requires_change_reason": False,
            "signature_gate": False,
        },
        {
            # Reopen path.
            "from_state": "resolved",
            "to_state": "in_progress",
            "allowed_roles": ["editor", "admin"],
            "requires_change_reason": False,
            "signature_gate": False,
        },
        {
            "from_state": "open",
            "to_state": "wontfix",
            "allowed_roles": ["approver", "admin"],
            "requires_change_reason": True,
            "signature_gate": False,
        },
    ]


def _interview_transitions() -> list[dict[str, Any]]:
    # State values match persistence.models.InterviewSession.STATUS_CHOICES.
    # No approval gate: an interview's completion/abandonment is a direct
    # consequence of the chat flow (formalize() / the 30-day lazy-abandon
    # sweep), not a business sign-off someone reviews and approves — every
    # transition is editor-self-service, matching who is already allowed to
    # run interview.* in the first place.
    return [
        {
            "from_state": "in_progress",
            "to_state": "completed",
            "allowed_roles": ["editor", "admin"],
            "requires_change_reason": False,
            "signature_gate": False,
        },
        {
            "from_state": "in_progress",
            "to_state": "abandoned",
            "allowed_roles": ["editor", "admin"],
            "requires_change_reason": False,
            "signature_gate": False,
        },
    ]


def _testcase_transitions() -> list[dict[str, Any]]:
    # State values match persistence.models.TestCase.Status VALUE strings.
    #
    # GH-453: lowercased (was "Draft"/"Ready"/"Approved"/"Deprecated"). TestCase
    # was the only persistence-app entity spelling its states in Title Case,
    # which broke case-sensitive cross-entity queries ("give me every draft
    # item"). Existing rows are rewritten by
    # workflow/migrations/0014_testcase_status_lowercase.py — that migration and
    # this list must stay in sync.
    return [
        {
            "from_state": "draft",
            "to_state": "ready",
            "allowed_roles": ["editor", "admin"],
            "requires_change_reason": False,
            "signature_gate": False,
        },
        {
            "from_state": "ready",
            "to_state": "approved",
            "allowed_roles": ["approver", "admin"],
            "requires_change_reason": True,
            "signature_gate": False,
        },
        {
            "from_state": "ready",
            "to_state": "draft",
            "allowed_roles": ["editor", "admin"],
            "requires_change_reason": False,
            "signature_gate": False,
        },
        {
            "from_state": "approved",
            "to_state": "deprecated",
            "allowed_roles": ["approver", "admin"],
            "requires_change_reason": False,
            "signature_gate": False,
        },
    ]


# ---------------------------------------------------------------------------
# "proposed" — the AI-proposal state (KI-Vorschlag-als-Zustand spec §4.1)
# ---------------------------------------------------------------------------

#: The state an artifact created by an ``actor_type="agent"`` principal lands
#: in, when the resolved graph knows it. One literal, never localized: the
#: initialization check (workflow.services.initial_state_for) and the
#: agent-confirmation guard (TransitionValidator rule 0) both key on it.
PROPOSED_STATE = "proposed"

#: Roles allowed to confirm or discard a proposal. Deliberately the normal
#: editing roles — a proposal is a review chore, not an approval decision.
PROPOSED_ROLES: tuple[str, ...] = ("editor", "approver", "admin")

#: Preset keys that must NOT gain "proposed" (spec §4.1: minimal keeps its
#: graph). Only "minimal" — see Decision 3 in the plan: the 12 fixed-preset
#: entity types have no per-tier graph variant to exempt.
#: Preset schemas the proposal state must NOT be injected into.
#:
#: * ``minimal`` — the minimal rigor preset has no review step by design.
#: * ``interview_default`` — security review M3. An InterviewSession is
#:   *process* state (in_progress -> completed/abandoned), not a reviewable
#:   artifact: it mirrors ``InterviewSession.STATUS_CHOICES`` one-for-one and
#:   is driven by the chat flow, not by a human sign-off. Injecting the
#:   proposal state froze the single most important MCP path — an
#:   agent-started interview is seeded into ``proposed`` by
#:   ``workflow.services.initial_state_for``, whose only exits are
#:   ``in_progress`` and ``rejected``, and Rule 0 forbids the agent from
#:   taking either. The session could never reach ``completed``, and no
#:   review surface exists to let a human unblock it. Neither ``proposed``
#:   nor the injected ``rejected`` is a valid InterviewSession status either.
#: * ``work_item_*`` (Plan F F3-T2) — a WorkItem *is* the agent's own work
#:   state store (concept §9): agents must be able to create and advance it.
#:   Injecting ``proposed`` would park every agent-created item in a state
#:   Rule 0 forbids that agent to leave, and ``rejected`` is foreign to the
#:   work-item vocabulary. The tiered graphs stay exact mirrors of spec §4.
SCHEMAS_WITHOUT_PROPOSED: frozenset[str] = frozenset(
    {
        "minimal",
        "interview_default",
        "work_item_minimal",
        "work_item_standard",
        "work_item_extended",
    }
)

#: Per-schema override for the discard target. Every schema not listed gets a
#: new "rejected" state. These four already own a terminal dead-end whose name
#: a lowercase "rejected" would shadow ("Rejected" vs "rejected" on the same
#: Adr.status column) or duplicate.
_PROPOSED_REJECT_STATE: dict[str, str] = {
    "adr_default": "Rejected",
    "ccb_approval": "rejected",
    "goal_default": "Archiviert",
    "main_goal_default": "Archiviert",
    # Plan F F2-T2: a discarded Document proposal is out of service, like an
    # archived document — never silently dropped into "Entwurf".
    "document_default": "Archiviert",
    # Issue #2329: same reasoning for a discarded TestPlan proposal.
    "test_plan_default": "Archiviert",
}

_DEFAULT_REJECT_STATE = "rejected"


def inject_proposed_state(
    schema: dict[str, Any], reject_state: str = _DEFAULT_REJECT_STATE
) -> dict[str, Any]:
    """Return a copy of *schema* extended with the "proposed" state.

    Adds the state at index **1** — never index 0. ``states[0]`` is the
    definition's ``initial_state`` (:pyattr:`WorkflowDefinitionDTO.initial_state`)
    and must keep matching the entity's ``status`` column default, because
    ``StateLifecycleManager._sync_status_mirror`` writes ``current_state``
    verbatim into that column.

    Two outgoing transitions are added:

    * confirm: ``proposed -> states[0]`` (no change_reason)
    * discard: ``proposed -> reject_state`` (change_reason required)

    A *reject_state* that is not already a member gets appended and flagged
    ``is_outdated_equivalent`` — the existing "treat as terminal / hide from
    active lists" signal, so no downstream consumer needs to learn a new state.

    Idempotent: re-injecting an already-injected schema is a no-op. The input
    is never mutated.

    Args:
        schema: A ``{"states": [...], "transitions": [...], "state_meta": {...}}``
            preset schema.
        reject_state: The discard target state name.

    Returns:
        A deep copy carrying the proposal state, transitions and metadata.
    """
    result = copy.deepcopy(schema)
    states: list[str] = list(result.get("states") or [])
    if not states:
        return result
    initial_state = states[0]

    if PROPOSED_STATE not in states:
        states.insert(1, PROPOSED_STATE)
    if reject_state not in states:
        states.append(reject_state)
        state_meta = result.get("state_meta", {})
        state_meta[reject_state] = {
            **state_meta.get(reject_state, {}),
            "is_outdated_equivalent": True,
        }
        result["state_meta"] = state_meta
    result["states"] = states

    transitions: list[dict[str, Any]] = list(result.get("transitions") or [])
    existing = {(t["from_state"], t["to_state"]) for t in transitions}
    for to_state, needs_reason in (
        (initial_state, False),
        (reject_state, True),
    ):
        if (PROPOSED_STATE, to_state) in existing:
            continue
        transitions.append(
            {
                "from_state": PROPOSED_STATE,
                "to_state": to_state,
                "allowed_roles": list(PROPOSED_ROLES),
                "requires_change_reason": needs_reason,
                "signature_gate": False,
            }
        )
    result["transitions"] = transitions
    return result


PRESET_SCHEMAS: dict[str, dict[str, Any]] = {
    "minimal": {
        "states": ["draft", "done"],
        "transitions": _minimal_transitions(),
    },
    "standard": {
        # ADR-028 A1: "released" is the explicit release state; entering it
        # freezes the content position (freeze_on_enter). Existing rows are
        # never moved there automatically — the data migration only changes the
        # definition.
        "states": ["draft", "approved", "released", "deprecated"],
        "transitions": _standard_transitions(),
        "state_meta": {
            "deprecated": {"is_outdated_equivalent": True},
            "released": {"freeze_on_enter": True},
        },
    },
    "extended": {
        # REQ-L2-WE-011: "implemented"/"verified" added after "approved" to
        # express the V-model right-hand side. "draft" stays first (used as
        # WorkflowDefinitionDTO.initial_state) and "deprecated" stays last;
        # existing items already in approved/deprecated are unaffected since
        # both states remain valid members of this preset (backward-compatible).
        "states": [
            "draft",
            "in_review",
            "approved",
            "implemented",
            "verified",
            "released",
            "deprecated",
        ],
        "transitions": _extended_transitions(),
        "state_meta": {
            "deprecated": {"is_outdated_equivalent": True},
            # ADR-028 A1: explicit release state; see the standard schema.
            "released": {"freeze_on_enter": True},
        },
    },
    "ccb_approval": {
        # REQ-157: CCB (Configuration Control Board) approval workflow for
        # Change Requests. Reuses the WorkflowEngine state machine with role
        # checks and change_reason enforcement on critical transitions.
        #
        # States: draft → submitted → under_review → approved|rejected → implemented
        # rejected allows rework back to draft.
        #
        # Role mapping uses existing RBAC roles (admin/editor/viewer/approver
        # from auth_tenancy/models.py). "requestor" maps to "editor" in the
        # existing role set since a dedicated requestor role does not exist.
        #
        # Spec §4.5 / AC-24: the change-impact gate, refresh and freeze edges
        # are explicit markers, never inferred from roles or state names. The
        # stock default puts the gate + freeze on "draft -> submitted" and the
        # freshness re-check on the two post-approval edges. Every
        # ChangeRequest definition must end up with exactly one
        # ``change_impact_gate`` and exactly one ``change_set_freeze``
        # (``change_impact_refresh`` may repeat or be absent).
        "states": ["draft", "submitted", "under_review", "approved", "rejected", "implemented"],
        "transitions": [
            {
                # Requestor submits the CR for CCB review. This is the gate
                # edge: the analysis must be complete and fresh here, and the
                # Change Set freezes from here on.
                "from_state": "draft",
                "to_state": "submitted",
                "allowed_roles": ["editor", "admin"],
                "requires_change_reason": True,
                "signature_gate": False,
                "change_impact_gate": True,
                "change_impact_refresh": False,
                "change_set_freeze": True,
            },
            {
                # CCB reviewer takes the CR into active review.
                "from_state": "submitted",
                "to_state": "under_review",
                "allowed_roles": ["approver", "admin"],
                "requires_change_reason": False,
                "signature_gate": False,
                "change_impact_gate": False,
                "change_impact_refresh": False,
                "change_set_freeze": False,
            },
            {
                # CCB approves the change. change_reason documents the rationale.
                # The analysis freshness is re-checked on the approval edge.
                "from_state": "under_review",
                "to_state": "approved",
                "allowed_roles": ["approver", "admin"],
                "requires_change_reason": True,
                "signature_gate": False,
                "change_impact_gate": False,
                "change_impact_refresh": True,
                "change_set_freeze": False,
            },
            {
                # CCB rejects the change. change_reason mandatory (REQ-157).
                "from_state": "under_review",
                "to_state": "rejected",
                "allowed_roles": ["approver", "admin"],
                "requires_change_reason": True,
                "signature_gate": False,
                "change_impact_gate": False,
                "change_impact_refresh": False,
                "change_set_freeze": False,
            },
            {
                # Implementation team marks the approved CR as implemented.
                # The analysis is re-checked once more before implementation.
                "from_state": "approved",
                "to_state": "implemented",
                "allowed_roles": ["editor", "admin"],
                "requires_change_reason": False,
                "signature_gate": False,
                "change_impact_gate": False,
                "change_impact_refresh": True,
                "change_set_freeze": False,
            },
            {
                # Requestor reworks a rejected CR and resubmits for CCB.
                "from_state": "rejected",
                "to_state": "draft",
                "allowed_roles": ["editor", "admin"],
                "requires_change_reason": False,
                "signature_gate": False,
                "change_impact_gate": False,
                "change_impact_refresh": False,
                "change_set_freeze": False,
            },
        ],
        "state_meta": {"rejected": {"is_outdated_equivalent": True}},
    },
    # REQ-165/REQ-166: per-entity-type defaults (see builders above).
    "need_default": {
        "states": ["draft", "in_review", "approved", "deprecated"],
        "transitions": _need_transitions(),
        "state_meta": {"deprecated": {"is_outdated_equivalent": True}},
    },
    "adr_default": {
        "states": ["Draft", "In Review", "Approved", "Rejected", "Superseded"],
        "transitions": _adr_transitions(),
        # REQ-Phase3: "auto" derivation policy should reach the entity's
        # intended steady state, not stop at the first approval gate
        # ("In Review" -> "Approved" is approver/admin-only). "Approved" is
        # explicitly marked as the auto-approve target so _auto_approve
        # crosses that one gate and then stops (never continues on to the
        # business-terminal "Superseded").
        #
        # SYSTEMAUDIT P1-16: "Rejected" and "Superseded" are this preset's
        # terminal dead-ends — a rejected ADR was never adopted, a superseded
        # one has been replaced by its successor (adr_service links the two
        # via ``superseded_by_id``). Both carry the same meaning as
        # ``ccb_approval``'s "rejected", ``issue_default``'s "Wontfix" and
        # ``interview_default``'s "abandoned", so they get the same flag: no
        # automatic policy (``ai_derivation_service._auto_approve``,
        # ``review.approve``) may ever walk an item *into* them.
        # NOTE: this preset is the first with TWO is_outdated_equivalent
        # states. Any future consumer that resolves "the" outdated-equivalent
        # state by taking the first match in ``states`` (as
        # ``GoalService._resolve_archive_state`` does for goal_default) would
        # pick "Rejected" here — which is a rejection, not an archive. Such a
        # consumer must scope its lookup, not assume uniqueness.
        "state_meta": {
            "Approved": {"auto_approve_target": True},
            "Rejected": {"is_outdated_equivalent": True},
            "Superseded": {"is_outdated_equivalent": True},
        },
    },
    "risk_default": {
        "states": ["Identified", "Monitored", "Mitigated", "Accepted", "Closed"],
        "transitions": _risk_transitions(),
        # REQ-Phase3: "Mitigated" is the sensible auto-approve endpoint — it
        # is reachable via editor-only hops (no gate-crossing needed here),
        # sits directly before the approver-only "Closed" gate, and matches
        # the intermediate state already asserted by the regression test
        # (test_auto_approve_stops_before_approval_gate_for_risk).
        #
        # SYSTEMAUDIT P1-16: "Closed" is the terminal disposition — the risk
        # is off the register and no longer actively managed. Flagging it
        # keeps the automatic policies off it, exactly as "Mitigated"
        # (a genuine steady state) stays reachable. This does NOT hide closed
        # risks from any list: is_outdated_equivalent is a "never transition
        # into this automatically" marker, not a visibility filter — the
        # soft-delete filter is the mirrored ``Risk.status == "outdated"``
        # column (see lifecycle_manager._STATUS_MIRROR_MODELS).
        "state_meta": {
            "Mitigated": {"auto_approve_target": True},
            "Closed": {"is_outdated_equivalent": True},
        },
    },
    "issue_default": {
        # GH-1881: lowercase state values (was Title Case) — see
        # _issue_transitions. Existing installs need a data migration for
        # GlobalWorkflowDefinition/WorkflowEngineDefinition/WorkflowItemState.
        "states": ["open", "in_progress", "resolved", "closed", "wontfix"],
        "transitions": _issue_transitions(),
        # REQ-Phase3 / GH-370: "resolved" is the intended auto-approve
        # destination — review.approve() must move an Issue towards being
        # fixed, never towards the reject-equivalent "wontfix" state (see
        # is_outdated_equivalent below). Without this flag,
        # ReviewToolGroup._transition_to_gate_target's fallback picked the
        # first approval-gated transition it found, which from "open" is
        # "open" -> "wontfix" (the only approver/admin-gated hop) — the
        # opposite of what "approve" should mean.
        "state_meta": {
            "wontfix": {"is_outdated_equivalent": True},
            "resolved": {"auto_approve_target": True},
        },
    },
    # 2026-08-20: Interview-Session UI-visibility fix. "abandoned" is the
    # is_outdated_equivalent state (an abandoned session should be excluded
    # from list views the same way every other type's terminal-reject state
    # is) — "completed" is a genuine terminal success state, not equivalent
    # to outdated.
    "interview_default": {
        "states": ["in_progress", "completed", "abandoned"],
        "transitions": _interview_transitions(),
        "state_meta": {"abandoned": {"is_outdated_equivalent": True}},
    },
    # GH-453: lowercase state values (was Title Case) so "draft"/"approved"
    # mean the same string here as for Requirement/StakeholderNeed/Need/
    # Architecture. The human-readable spelling lives in TestCase.Status's
    # *label* and in the frontend label map, not in the value.
    "testcase_default": {
        "states": ["draft", "ready", "approved", "deprecated"],
        "transitions": _testcase_transitions(),
        "state_meta": {"deprecated": {"is_outdated_equivalent": True}},
    },
    # REQ-171: ArchitectureElement default workflow (no status mirror; state
    # lives in WorkflowItemState only). "draft" is the initial_state.
    "architecture_default": {
        # ADR-028 A1: explicit release state for the element lifecycle too.
        "states": ["draft", "in_review", "approved", "released", "deprecated"],
        "transitions": _architecture_transitions(),
        "state_meta": {
            "deprecated": {"is_outdated_equivalent": True},
            "released": {"freeze_on_enter": True},
        },
    },
    # REQ-173: Icd, Diagram, GlossaryTerm share one design/review/approve/retire
    # lifecycle (see _design_lifecycle_transitions). None has a denormalized
    # status mirror column; GlossaryTerm's separate `lifecycle_status` field is
    # soft-delete only (REQ-006). State lives solely in WorkflowItemState.
    "icd_default": {
        "states": ["draft", "in_review", "approved", "deprecated"],
        "transitions": _design_lifecycle_transitions(),
        "state_meta": {"deprecated": {"is_outdated_equivalent": True}},
    },
    "diagram_default": {
        "states": ["draft", "in_review", "approved", "deprecated"],
        "transitions": _design_lifecycle_transitions(),
        "state_meta": {"deprecated": {"is_outdated_equivalent": True}},
    },
    "glossary_term_default": {
        "states": ["draft", "in_review", "approved", "deprecated"],
        "transitions": _design_lifecycle_transitions(),
        "state_meta": {"deprecated": {"is_outdated_equivalent": True}},
    },
    # REQ-L2-TE-020: Goal/MainGoal share one draft/approve/archive lifecycle.
    # Both models mirror workflow state into a denormalized "status" column
    # (application.models.Goal.status / MainGoal.status, default "Entwurf"),
    # so they are wired into lifecycle_manager._STATUS_MIRROR_MODELS. "Entwurf"
    # is the initial_state (states[0]).
    "goal_default": {
        "states": ["Entwurf", "Freigegeben", "Archiviert"],
        "transitions": _goal_transitions(),
        "state_meta": {"Archiviert": {"is_outdated_equivalent": True}},
    },
    "main_goal_default": {
        "states": ["Entwurf", "Freigegeben", "Archiviert"],
        "transitions": _goal_transitions(),
        "state_meta": {"Archiviert": {"is_outdated_equivalent": True}},
    },
    # Plan F F2-T2 / ADR-026: Document artifact lifecycle. Approval detection
    # uses ``freeze_on_enter`` (spec §4) rather than an approval-target state,
    # so the Goal approval ("Freigegeben") cannot leak into foreign rules.
    # "Abgelöst" (replaced by a successor) and "Archiviert" (out of service)
    # are both terminal dead-ends for the automatic policies.
    "document_default": {
        "states": ["Entwurf", "In Prüfung", "Freigegeben", "Abgelöst", "Archiviert"],
        "transitions": _document_transitions(),
        "state_meta": {
            "Freigegeben": {"freeze_on_enter": True},
            "Abgelöst": {"is_outdated_equivalent": True},
            "Archiviert": {"is_outdated_equivalent": True},
        },
    },
    # Issue #2329: the test strategy artifact's lifecycle (ISTQB CTAL-TM).
    # Same review/approve/archive shape as document_default, including the
    # freeze-on-approval signal and the archived-state outdated equivalence.
    "test_plan_default": {
        "states": ["Entwurf", "In Prüfung", "Freigegeben", "Archiviert"],
        "transitions": _test_plan_transitions(),
        "state_meta": {
            "Freigegeben": {"freeze_on_enter": True},
            "Archiviert": {"is_outdated_equivalent": True},
        },
    },
    # Plan F F3-T2 — the three tier-dependent WorkItem lifecycles
    # (``work_item_<tier>``, spec §4). ``todo`` is ``states[0]`` in every tier,
    # so a work item created before its definition existed still projects a
    # sensible status. ``dropped`` is the terminal dead-end in all three;
    # extended additionally flags ``done`` as requiring a human approval.
    "work_item_minimal": {
        "states": ["todo", "in_progress", "done", "dropped"],
        "transitions": _work_item_minimal_transitions(),
        "state_meta": {"dropped": {"is_outdated_equivalent": True}},
    },
    "work_item_standard": {
        "states": ["todo", "in_progress", "blocked", "done", "dropped"],
        "transitions": _work_item_standard_transitions(),
        "state_meta": {"dropped": {"is_outdated_equivalent": True}},
    },
    "work_item_extended": {
        "states": ["todo", "in_progress", "blocked", "in_review", "done", "dropped"],
        "transitions": _work_item_extended_transitions(),
        "state_meta": {
            "done": {"requires_approval": True},
            "dropped": {"is_outdated_equivalent": True},
        },
    },
}

# Spec §4.1: every default graph except the exempt ones gains the proposal
# state. Applied here rather than inline in each literal so the schemas cannot
# drift apart and so `SCHEMAS_WITHOUT_PROPOSED` stays the single exemption
# list. Runs once at import; PRESET_SCHEMAS is rebound in place so existing
# `from .definition_store import PRESET_SCHEMAS` importers see the result.
for _preset_key in list(PRESET_SCHEMAS):
    if _preset_key in SCHEMAS_WITHOUT_PROPOSED:
        continue
    PRESET_SCHEMAS[_preset_key] = inject_proposed_state(
        PRESET_SCHEMAS[_preset_key],
        reject_state=_PROPOSED_REJECT_STATE.get(_preset_key, _DEFAULT_REJECT_STATE),
    )
del _preset_key


def get_state_meta(workflow_json: dict, state_name: str) -> dict:
    """Return per-state metadata (`is_outdated_equivalent`, `auto_approve_target`).

    Backward-compatible: workflow_json blobs written before either key
    existed have no "state_meta" entry at all, and any state not explicitly
    listed inside "state_meta" defaults to not-outdated / not-an-auto-target.
    Callers that only set one of the two keys on a given state (e.g. Phase 0's
    ``{"is_outdated_equivalent": True}``) still get the other key back via
    this default so ``.get("auto_approve_target")`` never raises on old data.
    """
    state_meta = workflow_json.get("state_meta", {})
    entry = state_meta.get(state_name, {})
    return {
        "is_outdated_equivalent": False,
        "auto_approve_target": False,
        **entry,
    }


# ---------------------------------------------------------------------------
# Validation errors
# ---------------------------------------------------------------------------


class WorkflowDefinitionError(Exception):
    """Raised when a definition operation violates a constraint."""


class OrphanedStateError(WorkflowDefinitionError):
    """Raised when items exist in states that are being removed (REQ-L2-WE-004)."""

    def __init__(
        self, orphaned_state: str, count: int, item_ids: list[str]
    ) -> None:
        self.orphaned_state = orphaned_state
        self.count = count
        self.item_ids = item_ids
        msg = (
            f"Workflow change blocked: {count} items in orphaned state "
            f"'{orphaned_state}'"
        )
        super().__init__(msg)


class PresetDowngradeBlockedError(WorkflowDefinitionError):
    """Raised when a preset downgrade cannot proceed (REQ-L2-WE-007)."""

    def __init__(self, incompatible_states: list[str], count: int) -> None:
        self.incompatible_states = incompatible_states
        self.count = count
        msg = (
            f"Preset downgrade blocked: {count} items in states "
            f"{incompatible_states} not valid in target preset"
        )
        super().__init__(msg)


class NoGlobalSourceError(WorkflowDefinitionError):
    """Raised when a reset-to-default has no linked global to reset to (REQ-180).

    Maps to HTTP 409 NO_GLOBAL_SOURCE: the workspace definition's
    ``source_global`` is null (pre-REQ-178 workspace, or the global row was
    deleted after inheritance). There is nothing to reset to.
    """


class StateReferencedError(WorkflowDefinitionError):
    """Raised when a state cannot be deleted because transitions reference it.

    REQ-177 (Workflow Editor edit mode). Maps to HTTP 409 Conflict: the state
    is still wired into the machine and must be disconnected first.
    """

    def __init__(self, state: str, referencing: list[str]) -> None:
        self.state = state
        self.referencing = referencing
        msg = (
            f"State '{state}' cannot be deleted while transitions reference it: "
            f"{', '.join(referencing)}"
        )
        super().__init__(msg)


# ---------------------------------------------------------------------------
# ChangeRequest change-impact markers (spec §4.5 / AC-24)
# ---------------------------------------------------------------------------

#: The only item type whose definition carries the change-impact markers.
CHANGE_IMPACT_ITEM_TYPE = "ChangeRequest"


def _marker_flags(t: dict[str, Any]) -> tuple[bool, bool, bool]:
    """Return (gate, refresh, freeze) flags of one transition dict."""
    return (
        bool(t.get("change_impact_gate", False)),
        bool(t.get("change_impact_refresh", False)),
        bool(t.get("change_set_freeze", False)),
    )


def validate_change_impact_markers(
    item_type: str, transitions: list[dict[str, Any]]
) -> None:
    """Fail closed on an invalid change-impact marker configuration (AC-24).

    Spec §4.5 fixes the invariant for ``item_type="ChangeRequest"``:

    * exactly ONE transition carries ``change_impact_gate=True``;
    * exactly ONE transition carries ``change_set_freeze=True``;
    * ``change_impact_refresh`` may be set on zero or more transitions.

    Other item types are unaffected and may carry zero markers.

    The check runs on every definition WRITE (provisioning, custom-workflow
    updates, the granular state/transition mutations and the global-default
    editor) and on the definition READ (``_dto_from_orm``), so a stored
    definition that violates the invariant never reaches the gate silently.

    A definition with no transitions at all is not checked: the editor can
    legitimately persist the empty/partial graph created by ``initialize`` and
    the individual ``add_state`` steps before the first edge exists. The first
    added transition must already satisfy the invariant (the create-transition
    body carries the flags), so no gated edge can ever exist unmarked.

    Raises:
        WorkflowDefinitionError: 0 or >1 gate markers, or 0 or >1 freeze
            markers, on a ChangeRequest definition with at least one
            transition.
    """
    if item_type != CHANGE_IMPACT_ITEM_TYPE or not transitions:
        return

    gate_count = 0
    freeze_count = 0
    for t in transitions:
        gate, _refresh, freeze = _marker_flags(t)
        gate_count += 1 if gate else 0
        freeze_count += 1 if freeze else 0

    if gate_count != 1:
        raise WorkflowDefinitionError(
            "ChangeRequest workflow requires exactly one transition marked "
            f"change_impact_gate=True (found {gate_count})"
        )
    if freeze_count != 1:
        raise WorkflowDefinitionError(
            "ChangeRequest workflow requires exactly one transition marked "
            f"change_set_freeze=True (found {freeze_count})"
        )


def inject_default_change_impact_markers(
    item_type: str, workflow_json: dict[str, Any]
) -> dict[str, Any]:
    """Add the AC-24 markers to a ``ChangeRequest`` graph that has none.

    The invariant in :func:`validate_change_impact_markers` is unconditional:
    *every* ChangeRequest definition must carry exactly one
    ``change_impact_gate`` and one ``change_set_freeze`` — not just the ones
    provisioned from the dedicated ``ccb_approval`` preset. A generic preset
    (``minimal`` / ``standard`` / ``extended``) has no such markers, so
    provisioning ``item_type="ChangeRequest"`` from one of those presets would
    otherwise fail the write-side check even though the graph itself is valid.

    This helper derives the same defaults the ``ccb_approval`` preset
    hard-codes, but from the graph's own shape:

    * gate + freeze on the first transition out of ``states[0]`` (the
      definition's initial state — the CR is analysed before it leaves its
      initial state and the change set freezes from there on);
    * ``change_impact_refresh`` on every transition INTO ``approved`` and on
      ``approved -> implemented`` when that edge exists (the freshness of the
      analysis is re-checked at the approval and implementation boundaries).

    Other item types are returned untouched (a deep copy, never the input).
    A graph that already carries a gate or freeze marker is also returned
    unchanged: an authored marker configuration is authoritative, and the
    validator decides whether it satisfies the invariant.

    Args:
        item_type: Workflow item type.
        workflow_json: ``{"states": [...], "transitions": [...]}`` document.

    Returns:
        A marked deep copy, or an untouched deep copy when nothing is to be
        injected (other item type, empty graph, or markers already present).
    """
    result = copy.deepcopy(workflow_json)
    if item_type != CHANGE_IMPACT_ITEM_TYPE:
        return result

    transitions = list(result.get("transitions") or [])
    if not transitions:
        return result
    if any(_marker_flags(t)[0] or _marker_flags(t)[2] for t in transitions):
        # Already marked (the ccb_approval preset, or a hand-authored graph).
        # Never second-guess an existing marker: the validator owns the verdict.
        return result

    states = list(result.get("states") or [])
    initial_state = states[0] if states else transitions[0].get("from_state")
    gate_index = next(
        (
            index
            for index, t in enumerate(transitions)
            if t.get("from_state") == initial_state
        ),
        None,
    )
    if gate_index is None:
        # Nothing leaves the initial state — there is no submit edge to gate.
        # Leave the graph as-is so the validator reports the real problem.
        return result

    for index, transition in enumerate(transitions):
        is_gate_edge = index == gate_index
        transition["change_impact_gate"] = is_gate_edge
        transition["change_set_freeze"] = is_gate_edge
        transition["change_impact_refresh"] = transition.get(
            "to_state"
        ) == "approved" or (
            transition.get("from_state") == "approved"
            and transition.get("to_state") == "implemented"
        )
    result["transitions"] = transitions
    return result


# ---------------------------------------------------------------------------
# Helper: build DTO from ORM record
# ---------------------------------------------------------------------------


def _dto_from_orm(record: WorkflowEngineDefinition) -> WorkflowDefinitionDTO:
    """Convert an ORM record to a WorkflowDefinitionDTO (IF-WE-INT-001).

    Fail-closed read: a ChangeRequest definition whose stored markers violate
    the AC-24 invariant raises ``WorkflowDefinitionError`` instead of handing
    the caller an ungatable graph (the gate answers
    ``CHANGE_IMPACT_POLICY_UNAVAILABLE``).
    """
    wf = record.workflow_json
    validate_change_impact_markers(
        record.item_type, list(wf.get("transitions", []))
    )
    transitions = tuple(
        TransitionDefinitionDTO(
            from_state=t["from_state"],
            to_state=t["to_state"],
            allowed_roles=tuple(t.get("allowed_roles", [])),
            requires_change_reason=bool(t.get("requires_change_reason", False)),
            signature_gate=bool(t.get("signature_gate", False)),
            change_impact_gate=bool(t.get("change_impact_gate", False)),
            change_impact_refresh=bool(t.get("change_impact_refresh", False)),
            change_set_freeze=bool(t.get("change_set_freeze", False)),
        )
        for t in wf.get("transitions", [])
    )
    return WorkflowDefinitionDTO(
        states=tuple(wf.get("states", [])),
        transitions=transitions,
        workspace_id=record.workspace_id,
        item_type=record.item_type,
        preset=record.preset,
        is_custom=record.is_custom,
        is_customized=record.is_customized,
        source_global_id=(
            str(record.source_global_id)
            if record.source_global_id is not None
            else None
        ),
    )


# ---------------------------------------------------------------------------
# COMP-WE-001  WorkflowDefinitionStore
# ---------------------------------------------------------------------------


class _PresetDefaultFactory:
    """Preset-default provisioning incl. tenant-global inheritance (COMP-WE-001).

    REQ-L3-WE001-001 (create), REQ-178 (source_global inheritance),
    REQ-180 (reset to global default). Cohesive pair extracted from
    ``WorkflowDefinitionStore``: both operations resolve the workspace row
    against its linked ``GlobalWorkflowDefinition`` and share no state with
    the store's validation or edit paths.
    """

    def create(
        self,
        workspace_id: UUID | str,
        preset: str,
        item_type: str = "Requirement",
        tenant_id: UUID | str | None = None,
    ) -> WorkflowDefinitionDTO:
        """Create the preset-default WorkflowDefinition for a new workspace.

        For Minimal preset the created record is locked (is_custom=False and
        preset="minimal"); update attempts are rejected by
        validate_and_persist_custom.

        Args:
            workspace_id: Target workspace UUID.
            preset: "minimal" | "standard" | "extended".
            item_type: Entity type (default "Requirement").
            tenant_id: Explicit tenant UUID; used only when TenantContext is
                not yet active (bootstrap scenarios).

        Returns:
            WorkflowDefinitionDTO for the created definition.

        Raises:
            WorkflowDefinitionError: Unknown preset.
        """
        if preset not in PRESET_SCHEMAS:
            raise WorkflowDefinitionError(f"Unknown preset: {preset!r}")

        schema = PRESET_SCHEMAS[preset]

        # REQ-178: inherit from the tenant-wide per-preset GlobalWorkflowDefinition
        # instead of copying PRESET_SCHEMAS straight into the workspace row. The
        # global is get-or-seeded from the preset schema on first use, so the very
        # first workspace on a (tenant, item_type, preset) establishes the global
        # default and every later workspace mirrors it via ``source_global`` with
        # ``is_customized=False`` (so a later global edit propagates in).
        resolved_tenant = tenant_id
        if resolved_tenant is None:
            # Best-effort: fall back to the active thread-local tenant context so
            # callers that rely on the manager's auto-inject still link a global.
            try:
                from persistence.tenancy import TenantContext

                resolved_tenant = TenantContext.get_tenant()
            except Exception:  # noqa: BLE001 — no context → degrade gracefully
                resolved_tenant = None

        global_def: GlobalWorkflowDefinition | None = None
        workflow_json: Any = copy.deepcopy(schema)
        if resolved_tenant is not None:
            global_def, _ = GlobalWorkflowDefinition.unscoped.get_or_create(
                tenant_id=str(resolved_tenant),
                item_type=item_type,
                preset=preset,
                defaults={
                    # AC-24: a ChangeRequest global seeded from a generic
                    # preset gets the same default markers as the workspace
                    # copy, so inheritance cannot reintroduce a markerless graph.
                    "workflow_json": inject_default_change_impact_markers(
                        item_type, copy.deepcopy(schema)
                    )
                },
            )
            workflow_json = copy.deepcopy(global_def.workflow_json)

        # AC-24: provisioning is a definition write too — the resolved graph
        # (preset seed or inherited global) must satisfy the marker invariant.
        # A ChangeRequest provisioned from a generic preset (minimal/standard/
        # extended) inherits that preset's markerless graph, so the invariant
        # is met by injecting the defaults; every other item type is untouched.
        workflow_json = inject_default_change_impact_markers(
            item_type, workflow_json
        )
        validate_change_impact_markers(
            item_type, list(workflow_json.get("transitions", []))
        )

        defaults: dict[str, Any] = {
            "preset": preset,
            "workflow_json": workflow_json,
            "is_custom": False,
            "is_customized": False,
        }
        if global_def is not None:
            defaults["source_global"] = global_def
        if resolved_tenant is not None:
            defaults["tenant_id"] = str(resolved_tenant)

        record, _ = WorkflowEngineDefinition.objects.get_or_create(
            workspace_id=str(workspace_id),
            item_type=item_type,
            defaults=defaults,
        )
        return _dto_from_orm(record)

    def reset(
        self, workspace_id: UUID | str, item_type: str
    ) -> WorkflowDefinitionDTO:
        """Overwrite the workspace definition with its global default (REQ-180).

        Copies ``source_global.workflow_json`` back into the workspace row and
        clears ``is_customized``. The workspace returns to "on-default".

        Raises:
            WorkflowDefinitionError: No workspace definition exists.
            NoGlobalSourceError: ``source_global`` is null (nothing to reset to).
        """
        record = WorkflowEngineDefinition.objects.filter(
            workspace_id=str(workspace_id), item_type=item_type
        ).first()
        if record is None:
            raise WorkflowDefinitionError(
                f"No WorkflowDefinition found for workspace={workspace_id}, "
                f"item_type={item_type}"
            )
        if record.source_global_id is None:
            raise NoGlobalSourceError(
                "Workspace workflow definition has no linked global default "
                "to reset to."
            )
        global_def = GlobalWorkflowDefinition.unscoped.filter(
            id=record.source_global_id
        ).first()
        if global_def is None:
            raise NoGlobalSourceError(
                "Workspace workflow definition has no linked global default "
                "to reset to."
            )
        record.workflow_json = copy.deepcopy(global_def.workflow_json)
        record.is_customized = False
        record.save(update_fields=["workflow_json", "is_customized", "modified_at"])
        return _dto_from_orm(record)


class WorkflowDefinitionStore:
    """CRUD + preset defaults + migration-safety for WorkflowEngineDefinitions.

    COMP-WE-001 (REQ-L2-WE-002, REQ-L2-WE-004, REQ-L2-WE-007).

    All write operations are tenant-scoped: the caller must have set the
    tenant context (TenantContext.set_tenant) before invoking any method.
    """

    def __init__(self) -> None:
        self._preset_defaults = _PresetDefaultFactory()

    # -- Read (IF-WE-INT-001, IF-WE-INT-003) ---------------------------------

    def get_workflow_json(
        self, workspace_id: UUID | str, item_type: str
    ) -> dict[str, Any]:
        """Return the raw ``workflow_json`` for a workspace / item-type.

        ``get_definition`` projects the record onto ``WorkflowDefinitionDTO``,
        which deliberately drops the per-state metadata block. Callers that
        need ``get_state_meta`` (e.g. the ``auto_approve_target`` flag used by
        the ``review.*`` MCP tools) therefore need the untouched document.

        Unlike ``get_definition`` this does **not** raise when nothing is
        configured — it returns an empty dict, so callers can treat "no
        workflow" and "workflow without metadata" uniformly.

        Args:
            workspace_id: Owning workspace.
            item_type:    Entity type key (e.g. ``"Requirement"``).

        Returns:
            The stored ``workflow_json`` document, or ``{}`` if no definition
            exists for that workspace/type.
        """
        record = WorkflowEngineDefinition.objects.filter(
            workspace_id=str(workspace_id), item_type=item_type
        ).first()
        return record.workflow_json if record is not None else {}

    def get_definition(
        self, workspace_id: UUID | str, item_type: str
    ) -> WorkflowDefinitionDTO:
        """Return the active WorkflowDefinitionDTO for a workspace / item-type.

        IF-WE-INT-001 — data returned to TransitionValidator.
        IF-WE-INT-003 — also used by StateLifecycleManager for initial_state.

        Raises:
            WorkflowDefinitionError: No definition found for the workspace/type.
        """
        record = WorkflowEngineDefinition.objects.filter(
            workspace_id=str(workspace_id), item_type=item_type
        ).first()
        if record is None:
            raise WorkflowDefinitionError(
                f"No WorkflowDefinition found for workspace={workspace_id}, "
                f"item_type={item_type}"
            )
        return _dto_from_orm(record)

    def resolve_item_type(
        self, workspace_id: UUID | str, item_type: str
    ) -> str | None:
        """Resolve a caller-supplied ``item_type`` to the workspace's spelling.

        Issue #1356: the MCP ``review.*`` tools accept ``item_type`` as a free
        string and agents naturally send the lowercase entity name
        (``"requirement"``). Every engine lookup — ``get_definition``,
        ``get_item_state``, ``list_item_states`` — matches ``item_type``
        exactly, so a case mismatch silently found nothing and the facade
        degraded to ``current_state=None`` ("No approval-shaped transition is
        available from 'None'"). This resolves the caller's spelling against
        the workspace's own ``WorkflowEngineDefinition`` rows before any of
        those lookups run; the exact-match engine semantics stay untouched.

        Case-insensitive, exact-case first (an exact match always wins even if
        another stored spelling happens to fold to the same key). Workspaces
        can define custom types (REQ-177), so the workspace's row is the
        authoritative spelling — not a static type list.

        Requires an active ``TenantContext`` (``WorkflowEngineDefinition.objects``
        is the tenant-scoped manager), same precondition as every other method
        here.

        Args:
            workspace_id: Owning workspace.
            item_type:    Caller-supplied type string (any case).

        Returns:
            The stored ``item_type`` spelling, or ``None`` when this workspace
            has no definition for that type (unknown or unconfigured — the
            caller cannot resolve a state either way).
        """
        wanted = str(item_type).strip() if item_type is not None else ""
        if not wanted:
            return None

        rows = WorkflowEngineDefinition.objects.filter(
            workspace_id=str(workspace_id)
        )
        exact = rows.filter(item_type=wanted).values_list(
            "item_type", flat=True
        ).first()
        if exact is not None:
            return exact

        folded = wanted.casefold()
        for stored in rows.values_list("item_type", flat=True):
            if str(stored).casefold() == folded:
                return stored
        return None

    # -- Create default (REQ-L3-WE001-001) ------------------------------------

    def create_workspace_default_workflow(
        self,
        workspace_id: UUID | str,
        preset: str,
        item_type: str = "Requirement",
        tenant_id: UUID | str | None = None,
    ) -> WorkflowDefinitionDTO:
        """Create the preset-default WorkflowDefinition for a new workspace.

        For Minimal preset the created record is locked (is_custom=False and
        preset="minimal"); update attempts are rejected by
        validate_and_persist_custom.

        Args:
            workspace_id: Target workspace UUID.
            preset: "minimal" | "standard" | "extended".
            item_type: Entity type (default "Requirement").
            tenant_id: Explicit tenant UUID; used only when TenantContext is
                not yet active (bootstrap scenarios).

        Returns:
            WorkflowDefinitionDTO for the created definition.

        Raises:
            WorkflowDefinitionError: Unknown preset.
        """
        return self._preset_defaults.create(workspace_id, preset, item_type, tenant_id)

    # -- Reset to global default (REQ-180) ------------------------------------

    def reset_to_global(
        self, workspace_id: UUID | str, item_type: str
    ) -> WorkflowDefinitionDTO:
        """Overwrite the workspace definition with its global default (REQ-180).

        Copies ``source_global.workflow_json`` back into the workspace row and
        clears ``is_customized``. The workspace returns to "on-default".

        Raises:
            WorkflowDefinitionError: No workspace definition exists.
            NoGlobalSourceError: ``source_global`` is null (nothing to reset to).
        """
        return self._preset_defaults.reset(workspace_id, item_type)

    # -- Custom definition (REQ-L3-WE001-002) ---------------------------------

    def validate_and_persist_custom(
        self,
        workspace_id: UUID | str,
        item_type: str,
        states: list[str],
        transitions: list[dict[str, Any]],
        *,
        state_meta: dict[str, Any] | None = None,
    ) -> WorkflowDefinitionDTO:
        """Validate and persist a custom WorkflowDefinition (Extended only).

        Validation rules (fail-fast):
          1. Preset must be "extended" or "full" (workflow_configurability check).
          2. At least 2 states.
          3. At least 1 transition.
          4. Every transition references only declared states.

        Orphaned-state check is run first so existing items are not stranded.

        The persisted document keeps every non-structural key of the existing
        definition instead of rebuilding it from scratch (H-272): ``state_meta``
        in particular carries ``freeze_on_enter``, ``is_outdated_equivalent`` and
        ``auto_approve_target`` flags that a granular edit must never silently
        drop. ``state_meta`` entries of states no longer declared are pruned.

        Args:
            workspace_id: Target workspace UUID.
            item_type: Entity type.
            states: New state list.
            transitions: New transition list (dicts matching TransitionDefinitionDTO).
            state_meta: Optional replacement ``state_meta`` map. When omitted the
                existing map is carried over (pruned to the declared states); a
                caller that renames a state passes the map with the entry moved
                to the new name.

        Returns:
            Persisted WorkflowDefinitionDTO.

        Raises:
            WorkflowDefinitionError: Validation failure or preset mismatch.
            OrphanedStateError: Items would be stranded by the new definition.
        """
        self._assert_workflow_configurable(workspace_id)
        self._validate_custom_schema(states, transitions)
        self._validate_transition_states(states, transitions)
        # AC-24: every ChangeRequest write must leave exactly one gate and one
        # freeze marker behind (fail closed, same validation style).
        validate_change_impact_markers(item_type, transitions)

        # Orphaned-state check before update (REQ-L3-WE001-003)
        existing = WorkflowEngineDefinition.objects.filter(
            workspace_id=str(workspace_id), item_type=item_type
        ).first()
        if existing is not None:
            old_states = set(existing.workflow_json.get("states", []))
            self._reject_orphaned_states(
                workspace_id, item_type, old_states - set(states)
            )

        workflow_json: dict[str, Any] = (
            copy.deepcopy(existing.workflow_json or {})
            if existing is not None
            else {}
        )
        workflow_json["states"] = states
        workflow_json["transitions"] = transitions
        # H-272: never drop state_meta on a rebuild. The per-state flags
        # (freeze_on_enter, is_outdated_equivalent, auto_approve_target) drive
        # release freezes and the automatic policies, so losing them would
        # change behaviour silently. Entries of removed states are pruned.
        effective_meta = (
            state_meta if state_meta is not None else workflow_json.get("state_meta")
        )
        if isinstance(effective_meta, dict):
            declared = set(states)
            pruned_meta = {
                name: meta
                for name, meta in effective_meta.items()
                if name in declared
            }
            if pruned_meta:
                workflow_json["state_meta"] = pruned_meta
            else:
                workflow_json.pop("state_meta", None)

        if existing is not None:
            existing.workflow_json = workflow_json
            existing.is_custom = True
            # REQ-180: any edit diverges the workspace from its global default.
            existing.is_customized = True
            existing.save(
                update_fields=[
                    "workflow_json",
                    "is_custom",
                    "is_customized",
                    "modified_at",
                ]
            )
            return _dto_from_orm(existing)

        record = WorkflowEngineDefinition.objects.create(
            workspace_id=str(workspace_id),
            item_type=item_type,
            preset="extended",
            workflow_json=workflow_json,
            is_custom=True,
            is_customized=True,
        )
        return _dto_from_orm(record)

    def _assert_workflow_configurable(self, workspace_id: UUID | str) -> None:
        """Raise unless the active preset tier allows a custom definition.

        REQ-L3-WE001-002: "fixed" (minimal) forbids custom workflows entirely,
        "partial" (standard) allows them only in the extended preset.
        """
        configurability = get_workflow_configurability(str(workspace_id))
        if configurability == "fixed":
            raise WorkflowDefinitionError(
                "Workflow not configurable in minimal preset"
            )
        if configurability == "partial":
            raise WorkflowDefinitionError(
                "Custom workflows only allowed in extended preset"
            )

    @staticmethod
    def _validate_custom_schema(
        states: list[str], transitions: list[dict[str, Any]]
    ) -> None:
        """Fail-fast on a structurally invalid custom definition (REQ-L3-WE001-002).

        At least 2 states and at least 1 transition are required.
        """
        if len(states) < 2:
            raise WorkflowDefinitionError(
                "Custom workflow requires at least 2 states"
            )
        if len(transitions) < 1:
            raise WorkflowDefinitionError(
                "Custom workflow requires at least 1 transition"
            )

    @staticmethod
    def _validate_transition_states(
        states: list[str], transitions: list[dict[str, Any]]
    ) -> None:
        """Reject transitions referencing undeclared states (REQ-L3-WE001-002)."""
        state_set = set(states)
        for t in transitions:
            if t.get("from_state") not in state_set:
                raise WorkflowDefinitionError(
                    f"Invalid transition: unknown state '{t.get('from_state')}'"
                )
            if t.get("to_state") not in state_set:
                raise WorkflowDefinitionError(
                    f"Invalid transition: unknown state '{t.get('to_state')}'"
                )

    def _reject_orphaned_states(
        self,
        workspace_id: UUID | str,
        item_type: str,
        removed_states: set[str],
    ) -> None:
        """Raise while live items sit in a removed state (REQ-L2-WE-004)."""
        for orphaned in removed_states:
            self._check_orphaned_state(workspace_id, item_type, orphaned)

    # -- Orphaned-state check (REQ-L3-WE001-003) ------------------------------

    def _check_orphaned_state(
        self,
        workspace_id: UUID | str,
        item_type: str,
        state: str,
    ) -> None:
        """Raise OrphanedStateError if items exist in ``state`` (REQ-L2-WE-004)."""
        qs = WorkflowItemState.objects.filter(
            workspace_id=str(workspace_id),
            item_type=item_type,
            current_state=state,
        )
        count = qs.count()
        if count == 0:
            return
        # Collect up to 100 item IDs for the error message.
        item_ids = list(
            qs.values_list("item_id", flat=True)[:100]
        )
        raise OrphanedStateError(
            orphaned_state=state,
            count=count,
            item_ids=[str(i) for i in item_ids],
        )

    # -- Preset downgrade check (REQ-L3-WE001-004) ----------------------------

    def check_downgrade_compatibility(
        self, workspace_id: UUID | str, target_preset: str, item_type: str = "Requirement"
    ) -> None:
        """Block downgrade if items exist in states not valid for target preset.

        Args:
            workspace_id: Workspace being downgraded.
            target_preset: Target tier name.
            item_type: Entity type.

        Raises:
            PresetDowngradeBlockedError: Items in incompatible states.
            WorkflowDefinitionError: Unknown target preset.
        """
        if target_preset not in PRESET_SCHEMAS:
            raise WorkflowDefinitionError(f"Unknown target preset: {target_preset!r}")

        target_states = self._target_states_for(item_type, target_preset)

        # Find items in states NOT valid for target preset.
        counts = self._incompatible_state_counts(
            workspace_id, item_type, target_states
        )
        incompatible = [state for state, count in counts.items() if count > 0]

        if incompatible:
            raise PresetDowngradeBlockedError(
                incompatible_states=incompatible,
                count=sum(counts[state] for state in incompatible),
            )

    @staticmethod
    def _target_states_for(item_type: str, target_tier: str) -> set[str]:
        """Return the states *item_type* will have after a downgrade to *target_tier*.

        H-273: the compatibility check must compare against the graph of the
        item type, not the generic Requirement preset. Fixed-preset types keep
        their dedicated graph on every tier (e.g. ``Document`` stays on
        ``document_default``), ``WorkItem`` follows ``work_item_<tier>``, and
        only ``Requirement``/custom types map 1:1 to the tier name.
        """
        preset_key = WORKFLOW_ITEM_TYPE_PRESETS.get(item_type)
        if preset_key is None and item_type == "WorkItem":
            preset_key = WORK_ITEM_PRESET_BY_TIER.get(target_tier)
        if preset_key is None:
            preset_key = target_tier
        schema = PRESET_SCHEMAS.get(preset_key)
        if schema is None:
            # Unknown dedicated preset: fall back to the tier graph rather
            # than checking against nothing.
            schema = PRESET_SCHEMAS[target_tier]
        return set(schema["states"])

    def _incompatible_state_counts(
        self,
        workspace_id: UUID | str,
        item_type: str,
        target_states: set[str],
    ) -> dict[str, int]:
        """Return the live item count for every state the target preset lacks.

        REQ-L3-WE001-004: unknown states keep the order in which the distinct
        values are returned by the query.
        """
        all_item_states = WorkflowItemState.objects.filter(
            workspace_id=str(workspace_id), item_type=item_type
        ).values("current_state").distinct()

        counts: dict[str, int] = {}
        for row in all_item_states:
            state = row["current_state"]
            if state in target_states:
                continue
            counts[state] = WorkflowItemState.objects.filter(
                workspace_id=str(workspace_id),
                item_type=item_type,
                current_state=state,
            ).count()
        return counts

    # -- Granular edit-mode mutations (REQ-177) -------------------------------
    #
    # These read the current definition, apply one structural change, and
    # persist through ``validate_and_persist_custom`` so the same fail-fast
    # validation (preset configurability, declared-state references, orphaned
    # items) protects every edit. States are plain strings (byte-identical to
    # the entity's Status.choices — see module header); transition metadata is
    # limited to the fields the engine actually reads (allowed_roles,
    # requires_change_reason, signature_gate). Node positions, human labels and
    # descriptions are presentation-only and are NOT persisted here.

    @staticmethod
    def _validate_state_name(name: str) -> str:
        """Return a cleaned state name or raise (REQ-177).

        ``__`` is reserved as the transition-id separator (``<from>__<to>``) in
        the REST/editor layer, so it must not appear in a state name.
        """
        clean = (name or "").strip()
        if not clean:
            raise WorkflowDefinitionError("State name must not be empty")
        if "__" in clean:
            raise WorkflowDefinitionError(
                "State name must not contain '__' (reserved separator)"
            )
        return clean

    def _editable(
        self, workspace_id: UUID | str, item_type: str
    ) -> tuple[list[str], list[dict[str, Any]]]:
        """Return the current (states, transitions-as-dicts) or raise if absent."""
        dto = self.get_definition(workspace_id, item_type)
        transitions = [
            {
                "from_state": t.from_state,
                "to_state": t.to_state,
                "allowed_roles": list(t.allowed_roles),
                "requires_change_reason": t.requires_change_reason,
                "signature_gate": t.signature_gate,
                "change_impact_gate": t.change_impact_gate,
                "change_impact_refresh": t.change_impact_refresh,
                "change_set_freeze": t.change_set_freeze,
            }
            for t in dto.transitions
        ]
        return list(dto.states), transitions

    @staticmethod
    def _find_transition(
        transitions: list[dict[str, Any]], from_state: str, to_state: str
    ) -> dict[str, Any] | None:
        """Return the transition dict for a (from_state, to_state) pair or None."""
        for t in transitions:
            if t["from_state"] == from_state and t["to_state"] == to_state:
                return t
        return None

    @staticmethod
    def _rewire_transitions(
        transitions: list[dict[str, Any]], old_name: str, new_name: str
    ) -> None:
        """Move every edge endpoint from ``old_name`` to ``new_name`` (REQ-177)."""
        for t in transitions:
            if t["from_state"] == old_name:
                t["from_state"] = new_name
            if t["to_state"] == old_name:
                t["to_state"] = new_name

    @staticmethod
    def _normalized_roles(roles: list[str] | None) -> list[str]:
        """Drop blank role names and keep the admin escape hatch (convention).

        admin retains transition rights across every preset.
        """
        cleaned = [r for r in (roles or []) if r and r.strip()]
        if "admin" not in cleaned:
            cleaned.append("admin")
        return cleaned

    def add_state(
        self, workspace_id: UUID | str, item_type: str, name: str
    ) -> WorkflowDefinitionDTO:
        """Append a new state to the workflow (REQ-177).

        The new state starts unwired (no transitions); the caller connects it
        afterwards. Rejects empty or duplicate names.
        """
        clean = self._validate_state_name(name)
        states, transitions = self._editable(workspace_id, item_type)
        if clean in states:
            raise WorkflowDefinitionError(f"State '{clean}' already exists")
        states.append(clean)
        return self.validate_and_persist_custom(
            workspace_id, item_type, states, transitions
        )

    def rename_state(
        self,
        workspace_id: UUID | str,
        item_type: str,
        old_name: str,
        new_name: str,
    ) -> WorkflowDefinitionDTO:
        """Rename a state and rewire every transition that references it (REQ-177).

        Blocked when live items sit in ``old_name`` — a rename is a state
        removal from the engine's perspective (the string is the status mirror
        value), so it would strand those items. Callers must transition items
        out first.
        """
        clean = self._validate_state_name(new_name)
        states, transitions = self._editable(workspace_id, item_type)
        if old_name not in states:
            raise WorkflowDefinitionError(f"Unknown state '{old_name}'")
        if clean == old_name:
            return self.get_definition(workspace_id, item_type)
        if clean in states:
            raise WorkflowDefinitionError(f"State '{clean}' already exists")
        # Reject rename while items occupy the old state (would orphan them).
        self._check_orphaned_state(workspace_id, item_type, old_name)
        states = [clean if s == old_name else s for s in states]
        self._rewire_transitions(transitions, old_name, clean)
        # H-272: state_meta is keyed by state name, so the rename has to move
        # the entry too (e.g. a renamed release state keeps freeze_on_enter).
        state_meta = dict(
            self.get_workflow_json(workspace_id, item_type).get("state_meta") or {}
        )
        if old_name in state_meta:
            state_meta[clean] = state_meta.pop(old_name)
        return self.validate_and_persist_custom(
            workspace_id,
            item_type,
            states,
            transitions,
            state_meta=state_meta,
        )

    def delete_state(
        self, workspace_id: UUID | str, item_type: str, name: str
    ) -> WorkflowDefinitionDTO:
        """Delete a state (REQ-177).

        Rejected (409) when any transition references the state (incoming or
        outgoing) or when live items currently sit in it. The state must be
        fully disconnected first.
        """
        states, transitions = self._editable(workspace_id, item_type)
        if name not in states:
            raise WorkflowDefinitionError(f"Unknown state '{name}'")
        referencing = [
            f"{t['from_state']} -> {t['to_state']}"
            for t in transitions
            if t["from_state"] == name or t["to_state"] == name
        ]
        if referencing:
            raise StateReferencedError(name, referencing)
        # Reject when items still occupy the state (would strand them).
        self._check_orphaned_state(workspace_id, item_type, name)
        states = [s for s in states if s != name]
        return self.validate_and_persist_custom(
            workspace_id, item_type, states, transitions
        )

    def add_transition(
        self,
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
        states, transitions = self._editable(workspace_id, item_type)
        if from_state not in states:
            raise WorkflowDefinitionError(f"Unknown from_state '{from_state}'")
        if to_state not in states:
            raise WorkflowDefinitionError(f"Unknown to_state '{to_state}'")
        if self._find_transition(transitions, from_state, to_state) is not None:
            raise WorkflowDefinitionError(
                f"Transition '{from_state} -> {to_state}' already exists"
            )
        transitions.append(
            {
                "from_state": from_state,
                "to_state": to_state,
                "allowed_roles": self._normalized_roles(allowed_roles),
                "requires_change_reason": bool(requires_change_reason),
                "signature_gate": bool(signature_gate),
                "change_impact_gate": bool(change_impact_gate),
                "change_impact_refresh": bool(change_impact_refresh),
                "change_set_freeze": bool(change_set_freeze),
            }
        )
        return self.validate_and_persist_custom(
            workspace_id, item_type, states, transitions
        )

    def update_transition(
        self,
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
        """Edit an existing transition's rule metadata (REQ-177).

        The (from_state, to_state) pair is the identity and cannot change here —
        moving an edge is a delete + add. Only supplied fields are updated.
        """
        states, transitions = self._editable(workspace_id, item_type)
        target = self._find_transition(transitions, from_state, to_state)
        if target is None:
            raise WorkflowDefinitionError(
                f"Unknown transition '{from_state} -> {to_state}'"
            )
        if allowed_roles is not None:
            target["allowed_roles"] = self._normalized_roles(allowed_roles)
        if requires_change_reason is not None:
            target["requires_change_reason"] = bool(requires_change_reason)
        if signature_gate is not None:
            target["signature_gate"] = bool(signature_gate)
        if change_impact_gate is not None:
            target["change_impact_gate"] = bool(change_impact_gate)
        if change_impact_refresh is not None:
            target["change_impact_refresh"] = bool(change_impact_refresh)
        if change_set_freeze is not None:
            target["change_set_freeze"] = bool(change_set_freeze)
        return self.validate_and_persist_custom(
            workspace_id, item_type, states, transitions
        )

    def delete_transition(
        self,
        workspace_id: UUID | str,
        item_type: str,
        from_state: str,
        to_state: str,
    ) -> WorkflowDefinitionDTO:
        """Delete a transition (REQ-177)."""
        states, transitions = self._editable(workspace_id, item_type)
        remaining = [
            t
            for t in transitions
            if not (t["from_state"] == from_state and t["to_state"] == to_state)
        ]
        if len(remaining) == len(transitions):
            raise WorkflowDefinitionError(
                f"Unknown transition '{from_state} -> {to_state}'"
            )
        return self.validate_and_persist_custom(
            workspace_id, item_type, states, remaining
        )


__all__ = [
    "PRESET_SCHEMAS",
    "PROPOSED_ROLES",
    "PROPOSED_STATE",
    "SCHEMAS_WITHOUT_PROPOSED",
    "NoGlobalSourceError",
    "OrphanedStateError",
    "PresetDowngradeBlockedError",
    "StateReferencedError",
    "TransitionDefinitionDTO",
    "WorkflowDefinitionDTO",
    "WorkflowDefinitionError",
    "WorkflowDefinitionStore",
    "get_state_meta",
    "inject_proposed_state",
]
