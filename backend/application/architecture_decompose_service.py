"""
COMP-AS-N1 ArchitectureDecomposeService — KI-Copilot N1 (`architecture.decompose`).

UMSETZUNGSPLAN_SYSENG_2.0.md §3.1 + §4 Phase 4a. The most architecturally
involved copilot: it recursively decomposes a selected ArchitectureElement
(Subsystem) into child elements, generates a derived Requirement per child, and
wires the full internal trace-link set — all under a strict **Draft-Staging**
discipline (§3.1, Korrektur 4).

Two-phase, human-in-the-loop flow (no direct commit):

  1. :meth:`generate_draft` — the LLM proposes a decomposition tree in a
     **non-persistent** draft object (zero DB writes). Returned to the caller /
     UI for a diff-style review.
  2. :meth:`commit_draft` — after explicit confirmation the whole draft is
     persisted in **one transaction**; a partial failure rolls the entire batch
     back (no orphaned architecture element without its requirements).

Key architectural decisions (documented here as the ADR-01 single entry point):

  * **Draft state = response/frontend state, NOT server-persisted** (§4 Phase 4a
    migration note prefers the simpler variant). ``generate_draft`` returns the
    full draft; the client echoes it back to ``commit_draft``. No new table, no
    migration, no TTL/cleanup job. ``commit_draft`` re-validates every endpoint
    through the existing validated domain services (tenant scoping + SE endpoint
    semantics) and re-audits the result, so a tampered draft cannot bypass the
    invariants.
  * **RuleEngine check = post-commit-in-transaction, with rollback** (not a
    simulated pre-commit check). The RuleEngine reads ORM rows; simulating an
    un-persisted graph in memory would fork its query logic. Instead the draft
    is persisted inside the atomic block, the *real* RuleEngine runs against the
    now-visible rows (forced to the ``extended`` tier so ARCH-003/TRACE-P4/P5
    are all active regardless of the workspace's own tier), and any BLOCKER
    touching a newly created artifact raises :class:`DecompositionAuditError` —
    which rolls the whole transaction back. This simultaneously satisfies the
    "commit is transactional" and "N1 output passes ARCH-003/TRACE-P4/P5"
    acceptance criteria with one mechanism.
  * **N1 explicitly creates the ``derives-from`` link** (unlike the raw
    ``RequirementService.decompose()``, which only emits ``decomposes`` +
    ``allocated-to``). TRACE-P5 requires every decomposed child requirement to
    carry a ``derives-from`` back to its parent; emitting it here is what makes
    N1's output pass the auditor by construction rather than needing an Adopt
    step afterwards.
  * **Preset gate lives in this Layer-2 facade** (single entry point): N1 is
    available only at ``standard``/``extended`` rigor, never ``minimal``. Both
    phases gate, so REST and MCP are covered uniformly.

Precondition: the selected element must already have at least one
``allocated-to`` Requirement (the derivation anchor). Without a parent
requirement to derive from, ARCH-003 could never be satisfied for the generated
level, so the service refuses up front with a clear :class:`ValidationError`.
"""
from __future__ import annotations

import logging
import socket
import time
from dataclasses import dataclass, field
from typing import Any, NoReturn
from uuid import UUID

from application.ai_derivation_service import LlmResponseError
from application.audit_service import AuditService
from application.base import (
    NotFoundError,
    PermissionDeniedError,
    ServiceBase,
    ValidationError,
)
from auth_tenancy.context import AuthContext
from persistence.models import ArchitectureElement, Requirement, TraceLink
from persistence.transactions import TransactionContextManager
from traceability.audit import Finding, RuleEngine, Severity
from traceability.audit.registry import ARCH_003, TRACE_P4, TRACE_P5
from traceability.types import LinkType

logger = logging.getLogger(__name__)

# Rule ids N1 output is contractually required to pass (acceptance criterion,
# UMSETZUNGSPLAN_SYSENG_2.0.md §4 Phase 4a). Post-commit verification fails the
# commit iff one of these fires on a newly created artifact.
_N1_VERIFICATION_RULES = frozenset({ARCH_003, TRACE_P4, TRACE_P5})

# The verification always runs at the strictest tier so ARCH-003 and TRACE-P5
# (extended-only in RULE_PRESET_MAP) are active even for a standard-tier
# workspace — N1 output must satisfy them regardless of the workspace preset.
_VERIFICATION_TIER = "extended"

# Prompt slot for the recursive decomposition (llm_adapter capability
# ``arch_decompose_tree``). Spec §4: this is now a regular catalog slot
# (``architecture_decompose_tree``) rather than a module-private constant, so
# it is visible and editable in the prompt admin UI like every other prompt.
# The blast-radius bounds it used to hard-code (_MAX_BREADTH/_MAX_DEPTH) are
# now the ``max_breadth``/``max_depth`` config variables, resolvable per
# workspace.
ARCH_DECOMPOSE_PROMPT_SLOT = "architecture_decompose_tree"

#: LLM capability purpose name passed to ``provider.complete()``. Must stay in
#: the workspace-wide set of ``llm_adapter.timeouts.WORKSPACE_WIDE_PURPOSES``
#: (issue #1165) so this call runs under the long-running timeout instead of
#: the tight per-artifact default and a timeout reaches the boundary as a
#: deterministic error rather than a generic HTTP 500.
_ARCH_DECOMPOSE_PURPOSE = "arch_decompose_tree"

# Absolute, non-configurable ceiling (code-review finding on this task,
# spec §3.1 blast-radius concern). ``resolve_config_values``'s precedence
# chain puts an explicit call parameter above workspace/tenant/factory
# (Task 5, by design) -- so without a second, unconditional clamp a caller
# (e.g. an MCP tool invocation) could pass ``max_breadth=500`` straight
# through. ``max_breadth``/``max_depth`` from the catalog are the
# *admin-recommended* cap (configurable, overridable per workspace); these
# two constants are the emergency brake underneath it that nothing can
# override, applied after every other resolution step in both
# :meth:`_complete_tree` (so the prompt/audit context never claims a cap
# larger than what will actually be enforced) and :meth:`_flatten_tree`
# (the actual safety net against the tree the LLM returns).
_ABSOLUTE_MAX_BREADTH = 10
_ABSOLUTE_MAX_DEPTH = 4

ARCH_DECOMPOSE_PROMPT_TEMPLATE = (
    "Analyse the architecture element '{element_title}' and the requirements "
    "allocated to it. Decompose it into the child elements that are actually "
    "justified by its content — mirror real cohesion, do not split "
    "artificially. Choose the number of children and the number of levels "
    "yourself; use at most {max_breadth} child elements per level and at most "
    "{max_depth} levels in total. For each child element propose a concise "
    "title, a description, and a single derived requirement (title, "
    "description, rationale) that the child element must satisfy. Return a "
    "JSON array of nodes, each optionally carrying a nested 'children' array."
    # RFC #1002 PR C: the slot declares memory_context, so
    # prompt_resolver.resolve_and_render fills this before rendering.
    "\n\nRelevant memory from earlier sessions (may be empty):\n{memory_context}"
)


def _rationale_custom_fields(rationale: object) -> dict[str, Any] | None:
    """Return the custom-field carrier for a generated *element* rationale.

    ``ArchitectureElement`` has no real ``rationale`` column — unlike
    ``Requirement``, whose rationale is a first-class field (issue #871/#583)
    that ``RequirementService.create_requirement`` accepts directly (issue
    #2011). An element's generated rationale is therefore still an extended
    attribute carried by ``Artifact.custom_fields["rationale"]`` (ISO 42010
    in ``attribute_definitions.stage_matrix``); the derived Requirement uses
    the real column instead (see :meth:`commit_draft`).

    An empty rationale yields ``None`` so the created element keeps the same
    empty ``custom_fields`` map (``{}``) that every other create call without
    custom fields produces, instead of a bogus ``{"rationale": ""}`` entry.
    """
    if isinstance(rationale, str) and rationale:
        return {"rationale": rationale}
    return None


class DecompositionNotAvailableError(PermissionDeniedError):
    """Raised when N1 is invoked in a ``minimal``-rigor workspace.

    Subclasses :class:`PermissionDeniedError` so the REST layer maps it to 403
    and the MCP layer surfaces it as FEATURE_NOT_ENABLED — N1 is a
    preset-gated feature, not an authorisation failure per se, but "not
    available in this preset" is the closest existing envelope.
    """


class DecompositionAuditError(ValidationError):
    """Raised when the committed draft fails ARCH-003/TRACE-P4/P5.

    Carries the offending findings so the caller can explain *why* the commit
    was rolled back. Subclasses :class:`ValidationError` → HTTP 422.
    """

    def __init__(self, message: str, findings: list[dict[str, Any]]) -> None:
        super().__init__(message)
        self.findings = findings


def _is_timeout_failure(error: BaseException) -> bool:
    """Return True when *error* is, or wraps, a provider timeout (issue #1165).

    A real outbound call fails inside ``llm_adapter.resilient_transport``,
    which wraps the terminal failure in an ``LlmTransportError`` and preserves
    the reason text ("Carries the final error text ... so the CapabilityRouter's
    message-based categorisation still applies"). The resilience taxonomy's own
    ``TimeoutError`` is not a builtin ``TimeoutError`` subclass, so the reason
    text is the timeout signal that survives the wrapper — mirrors
    ``AiReviewService._is_timeout_failure`` (issue #951).

    ``socket`` is imported at module level rather than in this function so the
    ``(TimeoutError, socket.timeout)`` check stays identical to the ai_review
    precedent.
    """
    if isinstance(error, (TimeoutError, socket.timeout)):
        return True
    return "timeout" in str(error).lower()


class DecompositionLlmError(LlmResponseError):
    """Base: the provider behind architecture.decompose failed (issue #1165).

    Subclasses :class:`LlmResponseError` so every existing catch path keeps
    working unchanged, while the REST view can catch the two specific
    subclasses below and answer a deterministic 503/504 instead of the generic
    500 the bare ``except Exception`` used to produce.
    """

    #: Stable error code the REST envelope answers with.
    error_code = "LLM_UNAVAILABLE"


class DecompositionLlmTimeoutError(DecompositionLlmError):
    """The provider timed out after the resilience policy was exhausted."""

    error_code = "LLM_TIMEOUT"


class DecompositionLlmUnavailableError(DecompositionLlmError):
    """The provider was unavailable (transport failure / open circuit)."""

    error_code = "LLM_UNAVAILABLE"


# ---------------------------------------------------------------------------
# Draft DTOs (JSON-serialisable — no persistence).
# ---------------------------------------------------------------------------


@dataclass
class DraftRequirement:
    """A proposed derived Requirement for one draft node."""

    title: str
    description: str = ""
    rationale: str = ""

    def to_dict(self) -> dict:
        return {
            "title": self.title,
            "description": self.description,
            "rationale": self.rationale,
        }

    @classmethod
    def from_dict(cls, data: dict) -> DraftRequirement:
        return cls(
            title=str((data or {}).get("title", "")),
            description=str((data or {}).get("description", "")),
            rationale=str((data or {}).get("rationale", "")),
        )


@dataclass
class DraftNode:
    """One proposed (ArchitectureElement + derived Requirement) pair.

    ``temp_id`` is a client-side draft identifier (stable within one draft);
    ``parent_temp_id`` is ``None`` for a direct child of the selected element,
    or another node's ``temp_id`` for deeper recursion levels.
    """

    temp_id: str
    parent_temp_id: str | None
    title: str
    description: str
    element_type: str
    requirement: DraftRequirement

    def to_dict(self) -> dict:
        return {
            "temp_id": self.temp_id,
            "parent_temp_id": self.parent_temp_id,
            "title": self.title,
            "description": self.description,
            "element_type": self.element_type,
            "requirement": self.requirement.to_dict(),
        }

    @classmethod
    def from_dict(cls, data: dict) -> DraftNode:
        temp_id = str((data or {}).get("temp_id", "")).strip()
        if not temp_id:
            raise ValidationError("Draft node is missing 'temp_id'.")
        title = str((data or {}).get("title", "")).strip()
        if not title:
            raise ValidationError(f"Draft node '{temp_id}' is missing 'title'.")
        parent = data.get("parent_temp_id")
        return cls(
            temp_id=temp_id,
            parent_temp_id=str(parent) if parent else None,
            title=title,
            description=str(data.get("description", "")),
            element_type=str(data.get("element_type") or "component"),
            requirement=DraftRequirement.from_dict(data.get("requirement") or {}),
        )


@dataclass
class DecompositionDraft:
    """The full, non-persistent proposal returned by :meth:`generate_draft`."""

    workspace_id: str
    root_element_id: str
    parent_requirement_id: str
    provider: str
    degraded: bool
    nodes: list[DraftNode] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "workspace_id": self.workspace_id,
            "root_element_id": self.root_element_id,
            "parent_requirement_id": self.parent_requirement_id,
            "provider": self.provider,
            "degraded": self.degraded,
            "nodes": [n.to_dict() for n in self.nodes],
        }

    @classmethod
    def from_dict(cls, data: dict) -> DecompositionDraft:
        if not isinstance(data, dict):
            raise ValidationError("Draft payload must be an object.")
        root_element_id = str(data.get("root_element_id", "")).strip()
        parent_requirement_id = str(data.get("parent_requirement_id", "")).strip()
        if not root_element_id or not parent_requirement_id:
            raise ValidationError(
                "Draft is missing 'root_element_id' or 'parent_requirement_id'."
            )
        raw_nodes = data.get("nodes")
        if not isinstance(raw_nodes, list) or not raw_nodes:
            raise ValidationError("Draft must contain a non-empty 'nodes' list.")
        return cls(
            workspace_id=str(data.get("workspace_id", "")),
            root_element_id=root_element_id,
            parent_requirement_id=parent_requirement_id,
            provider=str(data.get("provider", "")),
            degraded=bool(data.get("degraded", False)),
            nodes=[DraftNode.from_dict(n) for n in raw_nodes],
        )


@dataclass
class CommitResult:
    """Outcome of a successful :meth:`commit_draft`."""

    root_element_id: str
    created_element_ids: list[str] = field(default_factory=list)
    created_requirement_ids: list[str] = field(default_factory=list)
    created_link_ids: list[str] = field(default_factory=list)
    verified_rules: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "committed": True,
            "root_element_id": self.root_element_id,
            "created_element_ids": self.created_element_ids,
            "created_requirement_ids": self.created_requirement_ids,
            "created_link_ids": self.created_link_ids,
            "verified_rules": sorted(self.verified_rules),
            "counts": {
                "elements": len(self.created_element_ids),
                "requirements": len(self.created_requirement_ids),
                "links": len(self.created_link_ids),
            },
        }


class ArchitectureDecomposeService(ServiceBase):
    """Single-Entry-Point facade for the N1 architecture-decompose copilot."""

    def __init__(
        self,
        architecture_service=None,
        requirement_service=None,
        trace_link_service=None,
        engine: RuleEngine | None = None,
    ) -> None:
        # Deferred imports keep the module import graph acyclic (these services
        # import back into application/*).
        from application.architecture_service import ArchitectureService
        from application.requirement_service import RequirementService
        from application.trace_link_service import TraceLinkService

        self._architecture = architecture_service or ArchitectureService()
        self._requirements = requirement_service or RequirementService()
        self._trace = trace_link_service or TraceLinkService()
        self._engine = engine or RuleEngine()

    # ------------------------------------------------------------------
    # Preset gate (single entry point)
    # ------------------------------------------------------------------

    @staticmethod
    def _assert_preset_allows(workspace_id: str | UUID) -> str:
        """Return the workspace tier, refusing ``minimal`` (§3.1 preset gate).

        Reuses :meth:`AuditService.resolve_tier` (the preset SSOT), which never
        returns ``minimal`` on a lookup glitch — so only a genuinely
        minimal-rigor workspace is blocked.
        """
        tier = AuditService.resolve_tier(workspace_id)
        if tier == "minimal":
            raise DecompositionNotAvailableError(
                "architecture.decompose (N1) is not available in the 'minimal' "
                "rigor preset; switch the workspace to 'standard' or 'extended'."
            )
        return tier

    # ------------------------------------------------------------------
    # Phase 1 — generate draft (no persistence)
    # ------------------------------------------------------------------

    def generate_draft(
        self,
        ctx: AuthContext,
        element_id: UUID | str,
        *,
        max_breadth: int | None = None,
        max_depth: int | None = None,
    ) -> DecompositionDraft:
        """Propose a decomposition for *element_id* (no DB writes).

        Args:
            ctx: Authenticated, tenant-scoped context.
            element_id: The ArchitectureElement (Subsystem) to decompose.
            max_breadth: Upper bound on children per level. ``None`` resolves
                the ``max_breadth`` config variable for this workspace.
            max_depth: Upper bound on levels. ``None`` resolves the
                ``max_depth`` config variable for this workspace.

        Returns:
            A :class:`DecompositionDraft` for review — nothing is persisted.

        Raises:
            DecompositionNotAvailableError: Workspace is minimal-rigor.
            NotFoundError: The element does not exist for this tenant.
            ValidationError: The element has no allocated anchor requirement.
        """
        from application.prompt_resolver import resolve_config_values

        self._set_tenant_context(ctx)

        element = (
            ArchitectureElement.objects.select_related("artifact")
            .filter(id=element_id)
            .first()
        )
        if element is None:
            raise NotFoundError(f"ArchitectureElement {element_id} not found")

        workspace_id = str(element.artifact.workspace_id)
        self._assert_preset_allows(workspace_id)

        anchor = self._resolve_anchor_requirement(element)
        if anchor is None:
            raise ValidationError(
                "The selected architecture element has no allocated requirement "
                "to derive from. Allocate a requirement to it before running "
                "architecture.decompose (the derived requirements need a parent "
                "to satisfy ARCH-003/TRACE-P5)."
            )

        # Explicit call parameter > workspace row > tenant row > factory
        # default (spec §3.3). A caller-supplied cap is still floored at 1 so a
        # zero or negative value cannot produce an empty draft. This resolved
        # value can still be arbitrarily large (an explicit override outranks
        # every stored value, by design) -- _complete_tree/_flatten_tree apply
        # the unconditional _ABSOLUTE_MAX_BREADTH/_ABSOLUTE_MAX_DEPTH ceiling
        # on top of it, so no caller can bypass the blast-radius bound.
        caps = resolve_config_values(
            ctx,
            workspace_id,
            overrides={"max_breadth": max_breadth, "max_depth": max_depth},
        )
        resolved_breadth = max(1, int(caps["max_breadth"]))
        resolved_depth = max(1, int(caps["max_depth"]))

        raw_tree, provider_name, degraded = self._complete_tree(
            ctx=ctx,
            workspace_id=workspace_id,
            element_title=element.title,
            max_breadth=resolved_breadth,
            max_depth=resolved_depth,
            artifact_id=str(element.artifact_id),
        )
        nodes = self._flatten_tree(
            raw_tree, max_breadth=resolved_breadth, max_depth=resolved_depth
        )
        if not nodes:
            raise ValidationError(
                "The LLM returned no decomposition nodes for this element."
            )

        return DecompositionDraft(
            workspace_id=workspace_id,
            root_element_id=str(element.id),
            parent_requirement_id=str(anchor.id),
            provider=provider_name,
            degraded=degraded,
            nodes=nodes,
        )

    # ------------------------------------------------------------------
    # Phase 2 — commit draft (one transaction, verified, rollback on failure)
    # ------------------------------------------------------------------

    def commit_draft(
        self, ctx: AuthContext, draft: DecompositionDraft
    ) -> CommitResult:
        """Persist *draft* atomically, verify it, and roll back on any failure.

        Args:
            ctx: Authenticated, tenant-scoped context (must have write role).
            draft: The reviewed draft (as returned by :meth:`generate_draft` and
                echoed back by the client).

        Returns:
            A :class:`CommitResult` describing what was created.

        Raises:
            DecompositionNotAvailableError: Workspace is minimal-rigor.
            PermissionDeniedError: Caller lacks write permission.
            NotFoundError: The root element or anchor requirement is gone.
            ValidationError: The draft is structurally invalid or exceeds the
                workspace's blast-radius caps (re-enforced on commit, H-151).
            DecompositionAuditError: The committed graph fails ARCH-003/TRACE-P4/P5
                (the transaction is rolled back — no orphans remain).
        """
        self._set_tenant_context(ctx)
        self._assert_write_permission(ctx)

        root_element = (
            ArchitectureElement.objects.select_related("artifact")
            .filter(id=draft.root_element_id)
            .first()
        )
        if root_element is None:
            raise NotFoundError(
                f"ArchitectureElement {draft.root_element_id} not found"
            )
        workspace_id = str(root_element.artifact.workspace_id)
        self._assert_preset_allows(workspace_id)

        anchor = (
            Requirement.objects.select_related("artifact")
            .filter(id=draft.parent_requirement_id)
            .first()
        )
        if anchor is None:
            raise NotFoundError(
                f"Anchor Requirement {draft.parent_requirement_id} not found"
            )
        if str(anchor.artifact.workspace_id) != workspace_id:
            raise ValidationError(
                "Anchor requirement and root element are in different workspaces."
            )

        # H-151: the draft is client state -- it went out through the REST/MCP
        # boundary and comes back verbatim, so it can have been edited or
        # synthesised between generate and commit. Re-enforce the blast-radius
        # caps here, against the workspace-resolved values (plus the absolute
        # ceiling), before anything is persisted.
        from application.prompt_resolver import resolve_config_values

        caps = resolve_config_values(ctx, workspace_id)
        self._assert_draft_within_caps(
            draft,
            max_breadth=min(
                max(1, int(caps["max_breadth"])), _ABSOLUTE_MAX_BREADTH
            ),
            max_depth=min(max(1, int(caps["max_depth"])), _ABSOLUTE_MAX_DEPTH),
        )

        result = CommitResult(root_element_id=str(root_element.id))
        # temp_id -> (architecture_element_id, requirement_id) for parent lookup.
        created: dict[str, tuple[UUID, UUID]] = {}
        # Issue #366: Requirement PK -> backing Artifact id. create_requirement's
        # ``parent_id`` addresses the *Artifact* tree (see
        # RequirementService.decompose, which passes ``parent_req.artifact_id``),
        # while _resolve_parents works in the Requirement PK space. Without this
        # translation the derived requirements were created with a NULL
        # Artifact.parent and artifact.get_tree reported an empty subtree.
        req_artifact_ids: dict[UUID, UUID] = {anchor.id: anchor.artifact_id}
        new_artifact_ids: set[str] = set()

        with TransactionContextManager():
            for node in draft.nodes:
                parent_element_id, parent_req_id = self._resolve_parents(
                    node, root_element, anchor, created
                )
                # The draft carries one generated rationale per node
                # (``DraftRequirement.rationale`` — the DTO has no separate
                # element-level rationale, see DraftNode). Issue #2011: the
                # derived Requirement's rationale goes into the real
                # ``Requirement.rationale`` column, which create_requirement
                # accepts directly; only the ArchitectureElement (no such
                # column) keeps it in custom_fields ("rationale", ISO 42010).
                rationale = node.requirement.rationale
                rationale_text = rationale if isinstance(rationale, str) else ""
                child_element = self._architecture.create_architecture_element(
                    workspace_id=UUID(workspace_id),
                    title=node.title,
                    ctx=ctx,
                    description=node.description,
                    element_type=node.element_type,
                    parent_id=parent_element_id,
                    custom_fields=_rationale_custom_fields(rationale),
                )
                child_req = self._requirements.create_requirement(
                    workspace_id=UUID(workspace_id),
                    title=node.requirement.title or node.title,
                    ctx=ctx,
                    description=node.requirement.description,
                    rationale=rationale_text,
                    parent_id=req_artifact_ids.get(parent_req_id),
                )
                req_artifact_ids[child_req.id] = child_req.artifact_id
                created[node.temp_id] = (child_element.id, child_req.id)
                result.created_element_ids.append(str(child_element.id))
                result.created_requirement_ids.append(str(child_req.id))
                # Match keys for the post-commit finding filter. Findings mix id
                # spaces: TRACE-P4 references ArchitectureElement PKs, ARCH-003
                # mixes an element PK with a Requirement artifact id, TRACE-P5
                # uses Requirement artifact ids. Register every id a finding
                # could name for a newly created node so none slips the filter.
                new_artifact_ids.add(str(child_element.id))
                new_artifact_ids.add(str(child_element.artifact_id))
                new_artifact_ids.add(str(child_req.id))
                new_artifact_ids.add(str(child_req.artifact_id))

                self._link_node(
                    ctx,
                    result,
                    child_req_id=child_req.id,
                    child_element_id=child_element.id,
                    parent_req_id=parent_req_id,
                )

            # --- post-commit-in-transaction verification (rollback on BLOCKER) ---
            self._verify_or_rollback(
                workspace_id=workspace_id,
                tenant_id=str(ctx.tenant_id),
                new_artifact_ids=new_artifact_ids,
            )
            result.verified_rules = sorted(_N1_VERIFICATION_RULES)

        return result

    @staticmethod
    def _assert_draft_within_caps(
        draft: DecompositionDraft, *, max_breadth: int, max_depth: int
    ) -> None:
        """Re-enforce the blast-radius caps on an echoed-back draft (H-151).

        :meth:`generate_draft` clamps the provider tree while flattening, but
        the draft is not server-persisted: the client sends it back and could
        have expanded, re-parented or duplicated nodes. This mirrors
        :meth:`_flatten_tree`'s semantics on the flat node list -- at most
        ``max_breadth`` children per parent, at most ``max_depth`` levels,
        parents before children, unique ``temp_id``s -- and raises
        :class:`ValidationError` before the commit transaction opens.

        Raises:
            ValidationError: The draft exceeds a cap or is structurally
                inconsistent (unknown/duplicate parents, cycles).
        """
        depth_by_temp_id: dict[str, int] = {}
        children_per_parent: dict[str | None, int] = {}
        for node in draft.nodes:
            if node.temp_id in depth_by_temp_id:
                raise ValidationError(
                    f"Draft node '{node.temp_id}' appears more than once."
                )
            if node.parent_temp_id is None:
                depth = 1
            else:
                parent_depth = depth_by_temp_id.get(node.parent_temp_id)
                if parent_depth is None:
                    raise ValidationError(
                        f"Draft node '{node.temp_id}' references unknown or "
                        f"out-of-order parent '{node.parent_temp_id}'."
                    )
                depth = parent_depth + 1
            if depth > max_depth:
                raise ValidationError(
                    f"Draft exceeds the maximum decomposition depth of "
                    f"{max_depth} level(s)."
                )
            depth_by_temp_id[node.temp_id] = depth
            children_per_parent[node.parent_temp_id] = (
                children_per_parent.get(node.parent_temp_id, 0) + 1
            )
            if children_per_parent[node.parent_temp_id] > max_breadth:
                raise ValidationError(
                    f"Draft exceeds the maximum decomposition breadth of "
                    f"{max_breadth} child element(s) per level."
                )

    # ------------------------------------------------------------------
    # Internal — linking
    # ------------------------------------------------------------------

    def _link_node(
        self,
        ctx: AuthContext,
        result: CommitResult,
        *,
        child_req_id: UUID,
        child_element_id: UUID,
        parent_req_id: UUID,
    ) -> None:
        """Emit the full internal link set for one committed node.

        Three links per node, mirroring the SE decomposition semantics:
          * ``allocated-to``  : child requirement -> child element
          * ``decomposes``    : parent requirement -> child requirement
          * ``derives-from``  : child requirement -> parent requirement
        The ``derives-from`` link is what makes the output pass TRACE-P5 (and,
        together with the allocation, ARCH-003) by construction.

        Deliberately **no** link is emitted for the parent-element ->
        child-element edge (issue #365). Architecture hierarchy is an FK tree
        (``ArchitectureElement.parent``, mirrored onto ``Artifact.parent`` so
        ``artifact.get_tree`` can walk it — issue #366), not a TraceLink:
        ``traceability.types.SE_LINK_SEMANTICS`` restricts ``derives-from`` to
        Requirement/StakeholderNeed endpoints, and
        ``CrossCuttingToolGroup._handle_change_impact`` walks the FK tree
        explicitly for exactly this reason. Emitting a redundant link here
        would add a *fourth* hierarchy representation instead of removing one.
        """
        alloc = self._trace.allocate(
            requirement_id=child_req_id,
            architecture_element_id=child_element_id,
            ctx=ctx,
        )
        self._record_link(result, alloc)

        decomposes = self._trace.create_trace_link(
            source_id=parent_req_id,
            target_id=child_req_id,
            link_type=LinkType.DECOMPOSES.value,
            ctx=ctx,
        )
        self._record_link(result, decomposes)

        derives = self._trace.create_trace_link(
            source_id=child_req_id,
            target_id=parent_req_id,
            link_type=LinkType.DERIVES_FROM.value,
            ctx=ctx,
        )
        self._record_link(result, derives)

    @staticmethod
    def _record_link(result: CommitResult, link: Any) -> None:
        link_id = getattr(link, "id", None)
        if link_id is not None:
            result.created_link_ids.append(str(link_id))

    @staticmethod
    def _resolve_parents(
        node: DraftNode,
        root_element: ArchitectureElement,
        anchor: Requirement,
        created: dict[str, tuple[UUID, UUID]],
    ) -> tuple[UUID, UUID]:
        """Return (parent_element_id, parent_requirement_id) for *node*.

        Top-level nodes (``parent_temp_id is None``) hang off the selected root
        element and derive from the anchor requirement. Deeper nodes reference a
        sibling node that must already have been created (pre-order guarantee).
        """
        if node.parent_temp_id is None:
            return root_element.id, anchor.id
        parent = created.get(node.parent_temp_id)
        if parent is None:
            raise ValidationError(
                f"Draft node '{node.temp_id}' references unknown or out-of-order "
                f"parent '{node.parent_temp_id}'."
            )
        return parent

    # ------------------------------------------------------------------
    # Internal — verification
    # ------------------------------------------------------------------

    def _verify_or_rollback(
        self, *, workspace_id: str, tenant_id: str, new_artifact_ids: set[str]
    ) -> None:
        """Run the RuleEngine and raise (→ rollback) on any relevant BLOCKER.

        Runs at the ``extended`` tier so ARCH-003/TRACE-P4/P5 are all active,
        then keeps only BLOCKER findings for those three rules that touch a
        newly created artifact — pre-existing, unrelated violations elsewhere in
        the workspace must not fail an otherwise-correct N1 commit.
        """
        engine_result = self._engine.run(
            tier=_VERIFICATION_TIER,
            workspace_id=workspace_id,
            tenant_id=tenant_id,
        )
        offending: list[Finding] = [
            f
            for f in engine_result.findings
            if f.rule_id in _N1_VERIFICATION_RULES
            and f.severity is Severity.BLOCKER
            and new_artifact_ids.intersection(f.artifact_ids)
        ]
        if offending:
            findings = [f.to_dict() for f in offending]
            rules = sorted({f.rule_id for f in offending})
            raise DecompositionAuditError(
                "The generated decomposition failed SE-Auditor verification "
                f"({', '.join(rules)}); the commit was rolled back and nothing "
                "was persisted.",
                findings=findings,
            )

    # ------------------------------------------------------------------
    # Internal — anchor + LLM plumbing
    # ------------------------------------------------------------------

    @staticmethod
    def _resolve_anchor_requirement(
        element: ArchitectureElement,
    ) -> Requirement | None:
        """Return the first Requirement allocated to *element*, or None.

        ``allocated-to`` links point Requirement (source) -> ArchitectureElement
        Artifact (target). The first (lowest-id) allocated requirement is chosen
        deterministically as the derivation anchor.
        """
        source_ids = list(
            TraceLink.objects.filter(
                target_id=element.artifact_id,
                link_type=LinkType.ALLOCATED_TO.value,
            ).values_list("source_id", flat=True)
        )
        if not source_ids:
            return None
        return (
            Requirement.objects.select_related("artifact")
            .filter(artifact_id__in=source_ids)
            .order_by("id")
            .first()
        )

    def _complete_tree(
        self,
        *,
        ctx: AuthContext,
        workspace_id: str,
        element_title: str,
        max_breadth: int,
        max_depth: int,
        artifact_id: str,
    ) -> tuple[list, str, bool]:
        """Call the LLM provider for a decomposition tree (graceful degradation).

        Returns ``(parsed_tree, provider_name, degraded)``. On any provider
        error it degrades to the credential-free deterministic mock so the
        draft flow never crashes (§4 Phase 4a: "mit mock ... kein Crash").

        The prompt body now comes from the ``architecture_decompose_tree``
        catalog slot and is rendered by the shared resolver, so a workspace
        can customise both the wording and the caps (spec §4). Note the
        deliberate switch away from ``str.format``: the body may legitimately
        contain JSON braces once an admin edits it, which ``.format`` would
        reject.

        Code review finding: this call bypassed REQ-106 (per-tenant daily LLM
        token budget) and the LlmAuditLog trail entirely -- it called
        provider.complete() directly with neither an is_over_daily_limit()
        check beforehand nor a LlmAuditLogger.log_llm_call()/
        record_token_usage() call after, unlike every other free-form LLM
        flow in this codebase (AiDerivationService._complete,
        BundleCompressionService._call_provider). Both are now applied here,
        mirroring those call sites' pattern exactly.

        Raises:
            LlmResponseError: The tenant's daily LLM token budget is already
                exceeded (checked before the real-provider call only -- the
                mock-fallback path is exempt, matching every other flow's
                graceful-degradation contract, ADR-02).
            DecompositionLlmTimeoutError: The provider call timed out after
                the resilience policy was exhausted (subclass of
                ``LlmResponseError``, issue #1165).
            DecompositionLlmUnavailableError: The provider was unreachable
                (transport failure / open circuit breaker; subclass of
                ``LlmResponseError``, issue #1165).
        """
        from django.conf import settings

        from application.prompt_resolver import resolve_and_render
        from llm_adapter.audit_logger import LlmAuditLogger
        from llm_adapter.providers import (
            LlmNotConfiguredError,
            LlmProviderUnknownError,
            MockLlmProvider,
            get_provider,
        )
        from llm_adapter.timeouts import resolve_timeout_seconds, warn_if_near_timeout
        from llm_adapter.token_tracking import is_over_daily_limit

        # Unconditional ceiling (see module docstring on _ABSOLUTE_MAX_BREADTH):
        # applied here too, not just in _flatten_tree, so the prompt/audit
        # context never advertises a cap larger than what will actually be
        # enforced once the tree comes back.
        max_breadth = min(max(1, int(max_breadth)), _ABSOLUTE_MAX_BREADTH)
        max_depth = min(max(1, int(max_depth)), _ABSOLUTE_MAX_DEPTH)

        prompt = resolve_and_render(
            ARCH_DECOMPOSE_PROMPT_SLOT,
            ctx,
            workspace_id,
            config_overrides={"max_breadth": max_breadth, "max_depth": max_depth},
            element_title=element_title,
            # R5/R7 Sprache (systemaudit 2026-09-02; S7/spec §7.6): the one
            # language source is ``application.ai_language``.
            append_language_directive=True,
        )
        context = {
            "element_title": element_title,
            "max_breadth": max_breadth,
            "max_depth": max_depth,
        }
        provider_name = getattr(settings, "LLM_PROVIDER", "mock")
        audit_logger = LlmAuditLogger()
        degraded = False
        try:
            provider = get_provider()
        except (LlmNotConfiguredError, LlmProviderUnknownError) as error:
            logger.warning(
                "architecture.decompose: provider %s unavailable, using mock. %s",
                provider_name,
                error,
            )
            provider = MockLlmProvider()
            provider_name = "mock"
            degraded = True

        if not degraded and is_over_daily_limit():
            audit_logger.log_llm_call(
                provider=provider_name,
                capability="arch_decompose_tree",
                artifact_id=artifact_id,
                token_usage=None,
                success=False,
                error="LLM_TOKEN_LIMIT_EXCEEDED",
            )
            raise LlmResponseError(
                "Daily LLM token limit exceeded for this tenant. "
                "Try again later or raise TENANT_TOKEN_LIMIT_PER_DAY."
            )

        timeout = resolve_timeout_seconds(_ARCH_DECOMPOSE_PURPOSE)
        # Issue #2333: measure the real latency for the audit entry and the
        # near-budget warning.
        started_at = time.monotonic()
        try:
            raw = provider.complete(
                prompt,
                purpose=_ARCH_DECOMPOSE_PURPOSE,
                context=context,
                timeout=timeout,
            )
        except Exception as error:
            if degraded:
                raise
            duration_ms = int((time.monotonic() - started_at) * 1000)
            logger.warning(
                "architecture.decompose: provider %s call failed (timeout=%ss): %s",
                provider_name,
                timeout,
                error,
                exc_info=True,
            )
            warn_if_near_timeout(
                logger,
                purpose=_ARCH_DECOMPOSE_PURPOSE,
                provider=provider_name,
                model=str(getattr(provider, "model_name", "") or ""),
                duration_ms=duration_ms,
                timeout_s=timeout,
            )
            self._handle_provider_failure(
                error,
                provider_name=provider_name,
                timeout=timeout,
                audit_logger=audit_logger,
                artifact_id=artifact_id,
                duration_ms=duration_ms,
            )

        duration_ms = int((time.monotonic() - started_at) * 1000)
        warn_if_near_timeout(
            logger,
            purpose=_ARCH_DECOMPOSE_PURPOSE,
            provider=provider_name,
            model=str(getattr(provider, "model_name", "") or ""),
            duration_ms=duration_ms,
            timeout_s=timeout,
        )
        if not degraded:
            self._record_successful_call(
                audit_logger,
                provider_name=provider_name,
                artifact_id=artifact_id,
                prompt=prompt,
                raw=raw,
                duration_ms=duration_ms,
                timeout_s=timeout,
            )
        return self._parse_tree(raw), provider_name, degraded

    @staticmethod
    def _record_successful_call(
        audit_logger: Any,
        *,
        provider_name: str,
        artifact_id: str,
        prompt: str,
        raw: str,
        duration_ms: int | None = None,
        timeout_s: float | None = None,
    ) -> None:
        """Audit a successful provider call and charge the tenant's budget.

        SA-26: both sides are estimated client-side (see
        ``approximate_token_count``) like every other free-form path — an
        input_tokens=0 hardcode left the daily budget (REQ-106) blind to
        this call's real spend. Issue #2333 adds the measured
        *duration_ms* and the *timeout_s* it ran under to the audit entry.
        """
        from llm_adapter.token_tracking import (
            approximate_token_count,
            record_token_usage,
        )

        audit_logger.log_llm_call(
            provider=provider_name,
            capability="arch_decompose_tree",
            artifact_id=artifact_id,
            token_usage=None,
            success=True,
            error=None,
            duration_ms=duration_ms,
            timeout_s=timeout_s,
        )
        record_token_usage(
            provider=provider_name,
            capability="arch_decompose_tree",
            input_tokens=approximate_token_count(prompt),
            output_tokens=approximate_token_count(raw),
        )

    @staticmethod
    def _handle_provider_failure(
        error: Exception,
        *,
        provider_name: str,
        timeout: float,
        audit_logger: Any,
        artifact_id: str,
        duration_ms: int | None = None,
    ) -> NoReturn:
        """Audit a failed provider call and re-raise it as a typed error.

        Issue #1165: the transport failure is translated into an
        application-level typed error so the REST layer can answer a
        deterministic 503/504 instead of the generic 500. The raw provider
        text stays in the log (CWE-209); the caller-facing wording is
        provided by the REST i18n registry keyed on ``error_code``. A reason
        text that marks the failure as a timeout yields
        :class:`DecompositionLlmTimeoutError`, every other failure yields
        :class:`DecompositionLlmUnavailableError`. Issue #2333 records the
        measured *duration_ms* and the *timeout* on the audit entry.
        """
        audit_logger.log_llm_call(
            provider=provider_name,
            capability="arch_decompose_tree",
            artifact_id=artifact_id,
            token_usage=None,
            success=False,
            error=str(error),
            duration_ms=duration_ms,
            timeout_s=timeout,
        )
        if _is_timeout_failure(error):
            raise DecompositionLlmTimeoutError(
                f"The LLM provider '{provider_name}' did not answer the "
                f"architecture.decompose request within {timeout:.0f}s. "
                "Please retry later."
            ) from error
        raise DecompositionLlmUnavailableError(
            f"The LLM provider '{provider_name}' is temporarily "
            "unavailable. Please retry later."
        ) from error

    @staticmethod
    def _parse_tree(raw: str) -> list:
        """Parse the provider completion into a JSON list (issue #1240).

        Delegates to the shared
        :func:`~application.ai_derivation_service.extract_json_payload`
        extractor, which tolerates the mock-fallback marker, Markdown fences
        (bare or json-tagged) and leading/trailing prose around the JSON
        array. A genuinely unusable answer is re-raised as
        :class:`ValidationError` (this flow's typed "not usable" error).

        Raises:
            ValidationError: The completion carried no valid JSON array.
        """
        from application.ai_derivation_service import (
            LlmResponseError,
            extract_json_payload,
        )

        try:
            parsed = extract_json_payload(raw)
        except LlmResponseError as exc:
            raise ValidationError(
                "The LLM decomposition response was not valid JSON."
            ) from exc
        if not isinstance(parsed, list):
            raise ValidationError(
                "The LLM decomposition response was not a JSON array."
            )
        return parsed

    def _flatten_tree(
        self, raw_tree: list, *, max_breadth: int, max_depth: int
    ) -> list[DraftNode]:
        """Flatten a nested provider tree into a pre-order :class:`DraftNode` list.

        Assigns stable ``temp_id``s (``n1``, ``n1.1`` …) and wires
        ``parent_temp_id`` so :meth:`commit_draft` can process parents before
        children in a single pass.

        Also enforces the resolved caps as a hard safety net (§3.1
        blast-radius concern): the prompt merely *asks* the model for at most
        ``max_breadth`` children over at most ``max_depth`` levels, so a model
        that ignores the instruction is clamped here rather than allowed to
        expand the commit transaction without bound.

        ``max_breadth``/``max_depth`` are additionally clamped to
        ``_ABSOLUTE_MAX_BREADTH``/``_ABSOLUTE_MAX_DEPTH`` here, unconditionally
        -- these two parameters may already carry an explicit caller override
        (resolve_config_values' precedence puts it above every stored value),
        so without this second clamp a caller could request an arbitrarily
        large tree despite the admin-configured ``max_breadth``/``max_depth``.
        """
        max_breadth = min(max(1, int(max_breadth)), _ABSOLUTE_MAX_BREADTH)
        max_depth = min(max(1, int(max_depth)), _ABSOLUTE_MAX_DEPTH)
        nodes: list[DraftNode] = []

        def _walk(items: list, parent_temp_id: str | None, prefix: str, level: int) -> None:
            kept = 0
            for item in items:
                if kept >= max_breadth:
                    break
                if not isinstance(item, dict):
                    continue
                title = str(item.get("title", "")).strip()
                if not title:
                    continue
                kept += 1
                temp_id = f"{prefix}{kept}"
                nodes.append(
                    DraftNode(
                        temp_id=temp_id,
                        parent_temp_id=parent_temp_id,
                        title=title,
                        description=str(item.get("description", "")),
                        element_type=str(item.get("element_type") or "component"),
                        requirement=DraftRequirement.from_dict(
                            item.get("requirement") or {}
                        ),
                    )
                )
                children = item.get("children")
                if level < max_depth and isinstance(children, list) and children:
                    _walk(children, temp_id, f"{temp_id}.", level + 1)

        _walk(raw_tree, None, "n", 1)
        return nodes


__all__ = [
    "ARCH_DECOMPOSE_PROMPT_SLOT",
    "ARCH_DECOMPOSE_PROMPT_TEMPLATE",
    "ArchitectureDecomposeService",
    "CommitResult",
    "DecompositionAuditError",
    "DecompositionDraft",
    "DecompositionLlmError",
    "DecompositionLlmTimeoutError",
    "DecompositionLlmUnavailableError",
    "DecompositionNotAvailableError",
    "DraftNode",
    "DraftRequirement",
]
