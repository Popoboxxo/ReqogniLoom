"""
ARCH-L1-007 TraceabilityEngine — Shared data types and enumerations.

leaf_id: COMP-TE-001_TraceLinkManager, COMP-TE-002_QueryEngine,
         COMP-TE-003_CoverageCalculator, COMP-TE-004_VCRMReportGenerator
req_id: REQ-L2-TE-001, REQ-L2-TE-004, REQ-L2-TE-006, REQ-L2-TE-013

All dataclasses used as interface contracts between TraceabilityEngine
components are defined here (interface discipline: no circular imports).
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from enum import Enum

from traceability.coverage_status import (
    DEFAULT_TARGET_RATIO,
    STATUS_OK,
    CoverageStatusLight,
)

# ---------------------------------------------------------------------------
# Link-Type Enum — the built-in keys of ``link_types/builtin.py``.
# The legacy members (parent-child, implements, documents, traces, uses-term,
# copy-of) were retired by the link-type consolidation;
# ``link_types.builtin.LEGACY_LINK_TYPE_MAPPING`` records what each one became
# and the data migration moved the rows. ``satisfies``/``realizes``/``refines``
# were also retired then, but issue #950 re-introduced them as built-ins with
# new pairs (Requirement -> Goal / Requirement -> Requirement).
# ---------------------------------------------------------------------------

class LinkType(str, Enum):
    """Convenience symbols for the built-in keys.

    **NOT the validation authority** — that is
    :func:`link_types.catalog.resolve_catalog` /
    :func:`link_types.catalog.validate_link_pair`, which is per-workspace and
    tenant-extensible. This enum survives only so code that wants a symbol
    instead of a string literal has one, and it lists the built-ins only: a
    tenant-defined key has no member here by design.

    The persistence layer stores link_type as a plain CharField.
    """

    DERIVES_FROM = "derives-from"
    # UMSETZUNGSPLAN_SYSENG_2.0.md §1.4 / link-type consolidation: the
    # Requirement/ArchitectureElement decomposition edge. Absorbed the retired
    # ``parent-child`` (same direction: source is the parent) and ``realizes``.
    DECOMPOSES = "decomposes"
    # REQ-L1-042 allocation tracking. Absorbed ``satisfies``/``implements``,
    # which ran ArchitectureElement -> Requirement; ``allocated-to`` runs
    # Requirement -> ArchitectureElement, so migrated rows had their endpoints
    # swapped (``link_types.builtin.SWAPPED_LEGACY_KEYS``).
    ALLOCATED_TO = "allocated-to"
    VERIFIES = "verifies"
    # #878: the StakeholderNeed counterpart of `verifies` — a TestCase
    # validating a Need rather than a Requirement/Architecture element.
    VALIDATES = "validates"
    # REQ-L2-TE-020 ADR decision link (ADR -> ArchitectureElement):
    DECIDES = "decides"
    MITIGATES = "mitigates"
    # Absorbed ``documents``, ``traces`` and ``uses-term``.
    REFERENCES = "references"
    # Codeberg #353 Task 3: Reconciler-owned only (Codeberg #353) — never
    # hand-authored, never touched by manual trace-link CRUD.
    DIAGRAM_REF = "diagram-ref"
    # Issue #950: re-introduced after the consolidation retired the legacy keys
    # of the same names. `refines` is Requirement -> Requirement; `satisfies`
    # and `realizes` are Requirement -> Goal (only `satisfies` is
    # coverage-relevant — the ISO 15288/29148 validation edge). Since #2349
    # `satisfies` also accepts Requirement -> ArchitectureElement (any element
    # type; #877 had limited it to function elements).
    REFINES = "refines"
    SATISFIES = "satisfies"
    REALIZES = "realizes"
    # #877 (Plan B B3-T3): the functional architecture layer. An element
    # *performs* a function element (``ArchitectureElement:function``); the
    # function itself is justified by an incoming `satisfies` from a
    # Requirement. See ``traceability.audit.rules.trace_derivation_allocation``.
    PERFORMS = "performs"
    # Plan F F1.1-T2 (ENT-F1 = b): the Issue/Risk vocabulary as own types.
    # `blocks` runs Issue -> *, `resolves` * -> Issue, `threatens` Risk -> *;
    # `blocked-by`/`mitigated-by` are their upstream labels, not own types.
    # Listing them here keeps the Layer-1 fail-safe a superset of the catalog
    # (see ``_validate_link_type``) so a catalog-accepted link can persist.
    BLOCKS = "blocks"
    RESOLVES = "resolves"
    THREATENS = "threatens"
    # Plan F F2-T3 (ADR-026): the three Document link types. `documented-in`
    # records provenance (artifact -> Document), `evidences` is the non-test
    # evidence edge (Document:<kind> -> Requirement/Arch/StakeholderNeed) and
    # `depends-on` orders WorkItems. Listed here for the same reason: the
    # Layer-1 fail-safe must stay a superset of the catalog.
    DOCUMENTED_IN = "documented-in"
    EVIDENCES = "evidences"
    DEPENDS_ON = "depends-on"

    @classmethod
    def values(cls) -> frozenset[str]:
        """Return the frozenset of valid string values."""
        return frozenset(m.value for m in cls)


#: Legacy convenience set over :class:`LinkType`. **No longer a validation
#: authority** — ``link_types.catalog.validate_link_pair`` decides what a
#: workspace accepts. Still referenced by the ReqIF importer's pre-filter and
#: the MCP tool schemas until those move to the catalog (Task 21).
VALID_LINK_TYPES: frozenset[str] = LinkType.values()

#: Every link type EXCEPT the reconciler-owned DIAGRAM_REF (Codeberg #353 I1).
#: **No longer the manual-CRUD gate** — that is now the catalog's
#: ``manual_creatable``/``system_owned`` flags, enforced for every type in
#: every workspace. Kept only as the published ``link_type`` enum of the MCP
#: tool schemas until those move to the catalog.
MANUAL_LINK_TYPES: frozenset[str] = VALID_LINK_TYPES - {LinkType.DIAGRAM_REF.value}

# ---------------------------------------------------------------------------
# The SE endpoint matrix (SE_LINK_SEMANTICS, SE_CORE_ARTIFACT_TYPES,
# SAME_TYPE, check_se_link_semantics) used to live here. It is gone: endpoint
# semantics are per-workspace catalog data now, and both of its escape hatches
# (the ``se_mode`` gate and the "non-core artifact types pass unchecked"
# allow-list, audit finding U2) were removed with it. See link_types/catalog.py.
# ``normalize_artifact_type`` moved to ``link_types.catalog`` so the catalog
# owns the whole matching vocabulary.
# ---------------------------------------------------------------------------

# ---------------------------------------------------------------------------
# Direction enum for queries
# ---------------------------------------------------------------------------

class Direction(str, Enum):
    """Query direction for graph traversal."""

    UPSTREAM = "upstream"
    DOWNSTREAM = "downstream"


# ---------------------------------------------------------------------------
# Result dataclasses (interface contracts between components)
# REQ-L2-TE-004: NeighborResult
# REQ-L2-TE-005: TransitiveResult
# REQ-L2-TE-008: TraceGraphData
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class NeighborResult:
    """Direct-neighbor query result (IF-TE-EXT-IN-001, IF-TE-INT-001).

    REQ-L2-TE-004: entity_id, entity_type, link_type, direction.
    """

    entity_id: uuid.UUID
    entity_type: str          # e.g. "Artifact", "Requirement"
    link_type: str
    direction: str            # "upstream" | "downstream"
    workspace_id: uuid.UUID | None = None  # populated for cross-project results


@dataclass(frozen=True)
class TransitiveResult:
    """Transitive-hull query result (REQ-L2-TE-005).

    depth=1 means directly connected.
    """

    entity_id: uuid.UUID
    entity_type: str
    link_type: str
    direction: str
    depth: int
    workspace_id: uuid.UUID | None = None


@dataclass
class TraceGraphData:
    """Serializable trace graph for Baseline snapshots (REQ-L2-TE-008).

    IF-TE-EXT-IN-004: collect_trace_graph(workspace_id) return type.
    """

    links: list[dict]  # list of {id, source_id, target_id, link_type, tenant_id}

    def to_dict(self) -> dict:
        """Return JSON-serializable representation."""
        return {"links": self.links}


# ---------------------------------------------------------------------------
# Coverage data types (COMP-TE-003 / COMP-TE-004)
# REQ-L2-TE-006: CoverageReport
# ---------------------------------------------------------------------------

@dataclass
class CoverageReport:
    """Test-coverage summary (REQ-L2-TE-006, REQ-L2-TE-007).

    IF-TE-EXT-IN-002 return type.
    """

    total: int
    covered: int
    uncovered: list[str]
    percentage: float
    #: #424: number of distinct TestCase artifacts that were excluded from
    #: ``covered`` *solely* because they are ``origin="ai_generated"`` and
    #: ``reviewed=False``. ``origin="unknown"`` rows (pre-#424) are
    #: grandfathered and never counted here. Always ``0`` on the raw view
    #: (``include_unreviewed_ai=True``).
    pending_ai_review: int = 0
    #: #2331: the 0…1 coverage target this report was measured against and the
    #: traffic light derived from ``percentage`` against it
    #: (``ok`` | ``warn`` | ``critical``). Additive: the pre-existing fields keep
    #: their meaning, so a consumer that only reads ``percentage`` is unchanged.
    target_ratio: float = DEFAULT_TARGET_RATIO
    status_light: CoverageStatusLight = STATUS_OK

    def to_dict(self) -> dict:
        return {
            "total": self.total,
            "covered": self.covered,
            "uncovered": self.uncovered,
            "percentage": self.percentage,
            "pending_ai_review": self.pending_ai_review,
            "target_ratio": self.target_ratio,
            "status_light": self.status_light,
        }


@dataclass
class RequirementCoverageEntry:
    """Per-requirement test-case assignments used by VCRM (COMP-TE-004).

    Part of CoverageData — REQ-L2-TE-013.
    """

    requirement_id: str
    test_cases: list[dict]  # [{id, result: "Passed"|"Failed"|"Not Run", ...}]
    #: #272 / #424: identifier, title and V-model level of the requirement,
    #: additive so the REST coverage report can render a row without a second
    #: request. Empty/None when the producer did not resolve them.
    uid: str = ""
    title: str = ""
    level: int | None = None
    #: #878 (B2-T3): the requirement's ``verification_method``
    #: (Test/Review/Analysis/Inspection/Demonstration), additive so the VCRM
    #: can show *how* a requirement is to be verified. ``None`` when the
    #: requirement has no method set.
    verification_method: str | None = None


@dataclass
class CoverageData:
    """Detailed per-requirement coverage data (IF-TE-INT-004).

    Consumed by COMP-TE-004 VCRMReportGenerator.
    """

    entries: list[RequirementCoverageEntry] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "requirements": {
                e.requirement_id: {"test_cases": e.test_cases}
                for e in self.entries
            }
        }


# ---------------------------------------------------------------------------
# Validation coverage (#878, Plan B B2-T2)
# ---------------------------------------------------------------------------

@dataclass
class NeedValidationEntry:
    """Per-StakeholderNeed validation evidence (#878).

    The counterpart of :class:`RequirementCoverageEntry` for the ``validates``
    edge (TestCase -> StakeholderNeed). ``test_cases`` entries carry
    ``{id, title, latest_result}`` — the same shape the VCRM exposes
    (``latest_result`` is the display label of the newest TestRunResult, or
    ``"Not Run"`` when the test case never ran).
    """

    need_id: str
    uid: str
    title: str
    test_cases: list[dict]  # [{id, title, latest_result}]


@dataclass
class ValidationCoverageReport:
    """Validation-coverage summary for a workspace's StakeholderNeeds (#878).

    ``total`` is the number of active StakeholderNeeds, ``covered`` those with
    at least one ``validates`` link from a live TestCase that counts as
    evidence (:func:`traceability.coverage_calculator.counts_as_verification_evidence`).
    ``pending_ai_review`` counts the needs that would be covered only by an
    ``origin="ai_generated"``, unreviewed TestCase (always 0 on the raw view).
    ``entries`` and ``uncovered`` share one deterministic order: ``uid``, then
    ``need_id`` (D-SORT).
    """

    total: int
    covered: int
    uncovered: list[str]
    percentage: float
    pending_ai_review: int = 0
    entries: list[NeedValidationEntry] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "total": self.total,
            "covered": self.covered,
            "uncovered": self.uncovered,
            "percentage": self.percentage,
            "pending_ai_review": self.pending_ai_review,
        }


# ---------------------------------------------------------------------------
# VCRM types (COMP-TE-004)
# REQ-L2-TE-013
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class VCRMRow:
    """Single row in the VCRM matrix (REQ-L2-TE-013)."""

    requirement_id: str
    component_id: str
    test_case_id: str
    test_result: str  # "Passed" | "Failed" | "Not Run"
    #: #878 (B2-T3): the requirement's verification method, empty when unset.
    #: Appended last so existing field positions stay stable.
    verification_method: str = ""


@dataclass
class VCRMMatrix:
    """Full VCRM matrix (REQ-L2-TE-013)."""

    rows: list[VCRMRow] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "rows": [
                {
                    "requirement_id": r.requirement_id,
                    "component_id": r.component_id,
                    "test_case_id": r.test_case_id,
                    "test_result": r.test_result,
                    # #878 (B2-T3): additive — existing keys keep their order.
                    "verification_method": r.verification_method,
                }
                for r in self.rows
            ]
        }


__all__ = [
    "MANUAL_LINK_TYPES",
    "VALID_LINK_TYPES",
    "CoverageData",
    "CoverageReport",
    "Direction",
    "LinkType",
    "NeedValidationEntry",
    "NeighborResult",
    "RequirementCoverageEntry",
    "TraceGraphData",
    "TransitiveResult",
    "VCRMMatrix",
    "VCRMRow",
    "ValidationCoverageReport",
]
