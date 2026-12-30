"""
MCP Tool Group for AI-backed derivation flows (REQ-L2-AI-001, REQ-L2-AI-002,
REQ-L2-AI-003).

Exposes the three Draft/Accept derivation flows as MCP tools. Every tool
supports two modes (Phase 3, REQ-L2-AI-003):

  mode="preview" (default) — returns *drafts only*, nothing is persisted.
      This is the original, unchanged behaviour of all three tools, now
      honestly marked on the wire: every preview response carries
      ``"ephemeral": true`` (#1358) so an agent can never mistake the
      drafts for persisted data.
  mode="write"   — the canonical persistence path. Persists the draft(s) via
      the existing application services, creates the corresponding
      TraceLink(s) back to the source entity, and (with ``policy="auto"``)
      best-effort auto-advances the new entity through its workflow. The
      response is the persistence receipt (``written``, plus ``failed`` for
      individually rejected drafts) and never carries ``ephemeral``.

Tools:
  ai_derivation.derive_requirements_from_need(need_id, n=3, mode, policy)
      StakeholderNeed -> proposed system requirement drafts (write: creates
      one Requirement + "derives-from" TraceLink per draft).
  ai_derivation.suggest_architecture_for_requirement(requirement_id, mode, policy)
      Requirement -> suggested *existing* architecture element ids
      (unassigned reqs only; write: allocates the requirement to the
      top-ranked suggested element via an "allocated-to" TraceLink — only
      one allocation per requirement is possible, see TraceLinkService.allocate;
      no new ArchitectureElement is ever created by this tool, preview or
      write).
  ai_derivation.decompose_requirement_next_level(requirement_id, mode, policy)
      Requirement -> next-level requirement drafts (allocated reqs only;
      write: creates one child Requirement + "derives-from" TraceLink per
      draft).
  ai_derivation.derive_risks_from_architecture(architecture_element_id, mode, policy)
      ArchitectureElement -> proposed risk drafts (write: creates one Risk +
      "mitigates" TraceLink per draft, Risk -> ArchitectureElement — the
      catalog's "mitigates" direction, a semantic successor of the retired
      legacy key, not a rename: see
      link_types.builtin.BUILTIN_LINK_TYPES["mitigates"]).
  ai_derivation.derive_glossary_from_workspace(workspace_id, mode, policy)
      Workspace -> proposed glossary term drafts (write: creates one
      GlossaryTerm per draft; creates NO TraceLink — a bare Workspace id is
      not a resolvable TraceLinkService source and GlossaryTerm has no
      backing Artifact either, see
      ``AiDerivationService._write_glossary_term_draft``'s docstring).
  ai_derivation.derive_adr_from_decision(workspace_id, decision_description, mode, policy)
      Free-text Decision -> proposed ADR draft (write: creates one Adr;
      creates NO TraceLink — unlike the Glossary pair, this is not because
      ``Adr`` can't be a trace-link endpoint (it can — it has a real backing
      Artifact), but because there is no source *entity* at all to link
      from: ``decision_description`` is raw free text, not an existing
      artifact id, see ``AiDerivationService._write_adr_draft``'s
      docstring).

The default LLM provider is ``mock`` (credential-free, deterministic), so the
tools work without external configuration (REQ-L2-AI-002).

REQ-L2-MC-007: because ``mode="write"`` makes all four tools capable of
mutation, all four are registered in ``mcp_server.tool_registry``'s
``_WRITE_TOOL_PREFIXES``. That RBAC gate is name-based (not mode-aware), so
this is a deliberate, new restriction: as of Phase 3, a Viewer can no longer
call any of these four tools at all — including ``mode="preview"``. Before
Phase 3 a Viewer could preview drafts; that capability is now Editor+ only.

Naming decision (Phase 3, Task 3) — ``derive_risks_from_architecture`` lives
under the ``ai_derivation`` prefix, NOT ``risk`` (the design spec's suggested
name is ``risk.derive_from_architecture``): ``ToolGroupRouter`` routes a
prefix to exactly ONE registered tool-group instance, and the ``"risk"``
prefix is already owned by a single ``GenericCrudToolGroup("risk",
RiskService)`` instance (generic CRUD shared verbatim by 5 entities: Risk,
Issue, Adr, ChangeRequest, StakeholderNeed). Adding a "derive" concept to
that shared class would be invasive (touches all 5 entities' tool surface
for a capability only Risk needs), whereas ``test.derive_from_requirement``
could live on the ``test`` prefix precisely because ``McpTestToolGroup`` is
already a bespoke, non-generic class. Keeping the tool on ``ai_derivation``
(deviating from the spec's suggested name) is the lower-risk choice; the
CRUD-group-injection alternative can be revisited later if a second generic
entity needs a derive tool.
"""
from typing import Any
from uuid import UUID

from application.ai_derivation_service import (
    AiDerivationService,
    LlmResponseError,
    draft_failure,
)
from application.base import NotFoundError, PermissionDeniedError, ValidationError
from application.requirement_service import RequirementService
from application.risk_service import RiskService
from auth_tenancy.context import AuthContext
from mcp_server.tools.base import (
    BaseToolGroup,
    ParameterError,
    ToolResult,
    mcp_audit_handoff,
    require_uuid,
    validation_error,
    write_mcp_audit,
)
from traceability.types import LinkType

_VALID_MODES = ("preview", "write")
_VALID_POLICIES = ("manual", "auto")

#: The per-draft keys the two accept tools (and REST's accept routes) declare.
#: ``acceptance_criteria`` and ``verification_method`` are the additive REQ-217
#: fields a preview returns, so a client may round-trip them.
_ACCEPTED_DRAFT_KEYS = frozenset(
    {
        "title",
        "description",
        "rationale",
        "acceptance_criteria",
        "verification_method",
    }
)

#: ``drafts`` input-schema property shared by ``needs.accept_derived_requirements``
#: and ``requirement.accept_decomposition``. Both REST routes take the same body
#: shape (#1095 / #1368), so the schema is declared once.
ACCEPTED_DRAFTS_SCHEMA_PROPERTY: dict[str, Any] = {
    "type": "array",
    "minItems": 1,
    "description": (
        "The accepted drafts exactly as the preview returned them — a non-empty "
        "list. Unknown keys inside an entry are rejected, like the REST route "
        "(#851)."
    ),
    "items": {
        "type": "object",
        "properties": {
            "title": {"type": "string", "description": "Draft title (required)."},
            "description": {"type": "string", "description": "Draft description."},
            "rationale": {"type": "string", "description": "Draft rationale."},
            "acceptance_criteria": {
                "type": "array",
                "description": "Structured acceptance criteria (optional).",
                "items": {
                    "type": "object",
                    "properties": {"text": {"type": "string"}},
                    "required": ["text"],
                },
            },
            "verification_method": {
                "type": "string",
                "enum": ["Test", "Review", "Analysis", "Inspection", "Demonstration"],
                "description": "Verification method (optional).",
            },
        },
        "required": ["title"],
    },
}


def accepted_drafts(params: dict[str, Any]) -> list[dict[str, Any]]:
    """Return the validated ``drafts`` list of an accept call.

    Mirrors the transport half of REST's accept routes (#1095/#851): a
    non-empty list of objects, each carrying only declared keys. The value
    checks the service can make better (non-empty title, the batch cap, string
    types) stay in :class:`AiDerivationService`.

    Raises:
        ParameterError: The payload is not a non-empty list of objects, or an
            entry carries a key the accept contract does not declare.
    """
    drafts = params.get("drafts")
    if not isinstance(drafts, list) or not drafts:
        raise ParameterError("'drafts' must be a non-empty list of accepted drafts.")
    for index, entry in enumerate(drafts):
        if not isinstance(entry, dict):
            raise ParameterError(f"drafts[{index}] must be an object.")
        unknown = sorted(set(entry) - _ACCEPTED_DRAFT_KEYS)
        if unknown:
            raise ParameterError(
                f"drafts[{index}] carries undeclared key(s) {unknown}; accepted: "
                f"{sorted(_ACCEPTED_DRAFT_KEYS)}."
            )
    return drafts


def write_accepted_draft_audits(
    *,
    result: dict[str, Any],
    auth_context: AuthContext,
    api_key: str,
    tool_name: str,
    details: dict[str, Any],
) -> None:
    """Write one ``create`` audit entry per persisted draft (#626 convention).

    The accept service creates a Requirement (and its ``derives-from`` link) per
    drafted entry, so the audit question "who created this requirement" must be
    answerable for each one. Reusing ``create`` — the op the REST pendant's
    service call writes — keeps one query answering it across both transports,
    exactly like the other AI-derivation writes (#626).
    """
    for created in result.get("created", []):
        write_mcp_audit(
            ctx=auth_context,
            operation="create",
            entity_type="Requirement",
            entity_id=UUID(str(created["id"])),
            tool_name=tool_name,
            api_key=api_key,
            details={**details, "trace_link_id": created.get("trace_link_id")},
        )


def _parse_mode_policy(params: dict[str, Any]) -> tuple[str, str]:
    """Return the validated ``(mode, policy)`` pair from *params*.

    Raises:
        ParameterError: Either value is not one of the accepted enums.
    """
    mode = params.get("mode", "preview")
    policy = params.get("policy", "manual")
    if mode not in _VALID_MODES:
        raise ParameterError(
            f"'mode' must be one of {_VALID_MODES}, got '{mode}'."
        )
    if policy not in _VALID_POLICIES:
        raise ParameterError(
            f"'policy' must be one of {_VALID_POLICIES}, got '{policy}'."
        )
    return mode, policy


def _derived_requirement_rationale(draft: dict[str, Any]) -> str:
    """Return the draft's generated rationale for the real Requirement column.

    ``Requirement.rationale`` is a first-class column (issue #871/#583,
    IEEE 29148 §5.2.6) that ``RequirementService.create_requirement`` accepts
    directly. Older code routed this value through
    ``Artifact.custom_fields["rationale"]`` under the mistaken belief that a
    top-level ``rationale`` was rejected by design (#915/#916) — it is not,
    and the value ended up invisible to every consumer of the real column
    (issue #2011).

    A draft without a rationale yields ``""``, the same value every create
    call without one produces. ``description`` is already a core column, and
    ``suggested_parent_id`` / ``suggested_arch_element_id`` are derivation
    hints, not persisted attributes.
    """
    rationale = draft.get("rationale")
    return rationale if isinstance(rationale, str) else ""


def _llm_error_result(exc: LlmResponseError) -> ToolResult:
    """Map a derivation LLM failure to its cause-specific error code (#1416).

    ``LlmResponseError`` and its subclasses carry the stable ``error_code``
    classified at the service seam: ``LLM_TIMEOUT`` (provider timeout),
    ``LLM_UNAVAILABLE`` (transport failure / open circuit),
    ``LLM_TOKEN_LIMIT_EXCEEDED`` (REQ-106 daily budget) and
    ``LLM_OUTPUT_INVALID`` (the provider answered unusably). Before #1416 all
    of them collapsed into ``INTERNAL_ERROR``, so an agent could neither
    distinguish a retry-able provider outage from an unusable answer nor back
    off correctly. The message is forwarded verbatim, exactly as the previous
    ``INTERNAL_ERROR`` branch did.
    """
    return ToolResult.error(exc.error_code, str(exc))


def derive_requirements_from_need(
    *,
    service: AiDerivationService,
    requirement_service: RequirementService,
    params: dict[str, Any],
    auth_context: AuthContext,
    api_key: str,
) -> ToolResult:
    """Shared StakeholderNeed -> Requirement-drafts implementation.

    Extracted as a module-level function (fix #112) so
    ``mcp_server.tools.needs.StakeholderNeedsToolGroup`` can reuse the exact
    same context-building, persistence and mode/policy semantics as
    ``ai_derivation.derive_requirements_from_need`` instead of maintaining a
    second, divergent implementation (the old ``needs.derive_requirements``
    sent the LLM only the need's UUID, persisted nothing, and promised a
    task-status polling endpoint that was never exposed).
    """
    need_id = require_uuid(params, "need_id")
    n_raw = params.get("n")
    try:
        # None means "use the workspace's max_requirements_per_need" config
        # variable; an explicit value overrides it for this call only.
        n = int(n_raw) if n_raw is not None else None
    except (TypeError, ValueError):
        return ToolResult.error("VALIDATION_ERROR", "'n' must be an integer.")
    mode, policy = _parse_mode_policy(params)

    try:
        preview = service.derive_requirements_from_need(auth_context, need_id, n=n)
    except NotFoundError as exc:
        return ToolResult.error("NOT_FOUND", str(exc))
    except ValidationError as exc:
        return validation_error(exc)
    except LlmResponseError as exc:
        return _llm_error_result(exc)

    if mode == "preview":
        return ToolResult.ok(preview)

    try:
        need = service._get_stakeholder_need(need_id)
    except NotFoundError as exc:
        return ToolResult.error("NOT_FOUND", str(exc))
    workspace_id = need.artifact.workspace_id

    # Issue #1089: resolve the proposal authoring context ONCE for the whole
    # loop and hand ``create_context`` to every create call, so each derived
    # Requirement is born in the "proposed" state with a proposal history entry
    # naming the derivation. Previously the state depended on the *caller's*
    # principal: an API-key caller got "proposed" for free, and a human
    # pressing the same button in the UI got "draft" — an AI-authored artefact
    # nobody could review.
    authoring = service.proposal_authoring(
        auth_context, item_type="Requirement", workspace_id=workspace_id
    )

    # Each draft is written in its own atomic transaction
    # (AiDerivationService._write_derived_entity is wrapped in
    # @atomic_transaction): a failure on one draft (e.g. an invalid
    # trace-link semantics violation) only rolls back that one draft and
    # must not discard the drafts already written in this loop. Failures
    # are collected instead of raised so the caller can see exactly
    # which drafts succeeded and which failed (REQ-L3-PL003-002).
    written: list[dict[str, Any]] = []
    failed: list[dict[str, Any]] = []
    for draft in preview["drafts"]:
        # S1 (REQ-217): create the requirement AND persist its structured
        # acceptance criteria inside the one savepoint _write_derived_entity
        # opens, so a failing criteria write rolls this draft back only.
        def _create(d=draft):
            created_requirement = requirement_service.create_requirement(
                workspace_id=workspace_id,
                title=d["title"],
                ctx=authoring.create_context,
                description=d["description"],
                # #2011: the INCOSE rationale goes into the real
                # Requirement.rationale column, not custom_fields —
                # create_requirement accepts it directly. See
                # _derived_requirement_rationale.
                rationale=_derived_requirement_rationale(d),
                verification_method=d.get("verification_method"),
            )
            if d.get("acceptance_criteria"):
                requirement_service.set_acceptance_criteria(
                    created_requirement.id,
                    ctx=authoring.create_context,
                    criteria=d["acceptance_criteria"],
                )
            return created_requirement

        try:
            result = service._write_derived_entity(
                ctx=auth_context,
                workspace_id=workspace_id,
                item_type="Requirement",
                create_fn=_create,
                # TraceLinkService._resolve_artifact_id only resolves
                # Artifact/Requirement/ArchitectureElement/Adr ids — not
                # StakeholderNeed ids — so the link must be sourced from
                # the need's *artifact* id, not its own PK.
                source_entity_id=need.artifact_id,
                source_item_type="StakeholderNeed",
                link_type=LinkType.DERIVES_FROM.value,
                policy=policy,
                # issue #341: 'derives-from' points child -> parent
                # (SE_LINK_SEMANTICS allows Requirement -> StakeholderNeed,
                # not the reverse). Without this the link was built as
                # Need --derives-from--> Requirement, which se_mode
                # workspaces reject, rolling back every single draft.
                new_entity_is_link_source=True,
            )
        except (ValidationError, NotFoundError) as exc:
            failed.append(draft_failure(draft, exc))
            continue
        written.append(result)
        write_mcp_audit(
            ctx=auth_context,
            # #626: this tool creates exactly one new entity per audit call -- reuse "create", the REST pendant.
            operation="create",
            entity_type="Requirement",
            entity_id=UUID(result["id"]),
            tool_name="ai_derivation.derive_requirements_from_need",
            api_key=api_key,
            details={"source_need_id": str(need_id), "policy": policy},
        )
    # Systemaudit 2026-08-27 item 11: mode="preview" forwards the service's
    # dict verbatim (so its `is_mock_fallback` reaches the client for free),
    # but this write-mode response is a fixed literal that would silently
    # drop the flag — and knowing that what was just *persisted* came from
    # the mock fallback rather than a real provider matters more, not less,
    # than knowing it about a throwaway draft. `.get` with a default keeps
    # this tolerant of a service double that returns only `drafts`.
    response: dict[str, Any] = {
        "written": written,
        "is_mock_fallback": bool(preview.get("is_mock_fallback", False)),
        # Issue #1089: the workspace's proposal capability, reported once for
        # the whole run. When `supported` is false every row above carries the
        # same per-item `proposal.reason`, and this summarises it — an agent
        # must never read a successful write as "the human will see these as
        # proposals" when the workspace cannot express that.
        "proposal": {
            "state": authoring.state,
            "is_proposal": authoring.supported,
            "supported": authoring.supported,
            "proposed_by": authoring.label if authoring.supported else "",
            "label": authoring.label,
            "reason": authoring.reason,
        },
    }
    if failed:
        response["failed"] = failed
    return ToolResult.ok(response)


_MODE_POLICY_SCHEMA_PROPERTIES: dict[str, Any] = {
    "mode": {
        "type": "string",
        "enum": list(_VALID_MODES),
        "description": (
            "'preview' (default) returns drafts only and marks the response "
            "`ephemeral: true` (#1358) — nothing is persisted. 'write' is the "
            "canonical persistence path: it persists the drafts (seeded as "
            "'proposed' where the workspace's workflow supports it) and "
            "creates the corresponding trace link(s)."
        ),
    },
    "policy": {
        "type": "string",
        "enum": list(_VALID_POLICIES),
        "description": (
            "Only relevant for mode='write'. 'manual' (default) leaves new "
            "entities in their initial draft state; 'auto' best-effort "
            "auto-advances them through their workflow."
        ),
    },
}


class AiDerivationToolGroup(BaseToolGroup):
    """AI derivation tool group (REQ-L2-AI-002, write mode REQ-L2-AI-003)."""

    _TOOL_MAP = {
        "ai_derivation.derive_requirements_from_need": "_handle_derive_requirements",
        "ai_derivation.suggest_architecture_for_requirement": "_handle_suggest_architecture",
        "ai_derivation.decompose_requirement_next_level": "_handle_decompose_next_level",
        "ai_derivation.derive_risks_from_architecture": "_handle_derive_risks_from_architecture",
        "ai_derivation.derive_glossary_from_workspace": "_handle_derive_glossary_from_workspace",
        "ai_derivation.derive_adr_from_decision": "_handle_derive_adr_from_decision",
    }

    _TOOL_SCHEMAS = [
        {
            "name": "ai_derivation.derive_requirements_from_need",
            "description": (
                "Propose system requirement drafts for a stakeholder need. "
                "mode='preview' (default) returns drafts only — the response "
                "is marked `ephemeral: true` and persists nothing; "
                "mode='write' (canonical persistence path) persists each "
                "draft as a Requirement and links it back to "
                "the need via a 'derives-from' trace link "
                "(new Requirement -> Need)."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "need_id": {
                        "type": "string",
                        "description": "UUID of the stakeholder need.",
                    },
                    "n": {
                        "type": "integer",
                        "description": (
                            "Optional upper bound on requirement drafts. Omit to "
                            "use the workspace's configured "
                            "max_requirements_per_need (default 3)."
                        ),
                    },
                    **_MODE_POLICY_SCHEMA_PROPERTIES,
                },
                "required": ["need_id"],
            },
        },
        {
            "name": "ai_derivation.suggest_architecture_for_requirement",
            "description": (
                "Suggest existing architecture elements that could satisfy "
                "an unassigned requirement. mode='preview' (default) returns "
                "element ids only — marked `ephemeral: true`, persists "
                "nothing; mode='write' (canonical persistence path) "
                "allocates the requirement to "
                "the top-ranked suggested element via an 'allocated-to' trace "
                "link (only one allocation per requirement is possible; no "
                "new ArchitectureElement is ever created by this tool)."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "requirement_id": {
                        "type": "string",
                        "description": "UUID of the requirement.",
                    },
                    **_MODE_POLICY_SCHEMA_PROPERTIES,
                },
                "required": ["requirement_id"],
            },
        },
        {
            "name": "ai_derivation.decompose_requirement_next_level",
            "description": (
                "Propose next-level requirement drafts for a requirement that is "
                "allocated to at least one architecture element. mode='preview' "
                "(default) returns drafts only — marked `ephemeral: true`, "
                "persists nothing; mode='write' (canonical persistence path) "
                "persists each draft "
                "as a child Requirement and links it back to the parent via a "
                "'derives-from' trace link (child -> parent)."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "requirement_id": {
                        "type": "string",
                        "description": "UUID of the requirement to decompose.",
                    },
                    **_MODE_POLICY_SCHEMA_PROPERTIES,
                },
                "required": ["requirement_id"],
            },
        },
        {
            "name": "ai_derivation.derive_risks_from_architecture",
            "description": (
                "Propose risk drafts for an architecture element. "
                "mode='preview' (default) returns drafts only — marked "
                "`ephemeral: true`, persists nothing; mode='write' (canonical "
                "persistence path) persists each draft as a Risk and links it "
                "back to the architecture element via a 'mitigates' trace link. "
                "REST parity: POST /api/v1/architecture/{id}/derive-risks/."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "architecture_element_id": {
                        "type": "string",
                        "description": "UUID of the architecture element.",
                    },
                    **_MODE_POLICY_SCHEMA_PROPERTIES,
                },
                "required": ["architecture_element_id"],
            },
        },
        {
            "name": "ai_derivation.derive_glossary_from_workspace",
            "description": (
                "Propose glossary term drafts extracted from a workspace's "
                "requirements and architecture elements. mode='preview' "
                "(default) returns drafts only — marked `ephemeral: true`, "
                "persists nothing; mode='write' (canonical persistence path) "
                "persists each draft as a GlossaryTerm. No trace link is "
                "created (a Workspace id cannot be a trace-link source and "
                "GlossaryTerm has no backing Artifact). "
                "REST parity: POST /api/v1/glossary/derive/."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "workspace_id": {
                        "type": "string",
                        "description": "UUID of the workspace to scan.",
                    },
                    **_MODE_POLICY_SCHEMA_PROPERTIES,
                },
                "required": ["workspace_id"],
            },
        },
        {
            "name": "ai_derivation.derive_adr_from_decision",
            "description": (
                "Structure a free-text decision description into an ADR "
                "draft (title, description, context, consequences). "
                "mode='preview' (default) returns the draft only — marked "
                "`ephemeral: true`, persists nothing; "
                "mode='write' (canonical persistence path) persists it as an "
                "Adr. No trace link is "
                "created (the input is raw free text, not an existing "
                "artifact id — there is no source entity to link from). "
                "REST parity: POST /api/v1/adrs/derive-from-decision/."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "workspace_id": {
                        "type": "string",
                        "description": (
                            "UUID of the workspace the resulting ADR would "
                            "belong to."
                        ),
                    },
                    "decision_description": {
                        "type": "string",
                        "description": "Free-text description of the decision.",
                    },
                    **_MODE_POLICY_SCHEMA_PROPERTIES,
                },
                "required": ["workspace_id", "decision_description"],
            },
        },
    ]

    def __init__(
        self,
        service: AiDerivationService | None = None,
        requirement_service: RequirementService | None = None,
        risk_service: RiskService | None = None,
    ) -> None:
        self._service = service or AiDerivationService()
        self._requirement_service = requirement_service or RequirementService()
        # Retained for API compatibility (callers/tests may inject one): the
        # risk write path moved into AiDerivationService.persist_risk_drafts
        # in W12a (#1358), where the RiskService is constructed per call like
        # every other write helper.
        self._risk_service = risk_service or RiskService()

    def _handle_derive_requirements(
        self, *, params: dict[str, Any], auth_context: AuthContext, api_key: str
    ) -> ToolResult:
        return derive_requirements_from_need(
            service=self._service,
            requirement_service=self._requirement_service,
            params=params,
            auth_context=auth_context,
            api_key=api_key,
        )

    def _handle_suggest_architecture(
        self, *, params: dict[str, Any], auth_context: AuthContext, api_key: str
    ) -> ToolResult:
        requirement_id = require_uuid(params, "requirement_id")
        mode, policy = _parse_mode_policy(params)

        try:
            preview = self._service.suggest_architecture_for_requirement(
                auth_context, requirement_id
            )
        except NotFoundError as exc:
            return ToolResult.error("NOT_FOUND", str(exc))
        except ValidationError as exc:
            return validation_error(exc)
        except LlmResponseError as exc:
            return _llm_error_result(exc)

        if mode == "preview":
            return ToolResult.ok(preview)

        # Write mode here means something different from the other two
        # tools: suggest_architecture_for_requirement only ever suggests
        # *existing* ArchitectureElement ids (it never drafts new elements),
        # so "persisting the draft" cannot mean "create a new entity" — there
        # is nothing for policy="auto" to auto-approve, so `policy` is
        # accepted for schema symmetry with the other two tools but has no
        # effect on this tool's write path.
        #
        # TraceLinkService.allocate() enforces exactly one "allocated-to"
        # link per requirement (it deletes any prior allocation before
        # creating the new one — REQ-L1-042), so — unlike the other two
        # tools, whose preview is a *list* every entry of which gets
        # persisted — only the top-ranked suggestion is allocated here.
        # Looping allocate() over every suggested id would silently discard
        # all but the last one, which is not a "write everything the preview
        # returned" semantic worth pretending to support.
        # See derive_requirements_from_need above (Systemaudit item 11) for
        # why the write-mode literal carries the flag too.
        is_mock_fallback = bool(preview.get("is_mock_fallback", False))
        suggested_ids = preview["suggested_arch_element_ids"]
        if not suggested_ids:
            return ToolResult.ok(
                {"written": [], "is_mock_fallback": is_mock_fallback}
            )

        from application.trace_link_service import TraceLinkService

        top_choice = suggested_ids[0]
        # Codeberg #313: suppress allocate()'s single internal _audit() call
        # (via create_trace_link, same TraceLink) — write_mcp_audit below is
        # the sole entry.
        try:
            top_choice_uuid = UUID(str(top_choice))
        except (ValueError, AttributeError, TypeError):
            return ToolResult.error(
                "VALIDATION_ERROR",
                "Suggested architecture element id is invalid.",
            )
        try:
            with mcp_audit_handoff():
                link = TraceLinkService().allocate(
                    requirement_id=requirement_id,
                    architecture_element_id=top_choice_uuid,
                    ctx=auth_context,
                )
        except NotFoundError as exc:
            return ToolResult.error("NOT_FOUND", str(exc))
        except ValidationError as exc:
            return validation_error(exc)
        except PermissionDeniedError as exc:
            return ToolResult.error("PERMISSION_DENIED", str(exc))
        write_mcp_audit(
            ctx=auth_context,
            # #626: this tool creates exactly one new entity per audit call -- reuse "create", the REST pendant.
            operation="create",
            entity_type="TraceLink",
            entity_id=link.id,
            tool_name="ai_derivation.suggest_architecture_for_requirement",
            api_key=api_key,
            details={
                "requirement_id": str(requirement_id),
                "arch_element_id": top_choice,
            },
        )
        return ToolResult.ok(
            {
                "written": [
                    {"target_id": top_choice, "trace_link_id": str(link.id)}
                ],
                "is_mock_fallback": is_mock_fallback,
            }
        )

    def _handle_decompose_next_level(
        self, *, params: dict[str, Any], auth_context: AuthContext, api_key: str
    ) -> ToolResult:
        requirement_id = require_uuid(params, "requirement_id")
        mode, policy = _parse_mode_policy(params)

        try:
            preview = self._service.decompose_requirement_next_level(
                auth_context, requirement_id
            )
        except NotFoundError as exc:
            return ToolResult.error("NOT_FOUND", str(exc))
        except ValidationError as exc:
            return validation_error(exc)
        except LlmResponseError as exc:
            return _llm_error_result(exc)

        if mode == "preview":
            return ToolResult.ok(preview)

        try:
            parent_req = self._service._get_requirement(requirement_id)
        except NotFoundError as exc:
            return ToolResult.error("NOT_FOUND", str(exc))
        workspace_id = parent_req.artifact.workspace_id

        # Issue #1089: same as derive_requirements_from_need above — the
        # derived children must be born in "proposed" regardless of whether an
        # agent or a human triggered the decomposition.
        authoring = self._service.proposal_authoring(
            auth_context, item_type="Requirement", workspace_id=workspace_id
        )

        # See _handle_derive_requirements above: each draft is written in its
        # own atomic transaction, so a failure on one draft must not discard
        # the drafts already written in this loop.
        written: list[dict[str, Any]] = []
        failed: list[dict[str, Any]] = []
        for draft in preview["drafts"]:
            # S1 (REQ-217): same one-savepoint create + criteria write as
            # _handle_derive_requirements above.
            def _create(d=draft):
                created_requirement = self._requirement_service.create_requirement(
                    workspace_id=workspace_id,
                    title=d["title"],
                    ctx=authoring.create_context,
                    description=d["description"],
                    # Same rationale carrier as derive_requirements_from_need
                    # above (#2011): the real Requirement.rationale column.
                    rationale=_derived_requirement_rationale(d),
                    verification_method=d.get("verification_method"),
                )
                if d.get("acceptance_criteria"):
                    self._requirement_service.set_acceptance_criteria(
                        created_requirement.id,
                        ctx=authoring.create_context,
                        criteria=d["acceptance_criteria"],
                    )
                return created_requirement

            try:
                result = self._service._write_derived_entity(
                    ctx=auth_context,
                    workspace_id=workspace_id,
                    item_type="Requirement",
                    create_fn=_create,
                    source_entity_id=requirement_id,
                    source_item_type="Requirement",
                    link_type=LinkType.DERIVES_FROM.value,
                    policy=policy,
                    # issue #341 (same class of bug): 'derives-from' points
                    # child -> parent. Requirement -> Requirement passes the
                    # SE matrix in either direction, so this produced a
                    # silently inverted edge instead of a hard failure —
                    # breaking descendant resolution in document-scope
                    # baselines (BaselineStore/delta_index_builder expand
                    # source=child -> target=parent) and TRACE-P5 audits.
                    new_entity_is_link_source=True,
                )
            except (ValidationError, NotFoundError) as exc:
                failed.append(draft_failure(draft, exc))
                continue
            written.append(result)
            write_mcp_audit(
                ctx=auth_context,
                # #626: this tool creates exactly one new entity per audit call -- reuse "create", the REST pendant.
                operation="create",
                entity_type="Requirement",
                entity_id=UUID(result["id"]),
                tool_name="ai_derivation.decompose_requirement_next_level",
                api_key=api_key,
                details={"parent_requirement_id": str(requirement_id), "policy": policy},
            )
        # See derive_requirements_from_need above (Systemaudit item 11) and the
        # issue #1089 proposal block.
        response: dict[str, Any] = {
            "written": written,
            "is_mock_fallback": bool(preview.get("is_mock_fallback", False)),
            "proposal": {
                "state": authoring.state,
                "is_proposal": authoring.supported,
                "supported": authoring.supported,
                "proposed_by": authoring.label if authoring.supported else "",
                "label": authoring.label,
                "reason": authoring.reason,
            },
        }
        if failed:
            response["failed"] = failed
        return ToolResult.ok(response)

    def _handle_derive_risks_from_architecture(
        self, *, params: dict[str, Any], auth_context: AuthContext, api_key: str
    ) -> ToolResult:
        architecture_element_id = require_uuid(params, "architecture_element_id")
        mode, policy = _parse_mode_policy(params)

        try:
            preview = self._service.derive_risks_from_architecture(
                auth_context, architecture_element_id
            )
        except NotFoundError as exc:
            return ToolResult.error("NOT_FOUND", str(exc))
        except ValidationError as exc:
            return validation_error(exc)
        except LlmResponseError as exc:
            return _llm_error_result(exc)

        if mode == "preview":
            return ToolResult.ok(preview)

        # The persistence half lives in the service (#1358, W12a): the REST
        # action ``POST /api/v1/architecture/{id}/derive-risks/`` calls the
        # same ``persist_risk_drafts`` seam, so MCP and REST cannot drift
        # apart. Each draft is still written in its own atomic transaction
        # there (a failure on one draft must not discard the drafts already
        # written — REQ-L3-PL003-002); this handler adds only the
        # MCP-specific audit entries on top of the returned ``written``
        # payload.
        try:
            response = self._service.persist_risk_drafts(
                auth_context,
                architecture_element_id=architecture_element_id,
                preview=preview,
                policy=policy,
            )
        except ValidationError as exc:
            return validation_error(exc)
        except NotFoundError as exc:
            return ToolResult.error("NOT_FOUND", str(exc))

        for result in response["written"]:
            write_mcp_audit(
                ctx=auth_context,
                # #626: this tool creates exactly one new entity per audit call -- reuse "create", the REST pendant.
                operation="create",
                entity_type="Risk",
                entity_id=UUID(result["id"]),
                tool_name="ai_derivation.derive_risks_from_architecture",
                api_key=api_key,
                details={
                    "source_architecture_element_id": str(architecture_element_id),
                    "policy": policy,
                },
            )
        return ToolResult.ok(response)

    def _handle_derive_glossary_from_workspace(
        self, *, params: dict[str, Any], auth_context: AuthContext, api_key: str
    ) -> ToolResult:
        workspace_id = require_uuid(params, "workspace_id")
        mode, policy = _parse_mode_policy(params)

        try:
            preview = self._service.derive_glossary_from_workspace(
                auth_context, workspace_id
            )
        except NotFoundError as exc:
            return ToolResult.error("NOT_FOUND", str(exc))
        except ValidationError as exc:
            return validation_error(exc)
        except LlmResponseError as exc:
            return _llm_error_result(exc)

        if mode == "preview":
            return ToolResult.ok(preview)

        # The persistence half lives in the service (#1358, W12a): the REST
        # action ``POST /api/v1/glossary/derive/`` calls the same
        # ``persist_glossary_drafts`` seam. It creates NO trace link (see
        # AiDerivationService._write_glossary_term_draft's docstring: a bare
        # Workspace id is not a resolvable TraceLinkService source, and
        # GlossaryTerm has no backing Artifact to link from either). Each
        # draft is still written in its own atomic transaction, so a failure
        # on one draft must not discard the drafts already written in the
        # batch (REQ-L3-PL003-002) — a colliding (workspace, term) pair
        # (REQ-L1-044's unique_together constraint) surfaces per-draft in
        # ``failed``, never as a crash of the whole call.
        try:
            response = self._service.persist_glossary_drafts(
                auth_context,
                workspace_id=workspace_id,
                preview=preview,
                policy=policy,
            )
        except ValidationError as exc:
            return validation_error(exc)
        except NotFoundError as exc:
            return ToolResult.error("NOT_FOUND", str(exc))

        for result in response["written"]:
            write_mcp_audit(
                ctx=auth_context,
                # #626: this tool creates exactly one new entity per audit call -- reuse "create", the REST pendant.
                operation="create",
                entity_type="GlossaryTerm",
                entity_id=UUID(result["id"]),
                tool_name="ai_derivation.derive_glossary_from_workspace",
                api_key=api_key,
                details={"source_workspace_id": str(workspace_id), "policy": policy},
            )
        return ToolResult.ok(response)

    def _handle_derive_adr_from_decision(
        self, *, params: dict[str, Any], auth_context: AuthContext, api_key: str
    ) -> ToolResult:
        workspace_id = require_uuid(params, "workspace_id")
        decision_description = params.get("decision_description")
        if not isinstance(decision_description, str) or not decision_description.strip():
            return ToolResult.error(
                "VALIDATION_ERROR",
                "'decision_description' must be a non-empty string.",
            )
        mode, policy = _parse_mode_policy(params)

        try:
            preview = self._service.derive_adr_from_decision(
                auth_context, workspace_id, decision_description=decision_description
            )
        except NotFoundError as exc:
            return ToolResult.error("NOT_FOUND", str(exc))
        except ValidationError as exc:
            return validation_error(exc)
        except LlmResponseError as exc:
            return _llm_error_result(exc)

        if mode == "preview":
            return ToolResult.ok(preview)

        # The persistence half lives in the service (#1358, W12a): the REST
        # action ``POST /api/v1/adrs/derive-from-decision/`` calls the same
        # ``persist_adr_draft`` seam. It creates NO trace link (see
        # AiDerivationService._write_adr_draft's docstring): the input,
        # decision_description, is raw free text — there is no source
        # entity id at all to link from, regardless of whether Adr itself
        # is a resolvable TraceLink endpoint (it is).
        try:
            # Codeberg #313: suppress _write_adr_draft's single internal
            # _audit() call (via AdrService.create_adr, same entity; no
            # TraceLink is created for this flow — see the docstring) —
            # write_mcp_audit below is the sole entry. The handoff wraps ONLY
            # this persist call (not the derivation above), so the LLM audit
            # entry of the preview call stays intact.
            with mcp_audit_handoff():
                response = self._service.persist_adr_draft(
                    auth_context,
                    workspace_id=workspace_id,
                    preview=preview,
                    policy=policy,
                )
        except ValidationError as exc:
            return validation_error(exc)
        except NotFoundError as exc:
            return ToolResult.error("NOT_FOUND", str(exc))

        write_mcp_audit(
            ctx=auth_context,
            # #626: this tool creates exactly one new entity per audit call -- reuse "create", the REST pendant.
            operation="create",
            entity_type="Adr",
            entity_id=UUID(response["written"]["id"]),
            tool_name="ai_derivation.derive_adr_from_decision",
            api_key=api_key,
            details={"workspace_id": str(workspace_id), "policy": policy},
        )
        return ToolResult.ok(response)


__all__ = [
    "ACCEPTED_DRAFTS_SCHEMA_PROPERTY",
    "AiDerivationToolGroup",
    "accepted_drafts",
    "write_accepted_draft_audits",
]
