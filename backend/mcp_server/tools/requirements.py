"""
COMP-MC-003 RequirementsToolGroup — 6 requirement.* MCP tools.

leaf_id : COMP-MC-003
req_id  : REQ-L2-MC-001 (6 Requirements Tools),
          REQ-L2-MC-009 (direct ApplicationService access),
          REQ-L2-MC-012 (MCP audit trail)

Tools implemented:
  requirement.get        — fetch single requirement by ID
  requirement.query      — list requirements with optional workspace filter
  requirement.create     — create a new requirement (write, audited)
  requirement.update     — update an existing requirement (write, audited)
  requirement.decompose  — AI decomposition (requires LLM, audited)
  requirement.validate   — AI validation (requires LLM, audited)

Interface contracts implemented:
  IF-MC-INT-002  — inbound: execute_tool(tool_name, params, auth_context) -> ToolResult
  IF-MC-EXT-OUT-003 — outbound: ApplicationService (RequirementService) direct calls

Architecture:
  docs/se/L1/Gesamtsystem/L2/McpServerSystem/Components/
    COMP-MC-003_RequirementsToolGroup/
      L3_COMP-MC-003_RequirementsToolGroup_Architecture.md

ADR-L3-MC003-01: Dedicated handler method per tool.
ADR-L3-MC003-02: Early LLM-availability check before ApplicationService call.
ADR-L3-MC003-03: Audit via ApplicationService._audit (already called by service).
"""
from __future__ import annotations

import logging
import os
from typing import Any, Callable, NamedTuple

from django.db.models import QuerySet

from application.services import (
    LlmNotConfiguredError,
    NotFoundError,
    PermissionDeniedError,
    ProducerContextRequiredError,
    RequirementService,
    ValidationError,
)
from application.base import ReleaseStateError, ReleaseTooLargeError
from application.reaction_rules.writes import rule_write, sent_names
from application.release_service import ReleaseService
from auth_tenancy.context import AuthContext
from mcp_server.protocol_handler import ToolResult
from mcp_server.tools.ai_derivation import (
    ACCEPTED_DRAFTS_SCHEMA_PROPERTY,
    accepted_drafts,
    write_accepted_draft_audits,
)
from mcp_server.tools.base import (
    BaseToolGroup,
    ParameterError,
    artifact_custom_fields,
    mcp_audit_handoff,
    optional_uuid,
    parse_pagination,
    reject_unknown_params,
    require_param,
    require_uuid,
    resolve_engine_status,
    resolve_status_map,
    soft_delete_reason,
    soft_delete_reason_properties,
    validate_artifact_write,
    validation_error,
    workspace_query_required,
    write_mcp_audit,
)
from mcp_server.tools.system_fields import (
    SYSTEM_FIELD_SCHEMA,
    add_system_fields,
    apply_system_fields,
    system_field_values,
)

logger = logging.getLogger(__name__)


def _requirement_to_dict(
    req: Any, status_map: dict[str, str] | None = None
) -> dict[str, Any]:
    """Serialise a Requirement ORM object to a dict for MCP response.

    Issue #409: SE mask fields (acceptance_criteria, type,
    complexity_fibonacci, verification_method, level) used to be missing
    here — an agent creating/updating a requirement with these fields could
    not tell from the HTTP-200 response whether they were actually stored,
    the same response-fidelity gap fixed for the REST boundary in #344
    (see rest_api/views.py::_dto_from_orm).

    ``suspect`` was the same gap one step later: it was added to the REST
    surface (serializer + ``_dto_from_orm``) but not here, so an MCP agent
    could not see that a requirement had been flagged suspect by
    ``TraceLinkService.propagate_suspect_status``.

    ``artifact_id`` is the same class of gap for the *identifier*: REST returns
    both the Requirement row ``id`` and the backing ``artifact_id``, while MCP
    returned only the row id — so an agent could not feed a
    ``suggestion.list`` candidate's ``artifact_id`` into
    ``requirement.get``/``requirement.query``.
    """
    result: dict[str, Any] = {
        "id": str(req.id),
        # The MCP requirement surface used to expose only the Requirement row
        # id, while sibling tools hand back ARTIFACT ids:
        # ``suggestion.list`` returns ``source_artifact_id`` and
        # ``ranked_candidates[].artifact_id``, and ``traceability.create_link``
        # consumes those artifact ids. REST ``/api/v1/requirements/`` already
        # returns both ``id`` and ``artifact_id``
        # (``rest_api/views.py::_dto_from_orm``), so without this an agent
        # reading a suggestion could not resolve its artifact ids through
        # ``requirement.get`` / ``requirement.query``. Additive and
        # backwards-compatible.
        "artifact_id": (
            str(req.artifact_id)
            if getattr(req, "artifact_id", None)
            else None
        ),
        # Epic #934 WS1: the definition exposes ``uid`` as a visible read-only
        # attribute and the REST serializer already returns it; the MCP read
        # projection omitted it, so the contract matrix's read-back check saw a
        # visible attribute missing on MCP only.
        "uid": getattr(req, "uid", None),
        "title": req.title,
        "description": req.description,
        "acceptance_criteria": getattr(req, "acceptance_criteria", ""),
        # #2012: REST parity — expose the authoritative structured list too.
        # The free-text column above is only its synchronous mirror; agents
        # must read this field to see what a structured write actually stored.
        "acceptance_criteria_items": getattr(req, "acceptance_criteria_items", None) or [],
        "rationale": getattr(req, "rationale", ""),
        "source": getattr(req, "source", ""),
        "category": req.category,
        "status": resolve_engine_status(
            "Requirement", req.id, status_map=status_map
        ),
        "type": getattr(req, "type", None) or "SyReq",
        "complexity_fibonacci": getattr(req, "complexity_fibonacci", None),
        "verification_method": getattr(req, "verification_method", None) or None,
        "level": getattr(req, "level", None),
        # #1289: provenance of ``level`` ('derived'|'manual'), mirrored from
        # rest_api/views.py::_dto_from_orm. The definition exposes
        # ``level_source`` as a visible read-only attribute and the REST read
        # already returns it; without it here the MCP read projection omitted a
        # visible attribute — a REST/MCP parity gap the attribute contract
        # matrix ratchets (#935).
        "level_source": getattr(req, "level_source", "derived"),
        # P2 (V4/V5): the stable workspace-ladder key and the allocation
        # intent. The definition exposes both as visible attributes and the
        # REST read (``_dto_from_orm`` + ``RequirementSerializer``) returns
        # them; without them here the MCP read projection omitted two visible
        # attributes — the REST/MCP parity gap the attribute contract matrix
        # ratchets (#935). Both are read-only on this surface: the ladder key
        # is derived by ``tier_compute`` and the allocation service owns the
        # intent, so the write tools do not accept them.
        "tier_key": getattr(req, "tier_key", None),
        # ADR-028 D11: the release pin, read-only like the live ladder key.
        "released_tier_key": getattr(req, "released_tier_key", None),
        "allocation_intent": getattr(req, "allocation_intent", "unassigned"),
        "suspect": getattr(req, "suspect", False),
        "version": req.version,
        # REQ-L2-AS-037 / Epic #934 WS1: the extended attributes live on the
        # backing Artifact; the read must surface them or an MCP write of a
        # defined custom attribute round-trips invisibly.
        "custom_fields": artifact_custom_fields(req),
    }
    if hasattr(req, "artifact") and req.artifact:
        result["workspace_id"] = str(req.artifact.workspace_id)
    # Attribut v3 WS2 (#936): Artifact-level system fields, actor wire form.
    add_system_fields(result, req)
    return result


def _check_llm_configured() -> bool:
    """Return True if an LLM provider is configured."""
    return bool(
        os.environ.get("LLM_PROVIDER")
        or os.environ.get("OPENAI_API_KEY")
        or os.environ.get("ANTHROPIC_API_KEY")
    )


# ---------------------------------------------------------------------------
# requirement.update -- one source of truth for the writable ``data`` keys.
#
# Issue #1984/#2003: the advertised ``data`` schema used to omit
# ``acceptance_criteria`` and ``verification_method`` even though
# ``RequirementService.update_requirement`` accepts both, and the handler
# silently dropped unknown keys while still bumping the version.  The schema
# and the strict unknown-key rejection below now read from this one map, so a
# field cannot be writable in the handler yet undeclared (or vice versa).
# Read-only keys (``level``, ``status``) are declared too: the #2004 reporting
# keeps working and an agent can see that they are accepted-but-not-applied.
# ---------------------------------------------------------------------------

_REQUIREMENT_UPDATE_DATA_PROPERTIES: dict[str, dict[str, Any]] = {
    "title": {"type": "string"},
    "description": {"type": "string"},
    "category": {"type": "string"},
    "rationale": {
        "type": "string",
        "description": "Justification for the requirement (IEEE 29148 §5.2.6).",
    },
    "source": {
        "type": "string",
        "description": "Origin of the requirement (stakeholder, document, decision).",
    },
    "acceptance_criteria": {
        "type": "string",
        "description": "Criteria describing when the requirement is fulfilled.",
    },
    "verification_method": {
        "type": "string",
        "enum": ["Test", "Review", "Analysis", "Inspection", "Demonstration"],
        "description": "Verification method (any requirement type).",
    },
    "parent_id": {
        "type": ["string", "null"],
        "description": (
            "Artifact id of the new parent Requirement, or null to detach this "
            "requirement to the top of the cascade. Applied (ADR-005) — the "
            "derived `level` is recomputed for the moved requirement and "
            "everything below it."
        ),
    },
    "level": {
        "type": "integer",
        "description": (
            "READ-ONLY (ADR-005): derived from the hierarchy, never settable. "
            "Listed so the contract stays explicit; a supplied value "
            "is rejected with VALIDATION_ERROR."
        ),
    },
    "status": {
        "type": "string",
        "description": (
            "READ-ONLY (REQ-143). The WorkflowEngine owns the lifecycle state; "
            "a supplied value is reported in `ignored_read_only_fields` and "
            "never written. Use the transitions endpoint to change it."
        ),
    },
    "change_reason": {
        "type": "string",
        "description": (
            "Reason for the change. Required when the workspace's "
            "change_reason preset policy is 'mandatory' (e.g. extended preset)."
        ),
    },
    "custom_fields": {
        "type": "object",
        "additionalProperties": True,
        "description": (
            "Extended user-defined attributes (flat key/value map). Replaces "
            "the stored map."
        ),
    },
    # Attribut v3 WS2 (#936): Artifact-level system fields are applied through
    # the gateway.
    **SYSTEM_FIELD_SCHEMA,
}

#: Keys an update payload may carry. Top-level callers may send these flat
#: (#601 cross-tool compatibility); the nested ``data`` object carries the
#: documented form. ``id``/``data`` themselves are added by the handler.
_REQUIREMENT_UPDATE_FIELD_NAMES: frozenset[str] = frozenset(
    _REQUIREMENT_UPDATE_DATA_PROPERTIES
)


# ---------------------------------------------------------------------------
# requirement.update — pure field helpers (no service, no audit, no DB I/O).
#
# Extracted from ``_handle_update`` (repowise finding #3, brain method).  The
# definition gate, service call and audit sequence in the handler are untouched
# by these helpers; they only derive values from the caller payload and the
# already-fetched Requirement.
# ---------------------------------------------------------------------------


def _resolve_update_field(
    data: dict[str, Any], params: dict[str, Any], name: str
) -> Any:
    """Resolve one update field: nested ``data`` wins, flat ``params`` falls back.

    Pure extraction of the ``_field`` closure that used to live inside
    ``_handle_update``.  Keeps the #601 cross-tool compatibility rule byte for
    byte: a key present in ``data`` (even with a ``None`` value) shadows the
    same key on flat top-level ``params``.
    """
    if name in data:
        return data.get(name)
    return params.get(name)


class _UpdateFieldBundle(NamedTuple):
    """Derived field bundles returned by :func:`_collect_update_fields`."""

    field: Callable[[str], Any]
    system_values: dict[str, Any]
    changed_fields: dict[str, Any]
    custom_fields_kwargs: dict[str, Any]
    hierarchy_kwargs: dict[str, Any]
    se_mask_kwargs: dict[str, Any]


def _collect_update_fields(
    params: dict[str, Any], data: dict[str, Any]
) -> _UpdateFieldBundle:
    """Derive every field bundle ``requirement.update`` needs from one payload.

    Pure: reads its two arguments only.  Preserves the "only forward what was
    sent" rule for ``custom_fields`` and ``parent_id`` (the service uses an
    ``_UNSET`` sentinel, so an absent key must not clear the map / detach the
    requirement), and the definition-gate input ``changed_fields`` including
    the Artifact-level system fields (Attribut v3 WS2 / #936).
    """

    def field(name: str) -> Any:
        return _resolve_update_field(data, params, name)

    system_values = {
        name: field(name)
        for name in ("owner", "reporter", "priority")
        if name in data or name in params
    }
    changed_fields = {
        name: field(name)
        for name in (
            "title",
            "description",
            "rationale",
            "source",
            "category",
            # #1984/#2003: these SE mask fields are accepted by
            # RequirementService.update_requirement but used to be dropped
            # here, so an MCP update answered 200 while leaving them stale.
            "acceptance_criteria",
            "verification_method",
            "custom_fields",
        )
        if name in data or name in params
    }
    changed_fields.update(system_values)

    custom_fields_kwargs: dict[str, Any] = {}
    if "custom_fields" in data or "custom_fields" in params:
        custom_fields_kwargs["custom_fields"] = field("custom_fields")

    hierarchy_kwargs: dict[str, Any] = {}
    if "parent_id" in data or "parent_id" in params:
        hierarchy_kwargs["parent_id"] = field("parent_id")

    # "Only forward what was sent" matters especially for
    # ``verification_method``: the service uses an _UNSET sentinel there, so
    # passing an implicit ``None`` would clear a value the caller never
    # mentioned. The plain-string fields tolerate ``None`` as "unchanged",
    # but keeping them in the same conditional bundle is consistent and safe.
    se_mask_kwargs: dict[str, Any] = {}
    for name in ("acceptance_criteria", "verification_method"):
        if name in data or name in params:
            se_mask_kwargs[name] = field(name)

    return _UpdateFieldBundle(
        field,
        system_values,
        changed_fields,
        custom_fields_kwargs,
        hierarchy_kwargs,
        se_mask_kwargs,
    )


def _ignored_read_only_fields(
    data: dict[str, Any], params: dict[str, Any], existing_req: Any
) -> tuple[list[str], ToolResult | None]:
    """Compute the additive ``ignored_read_only_fields`` response list.

    Pure: reads its arguments only, performs no I/O and persists nothing.  The
    second element is the ADR-005 ``level`` rejection (already shaped as a
    ``ToolResult``) that the caller must surface *before* the definition gate;
    ``None`` means the request may proceed.  A changed ``level`` is rejected,
    an unchanged echo is tolerated but reported, ``status`` is always reported
    when sent — exactly the #2004 / #263 contract.
    """
    ignored: list[str] = []
    sent_level = _resolve_update_field(data, params, "level")
    if sent_level is not None and sent_level != existing_req.level:
        return [], ToolResult.error(
            "VALIDATION_ERROR",
            "'level' is derived from the Requirement hierarchy and "
            "cannot be set (ADR-005). Send 'parent_id' to move the "
            "requirement, then read the derived level back.",
        )
    if sent_level is not None:
        ignored.append("level")
    if "status" in data or "status" in params:
        ignored.append("status")
    ignored.sort()
    return ignored, None


class RequirementsToolGroup(BaseToolGroup):
    """COMP-MC-003 — Requirements tool group (18 tools)."""

    _TOOL_MAP = {
        "requirement.get": "_handle_get",
        "requirement.query": "_handle_query",
        "requirement.create": "_handle_create",
        "requirement.update": "_handle_update",
        "requirement.decompose": "_handle_decompose",
        "requirement.accept_decomposition": "_handle_accept_decomposition",
        "requirement.validate": "_handle_validate",
        "requirement.derive": "_handle_derive",
        "requirement.check_consistency": "_handle_check_consistency",
        "requirement.check_consistency_status": "_handle_check_consistency_status",
        "requirement.outdate": "_handle_outdate",
        # #2334: REST DELETE parity. The backing service is the same
        # soft-delete as requirement.outdate (`RequirementService.
        # delete_requirement`), so this is an alias, not a second operation.
        "requirement.delete": "_handle_delete",
        "requirement.reactivate": "_handle_reactivate",
        "requirement.release": "_handle_release",
        "requirement.acceptance_criteria.get": "_handle_acceptance_criteria_get",
        "requirement.acceptance_criteria.set": "_handle_acceptance_criteria_set",
        "requirement.acceptance_criteria.check": "_handle_acceptance_criteria_check",
        "requirement.suggest_level": "_handle_suggest_level",
    }
    
    _TOOL_SCHEMAS = [
        {
            "name": "requirement.get",
            "description": (
                "Fetch a single requirement by ID. Returns both "
                "``acceptance_criteria`` (the synchronous free-text mirror) and "
                "``acceptance_criteria_items`` (the authoritative structured "
                "criteria list), so structured writes are visible on read-back."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "id": {"type": "string", "description": "UUID of the requirement."}
                },
                "required": ["id"]
            }
        },
        {
            "name": "requirement.query",
            "description": "List requirements with optional workspace filter.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "workspace_id": {"type": "string", "description": "UUID of the workspace."},
                    "include_outdated": {
                        "type": "boolean",
                        "description": "If true, include outdated (soft-deleted) requirements. Defaults to false.",
                    },
                    "status": {
                        "type": "string",
                        "description": "Only rows in this workflow state (or 'outdated').",
                    },
                    "search": {
                        "type": "string",
                        "description": "Case-insensitive match on title, description or uid.",
                    },
                    "allocated": {
                        "type": "boolean",
                        "description": "true = only allocated requirements, false = only unallocated.",
                    },
                    "level": {
                        "type": "integer",
                        "description": "Only rows with this V-model level (1..4).",
                    },
                    "limit": {
                        "type": "integer",
                        "description": "Page size (default 50, max 500).",
                    },
                    "offset": {
                        "type": "integer",
                        "description": "Rows to skip (default 0).",
                    },
                },
                # Issue #1615: the handler already refuses a call without a
                # workspace; the schema used to leave it optional, so a client
                # reading ``tools/list`` could not tell. Built through the
                # shared helper so this cannot drift from the sibling
                # ``*.query`` tools again.
                "required": workspace_query_required(),
            }
        },
        {
            "name": "requirement.create",
            "description": "Create a new requirement.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "workspace_id": {"type": "string", "description": "UUID of the workspace."},
                    "title": {"type": "string"},
                    "description": {"type": "string"},
                    "category": {"type": "string"},
                    "parent_id": {
                        "type": "string",
                        "description": "UUID of the parent Artifact, if any.",
                    },
                    "acceptance_criteria": {
                        "type": "string",
                        "description": "Criteria describing when the requirement is fulfilled.",
                    },
                    "rationale": {
                        "type": "string",
                        "description": "#871/#583: justification for the requirement (IEEE 29148 §5.2.6).",
                    },
                    "source": {
                        "type": "string",
                        "description": "#871: origin of the requirement (stakeholder, document, decision).",
                    },
                    "type": {
                        "type": "string",
                        "enum": ["SyReq", "UseCase", "FeatureReq"],
                        "description": "Requirement classification per REQ-L3-RF003-005. Defaults to 'SyReq'.",
                    },
                    "complexity_fibonacci": {
                        "type": "integer",
                        "description": "Complexity via Fibonacci scale (only meaningful for type='SyReq').",
                    },
                    "verification_method": {
                        "type": "string",
                        "enum": ["Test", "Review", "Analysis", "Inspection", "Demonstration"],
                        "description": "Verification method (any requirement type).",
                    },
                    "level": {
                        "type": "integer",
                        # ADR-005: declared as NON-settable. It used to be an
                        # `enum: [1, 2, 3, 4]` a client could send, and the
                        # handler forwarded it straight into
                        # `create_requirement(level=...)`. That is gone: the
                        # field is derived from the hierarchy, so an agent's
                        # value would be overwritten by the derivation a
                        # moment later — a write that looks accepted and is not.
                        # Kept in the schema (rather than deleted) so
                        # `additionalProperties: false` does not turn a
                        # legacy agent's `level` into an opaque
                        # "additional property not allowed", and so the
                        # advertised contract stays honest about the field
                        # existing and being readable.
                        "description": (
                            "READ-ONLY (ADR-005). V-model cascade level "
                            "(1=System, 2=Subsystem, 3=Component, "
                            "4=Presentation) is DERIVED from the Requirement "
                            "hierarchy and cannot be set. Omit it: it is "
                            "recomputed on every hierarchy change, and a "
                            "supplied value is rejected with VALIDATION_ERROR."
                        ),
                    },
                    # REQ-L2-AS-037: extended (user-defined) attributes. Nested
                    # under `custom_fields` exactly as the definition validation
                    # expects; declared here so `additionalProperties: false`
                    # does not reject it client-side.
                    "custom_fields": {
                        "type": "object",
                        "additionalProperties": True,
                        "description": (
                            "Extended user-defined attributes (flat key/value "
                            "map) defined by this workspace's attribute "
                            "definition."
                        ),
                    },
                    # Attribut v3 WS2 (#936): Artifact-level system fields.
                    **SYSTEM_FIELD_SCHEMA,
                },
                "required": ["workspace_id", "title"],
                # Issue #409: without this, unknown fields in a create payload
                # (e.g. a typo'd field name) were silently dropped by MCP
                # clients that validate against inputSchema client-side,
                # returning HTTP 200 with the field simply missing instead of
                # surfacing a validation error.
                "additionalProperties": False,
            }
        },
        {
            "name": "requirement.update",
            "description": (
                "Update an existing requirement. Note: `status` is read-only "
                "(REQ-143) — the WorkflowEngine owns the lifecycle state; use the "
                "transitions endpoint to change it. `level` is read-only too "
                "(ADR-005) — it is derived from the hierarchy. `parent_id` moves "
                "the requirement in the hierarchy and re-derives `level`."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "id": {"type": "string", "description": "UUID of the requirement."},
                    # #21: fields are read from the nested `data` object by
                    # _handle_update (params["data"]), not from top-level
                    # properties — the schema previously advertised flat
                    # title/description/category/status properties that the
                    # handler silently ignored, and omitted `change_reason`
                    # entirely, making requirement.update unusable under an
                    # `extended` preset workspace (change_reason: mandatory).
                    "data": {
                        "type": "object",
                        "description": (
                            "Fields to update. `status` is READ-ONLY (REQ-143) "
                            "and ignored if present — the WorkflowEngine owns "
                            "the lifecycle state; use the transitions endpoint "
                            "instead. `level` is READ-ONLY and derived "
                            "(ADR-005) and is rejected if supplied. `parent_id` "
                            "re-parents the requirement and re-derives `level`."
                        ),
                        # #1984/#2003: the single map above drives both the
                        # advertised contract and the handler's unknown-key
                        # rejection — it now includes the SE mask fields
                        # ``acceptance_criteria``/``verification_method`` the
                        # service accepts but the static schema used to omit.
                        "properties": _REQUIREMENT_UPDATE_DATA_PROPERTIES,
                    },
                },
                "required": ["id"]
            }
        },
        {
            "name": "requirement.decompose",
            "description": "AI decomposition of a requirement.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "requirement_id": {"type": "string", "description": "UUID of the requirement."}
                },
                "required": ["requirement_id"]
            }
        },
        {
            "name": "requirement.accept_decomposition",
            "description": (
                "Persist the accepted drafts of a decompose-next-level preview "
                "(write, audited). The MCP twin of "
                "POST /api/v1/requirements/{id}/decompose-next-level/accept/ "
                "(#1368, W12b): each draft becomes one child Requirement linked "
                "to this requirement via a 'derives-from' trace link and is born "
                "'proposed' where the workspace's workflow supports it, so it "
                "lands in the pending-review queue instead of a draft nobody is "
                "shown. Send exactly the drafts you reviewed. Body: {id, drafts: "
                "[{title, description, rationale, acceptance_criteria?, "
                "verification_method?}]}."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "id": {
                        "type": "string",
                        "description": "UUID of the parent requirement.",
                    },
                    "drafts": ACCEPTED_DRAFTS_SCHEMA_PROPERTY,
                },
                "required": ["id", "drafts"],
            },
        },
        {
            "name": "requirement.validate",
            "description": (
                "AI validation of a requirement. MCP-ONLY (#1362d): this "
                "action has NO REST counterpart — there is no "
                "/api/v1/requirements/{id}/validate/ route, so do not probe "
                "for one. Requires a configured LLM provider and fails with "
                "LLM_NOT_CONFIGURED (JSON-RPC -32003) when none is available."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "requirement_id": {"type": "string", "description": "UUID of the requirement."}
                },
                "required": ["requirement_id"]
            }
        },
        {
            "name": "requirement.derive",
            "description": "Derive a requirement.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "parent_requirement_id": {"type": "string", "description": "UUID of the parent requirement."},
                    "architecture_element_id": {"type": "string", "description": "UUID of the ArchitectureElement to derive onto."},
                    "title": {"type": "string", "description": "Title of the derived child requirement."},
                    "description": {"type": "string", "description": "Optional description of the derived child requirement."}
                },
                "required": ["parent_requirement_id", "architecture_element_id", "title"]
            }
        },
        {
            "name": "requirement.check_consistency",
            "description": (
                "AI consistency check across a workspace's requirements. "
                "MCP-ONLY dispatch (#1362d): no REST endpoint starts this "
                "check — the asymmetry is deliberate and documented, not a "
                "missing route. Returns a task_id; poll it via "
                "requirement.check_consistency_status (MCP) or the existing "
                "REST poll route GET /api/v1/consistency-status/{task_id}/."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "workspace_id": {"type": "string", "description": "UUID of the workspace."}
                },
                "required": ["workspace_id"]
            }
        },
        {
            "name": "requirement.check_consistency_status",
            "description": (
                "Poll the result of a previously dispatched "
                "requirement.check_consistency task. The task_id comes from "
                "the MCP-only dispatch above; the same polled result is also "
                "reachable over REST at GET /api/v1/consistency-status/"
                "{task_id}/ (#1362d)."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "task_id": {"type": "string", "description": "task_id returned by requirement.check_consistency."}
                },
                "required": ["task_id"]
            }
        },
        {
            "name": "requirement.outdate",
            "description": "Soft-delete a requirement via the workflow engine's outdate escape hatch (write).",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "id": {"type": "string", "description": "UUID of the requirement."},
                    **soft_delete_reason_properties(),
                },
                "required": ["id"],
            },
        },
        {
            "name": "requirement.delete",
            "description": (
                "Soft-delete a requirement (write) — the MCP twin of DELETE "
                "/api/v1/requirements/{id}/. Alias of requirement.outdate: the "
                "backing service soft-deletes, so the row is kept as outdated "
                "and requirement.reactivate restores it."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "id": {"type": "string", "description": "UUID of the requirement."},
                    **soft_delete_reason_properties(),
                },
                "required": ["id"],
            },
        },
        {
            "name": "requirement.reactivate",
            "description": "Restore an outdated requirement to its previous state (write).",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "id": {"type": "string", "description": "UUID of the requirement."},
                },
                "required": ["id"],
            },
        },
        {
            "name": "requirement.release",
            "description": (
                "Release one requirement (write, audited) — the ADR-028 cascade's "
                "single-item case. Moves it into the workspace's release state "
                "(the state carrying state_meta.freeze_on_enter). Releasing an "
                "already released requirement is a no-op success "
                "(released=false). A non-releasable source state answers "
                "RELEASE_NOT_ALLOWED with the current/allowed states in the "
                "message; a cascade that cannot be run synchronously answers "
                "RELEASE_TOO_LARGE."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "requirement_id": {
                        "type": "string",
                        "description": "UUID of the requirement to release.",
                    },
                    "change_reason": {
                        "type": "string",
                        "description": "Required rationale recorded on the transition.",
                    },
                },
                "required": ["requirement_id", "change_reason"],
            },
        },
        {
            "name": "requirement.acceptance_criteria.get",
            "description": (
                "Read the structured acceptance criteria of a requirement (#1288). "
                "Optionally fetch a single criterion by 0-based index."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "id": {"type": "string", "description": "UUID of the requirement."},
                    "index": {
                        "type": "integer",
                        "description": "Optional 0-based index of a single criterion.",
                    },
                },
                "required": ["id"],
            },
        },
        {
            "name": "requirement.acceptance_criteria.set",
            "description": (
                "Replace the whole structured acceptance criteria list (#1288). "
                "Each item is {text, fulfilled, evidence_ref?}."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "id": {"type": "string", "description": "UUID of the requirement."},
                    "criteria": {
                        "type": "array",
                        "description": "Ordered criteria list.",
                        "items": {
                            "type": "object",
                            "properties": {
                                "text": {"type": "string"},
                                "fulfilled": {"type": "boolean"},
                                "evidence_ref": {"type": ["string", "null"]},
                            },
                            "required": ["text", "fulfilled"],
                        },
                    },
                    "change_reason": {"type": "string"},
                },
                "required": ["id", "criteria"],
            },
        },
        {
            "name": "requirement.acceptance_criteria.check",
            "description": (
                "Check off (or update) a single acceptance criterion by index "
                "(#1288) — sets `fulfilled` and/or `text` only."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "id": {"type": "string", "description": "UUID of the requirement."},
                    "index": {"type": "integer", "description": "0-based criterion index."},
                    "fulfilled": {"type": "boolean"},
                    "text": {"type": "string"},
                    "evidence_ref": {"type": ["string", "null"]},
                    "change_reason": {"type": "string"},
                },
                "required": ["id", "index"],
            },
        },
        {
            "name": "requirement.suggest_level",
            "description": (
                "Propose a V-model cascade level (#1289) from the architecture "
                "allocation, the requirement type and the trace-link direction, "
                "persisted as an open suggestion (never silently set)."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "id": {"type": "string", "description": "UUID of the requirement."},
                },
                "required": ["id"],
            },
        },
    ]

    def __init__(self, service: RequirementService | None = None) -> None:
        self._service = service or RequirementService()

    # ------------------------------------------------------------------
    # requirement.get
    # ------------------------------------------------------------------

    def _handle_get(
        self, *, params: dict[str, Any], auth_context: AuthContext, api_key: str
    ) -> ToolResult:
        """requirement.get — fetch a single requirement by UUID."""
        req_id = require_uuid(params, "id")
        try:
            req = self._service.get_requirement(req_id, auth_context)
        except NotFoundError as exc:
            return ToolResult.error("NOT_FOUND", str(exc))
        except PermissionDeniedError as exc:
            return ToolResult.error("PERMISSION_DENIED", str(exc))
        return ToolResult.ok({"requirement": _requirement_to_dict(req)})

    # ------------------------------------------------------------------
    # requirement.query
    # ------------------------------------------------------------------

    def _handle_query(
        self, *, params: dict[str, Any], auth_context: AuthContext, api_key: str
    ) -> ToolResult:
        """requirement.query — list requirements, optionally filtered by workspace."""
        workspace_id = optional_uuid(params, "workspace_id")
        if not workspace_id:
            return ToolResult.error(
                "VALIDATION_ERROR",
                "Parameter 'workspace_id' is required for requirement.query.",
            )
        raw_outdated = params.get("include_outdated", False)
        include_outdated = (
            raw_outdated
            if isinstance(raw_outdated, bool)
            else str(raw_outdated).strip().lower() == "true"
        )
        status = params.get("status") or None
        search = params.get("search") or None
        allocated = params.get("allocated")
        level = params.get("level")
        limit, offset = parse_pagination(params)
        try:
            qs = self._service.list_requirements(
                workspace_id,
                auth_context,
                include_deleted=include_outdated,
                status=status,
                search=search,
                allocated=allocated,
                level=level,
            )
            total = qs.count() if isinstance(qs, QuerySet) else len(qs)
            reqs = list(qs[offset : offset + limit])
        except PermissionDeniedError as exc:
            return ToolResult.error("PERMISSION_DENIED", str(exc))
        # Batch-resolve status for the whole page in one query instead of one
        # engine lookup per row (N+1 avoidance -- mirrors
        # rest_api/mixins/workflow_state.py's identical rationale).
        status_map = resolve_status_map("Requirement", [r.id for r in reqs])
        return ToolResult.ok({
            "requirements": [_requirement_to_dict(r, status_map) for r in reqs],
            "count": len(reqs),
            "total_count": total,
            "limit": limit,
            "offset": offset,
        })

    # ------------------------------------------------------------------
    # requirement.create
    # ------------------------------------------------------------------

    def _handle_create(
        self, *, params: dict[str, Any], auth_context: AuthContext, api_key: str
    ) -> ToolResult:
        """requirement.create — create a new requirement (write, audited)."""
        title = require_param(params, "title")
        # Issue #1970: require_param rejects None/blank strings, but a numeric
        # (or other non-string) title used to be pushed through ``str(title)``
        # below and persisted as e.g. "123". Type coercion at the boundary is
        # exactly the silent-rewrite class this wave closes, so make the rule
        # strict and name the field and the expected type in the error.
        if not isinstance(title, str):
            raise ParameterError(
                "Parameter 'title' must be a string, got "
                f"{type(title).__name__}; numeric titles are not coerced."
            )
        workspace_id = require_uuid(params, "workspace_id")
        description: str = params.get("description", "")
        category: str = params.get("category", "")
        parent_id = optional_uuid(params, "parent_id")
        # Issue #409: these SE mask fields (REQ-L3-RF003-005) were accepted by
        # RequirementService.create_requirement() and by the REST endpoint but
        # silently ignored here — a client sending them via MCP got HTTP 200
        # with the fields simply dropped, no error.
        acceptance_criteria: str = params.get("acceptance_criteria", "")
        # #871/#583: rationale/source are real model fields now; forwarded like
        # the other SE mask fields so MCP does not silently drop them.
        rationale: str = params.get("rationale", "")
        source: str = params.get("source", "")
        req_type: str = params.get("type", "SyReq")
        complexity_fibonacci = params.get("complexity_fibonacci")
        verification_method = params.get("verification_method")
        # ADR-005: `level` is derived from the hierarchy (see the schema entry).
        # It used to be forwarded into create_requirement(level=...), which is
        # how an agent could store a cascade position the hierarchy does not
        # support. Refuse it explicitly rather than let the derivation
        # overwrite it: an accepted-then-ignored write is the exact defect this
        # wave closes for REST `parent_id`.
        if params.get("level") is not None:
            return ToolResult.error(
                "VALIDATION_ERROR",
                "'level' is derived from the Requirement hierarchy and cannot "
                "be set (ADR-005). Create the requirement with 'parent_id' (or "
                "add a 'decomposes' / 'derives-from' link) and read the derived "
                "level back.",
            )
        # REQ-L2-AS-037 / Epic #934 WS1: the extended attributes were accepted
        # by RequirementService.create_requirement() but silently dropped here.
        custom_fields = params.get("custom_fields")

        # Ledger gap #1 / issue #881: same central gate as
        # RequirementViewSet.create.
        definition_error = validate_artifact_write(
            auth_context, "Requirement", workspace_id, dict(params), None
        )
        if definition_error is not None:
            return definition_error

        try:
            with rule_write(sent=sent_names(params)):
                # Codeberg #313: create_requirement's single internal _audit()
                # call (same entity_type+entity_id as below) is suppressed here;
                # write_mcp_audit is the sole entry for this create.
                with mcp_audit_handoff():
                    req = self._service.create_requirement(
                        workspace_id=workspace_id,
                        title=title,
                        ctx=auth_context,
                        description=description,
                        acceptance_criteria=acceptance_criteria,
                        rationale=rationale,
                        source=source,
                        category=category,
                        parent_id=parent_id,
                        type=req_type,
                        complexity_fibonacci=complexity_fibonacci,
                        verification_method=verification_method,
                        custom_fields=custom_fields,
                    )
                # H-220: the row is persisted at this point, so record the MCP audit
                # entry BEFORE the follow-up attribute write. If apply_system_fields
                # fails, the handler still answers an error, but the creation must
                # never be left unaudited (a partial write with no audit trail).
                # MCP audit entry (REQ-L2-MC-012) with agent identity + api_key_hash
                # + tool_name — the sole entry for this create (see above).
                write_mcp_audit(
                    ctx=auth_context,
                    operation="create",
                    entity_type="Requirement",
                    entity_id=req.id,
                    tool_name="requirement.create",
                    api_key=api_key,
                )
                # Attribut v3 WS2 (#936): owner/reporter/priority live on Artifact.
                apply_system_fields(
                    "Requirement", req, system_field_values(params), auth_context
                )
        except NotFoundError as exc:
            return ToolResult.error("NOT_FOUND", str(exc))
        except ValidationError as exc:
            return validation_error(exc)
        except PermissionDeniedError as exc:
            return ToolResult.error("PERMISSION_DENIED", str(exc))

        return ToolResult.ok({"requirement": _requirement_to_dict(req)})

    # ------------------------------------------------------------------
    # requirement.update
    # ------------------------------------------------------------------

    def _handle_update(
        self, *, params: dict[str, Any], auth_context: AuthContext, api_key: str
    ) -> ToolResult:
        """requirement.update — update an existing requirement (write, audited)."""
        # #1984/#2002: reject unknown keys at BOTH levels before any read or
        # write. Without this, a typo like ``foo`` was silently dropped while
        # the version still bumped, so a client could not tell its update had
        # no effect. Flat top-level fields stay allowed (#601 cross-tool
        # compatibility); ``id``/``data`` are the envelope keys.
        reject_unknown_params(
            params,
            allowed=["id", "data", *_REQUIREMENT_UPDATE_FIELD_NAMES],
            tool_name="requirement.update",
        )
        data: dict[str, Any] = params.get("data") or {}
        if not isinstance(data, dict):
            raise ParameterError(
                "Parameter 'data' must be an object with the update field "
                "names as keys."
            )
        reject_unknown_params(
            data,
            allowed=list(_REQUIREMENT_UPDATE_FIELD_NAMES),
            tool_name="requirement.update.data",
        )

        req_id = require_uuid(params, "id")

        # Field resolution and the "only forward what was sent" rule live in
        # pure helpers now (repowise finding #3).  The gate, service call and
        # audit sequence below are deliberately unchanged.
        fields = _collect_update_fields(params, data)
        field = fields.field
        system_values = fields.system_values
        changed_fields = fields.changed_fields
        custom_fields_kwargs = fields.custom_fields_kwargs
        hierarchy_kwargs = fields.hierarchy_kwargs
        se_mask_kwargs = fields.se_mask_kwargs

        try:
            # Ledger gap #1 / issue #881: same central gate as
            # RequirementViewSet.partial_update. workspace_id is not part of
            # this tool's params, so it is resolved via the same lookup
            # requirement.outdate already uses.
            existing_req = self._service.get_requirement(req_id, auth_context)

            # Issue #2004 / ADR-005: read-only fields are reported, a *changed*
            # ``level`` is rejected. The helper is pure; the error it may
            # return is surfaced here, before the definition gate — exactly
            # where the inlined check used to sit.
            ignored_read_only, level_error = _ignored_read_only_fields(
                data, params, existing_req
            )
            if level_error is not None:
                return level_error

            definition_error = validate_artifact_write(
                auth_context,
                "Requirement",
                existing_req.workspace_id,
                changed_fields,
                {"__exists__": True},
            )
            if definition_error is not None:
                return definition_error

            with rule_write(sent=sent_names(changed_fields)):
                # Codeberg #313: suppress update_requirement's single internal
                # _audit() call for the same entity — write_mcp_audit below is
                # the sole entry.
                with mcp_audit_handoff():
                    req = self._service.update_requirement(
                        requirement_id=req_id,
                        ctx=auth_context,
                        title=field("title"),
                        description=field("description"),
                        rationale=field("rationale"),
                        source=field("source"),
                        category=field("category"),
                        change_reason=field("change_reason"),
                        **se_mask_kwargs,
                        **custom_fields_kwargs,
                        **hierarchy_kwargs,
                    )
                # Attribut v3 WS2 (#936): owner/reporter/priority live on Artifact.
                apply_system_fields("Requirement", req, system_values, auth_context)
        except NotFoundError as exc:
            return ToolResult.error("NOT_FOUND", str(exc))
        except ValidationError as exc:
            return validation_error(exc)
        except PermissionDeniedError as exc:
            return ToolResult.error("PERMISSION_DENIED", str(exc))

        write_mcp_audit(
            ctx=auth_context,
            operation="update",
            entity_type="Requirement",
            entity_id=req.id,
            tool_name="requirement.update",
            api_key=api_key,
        )
        return ToolResult.ok({
            "requirement": _requirement_to_dict(req),
            "ignored_read_only_fields": ignored_read_only,
        })

    # ------------------------------------------------------------------
    # requirement.outdate / requirement.delete
    # ------------------------------------------------------------------

    def _handle_delete(
        self, *, params: dict[str, Any], auth_context: AuthContext, api_key: str
    ) -> ToolResult:
        """requirement.delete — REST DELETE parity alias for requirement.outdate."""
        return self._handle_outdate(
            params=params,
            auth_context=auth_context,
            api_key=api_key,
            tool_name="requirement.delete",
        )

    def _handle_outdate(
        self,
        *,
        params: dict[str, Any],
        auth_context: AuthContext,
        api_key: str,
        tool_name: str = "requirement.outdate",
    ) -> ToolResult:
        """requirement.outdate — soft-delete through RequirementService (write, audited).

        P1.10: routed through ``RequirementService.delete_requirement`` — the
        same call REST's ``DELETE /api/v1/requirements/{id}/`` makes — instead
        of the raw ``workflow.services.outdate`` escape hatch, which ignores
        its ``reason`` argument since Phase 4. The service is what enforces the
        item-level write rule (#1716) and the workspace's ``change_reason``
        preset policy (#604), and it is what writes the ``AuditEntry`` that
        carries the resolved reason. Domain errors (NotFound / PermissionDenied
        / Validation) are mapped centrally by ``BaseToolGroup.execute_tool``.
        """
        req_id = require_uuid(params, "id")
        reason: str = soft_delete_reason(params)

        try:
            self._service.delete_requirement(
                req_id, auth_context, change_reason=reason
            )
        except (NotFoundError, PermissionDeniedError, ValidationError):
            raise
        except Exception:
            # #697 (CWE-209): mask the unmapped cause, log it server-side.
            logger.exception("requirement.outdate failed")
            return ToolResult.error("INTERNAL_ERROR", "An internal error occurred.")

        write_mcp_audit(
            ctx=auth_context,
            # #573: same op the REST pendant writes (DELETE /requirements/{id}/
            # -> RequirementService.delete_requirement, operation="delete").
            operation="delete",
            entity_type="Requirement",
            entity_id=req_id,
            tool_name=tool_name,
            api_key=api_key,
            # REQ-L2-MC-012 provenance the domain entry above does not carry
            # (tool name + api-key hash); the resolved reason rides along so
            # both rows of the one deletion agree on why it happened.
            details={"change_reason": reason},
        )
        return ToolResult.ok({"id": str(req_id), "status": "outdated"})

    # ------------------------------------------------------------------
    # requirement.reactivate
    # ------------------------------------------------------------------

    def _handle_reactivate(
        self, *, params: dict[str, Any], auth_context: AuthContext, api_key: str
    ) -> ToolResult:
        """requirement.reactivate — restore a previously outdated requirement (write, audited)."""
        req_id = require_uuid(params, "id")

        try:
            # GH-443: get_requirement() resolves soft-deleted requirements too,
            # which is exactly what reactivate needs (the item is "outdated" by
            # definition at this point).
            req = self._service.get_requirement(req_id, auth_context)
        except NotFoundError as exc:
            return ToolResult.error("NOT_FOUND", str(exc))
        except PermissionDeniedError as exc:
            return ToolResult.error("PERMISSION_DENIED", str(exc))

        from workflow.services import reactivate

        try:
            result = reactivate(
                item_id=req_id,
                item_type="Requirement",
                workspace_id=req.artifact.workspace_id,
                ctx=auth_context,
            )
        except PermissionDeniedError as exc:
            # Item-level rule set (#1716): ``reactivate`` is a write, so a
            # caller with only a ``read`` grant on the artifact is refused here
            # exactly like ``requirement.update``/``requirement.outdate``
            # refuse it. Without this branch the shared guard's 403 fell into
            # the catch-all below and was masked as INTERNAL_ERROR.
            return ToolResult.error("PERMISSION_DENIED", str(exc))
        except ValidationError as exc:
            return validation_error(exc)
        except ValueError as exc:
            return ToolResult.error("INVALID_STATE", str(exc))
        except Exception:
            # #697 (CWE-209): mask the unmapped cause, log it server-side.
            logger.exception("requirement.reactivate failed")
            return ToolResult.error("INTERNAL_ERROR", "An internal error occurred.")

        write_mcp_audit(
            ctx=auth_context,
            # #573: same op the REST pendant writes
            # (POST /requirements/{id}/reactivate/ -> WorkflowFacade.reactivate).
            operation="transition",
            entity_type="Requirement",
            entity_id=req_id,
            tool_name="requirement.reactivate",
            api_key=api_key,
        )
        return ToolResult.ok({"id": str(req_id), "status": result.new_state})

    # ------------------------------------------------------------------
    # requirement.release (ADR-028, #2233)
    # ------------------------------------------------------------------

    def _handle_release(
        self, *, params: dict[str, Any], auth_context: AuthContext, api_key: str
    ) -> ToolResult:
        """requirement.release — release one requirement (ADR-028)."""
        requirement_id = require_uuid(params, "requirement_id")
        try:
            change_reason = str(require_param(params, "change_reason"))
        except ValueError as exc:
            return ToolResult.error("VALIDATION_ERROR", str(exc))
        try:
            result = ReleaseService().release_requirement(
                requirement_id=requirement_id,
                ctx=auth_context,
                change_reason=change_reason,
            )
        except ReleaseStateError as exc:
            # REST answers 409 RELEASE_NOT_ALLOWED with the current/allowed
            # states in the message; keep the same code here.
            return ToolResult.error("RELEASE_NOT_ALLOWED", str(exc))
        except ReleaseTooLargeError as exc:
            return ToolResult.error("RELEASE_TOO_LARGE", str(exc))
        except ValidationError as exc:
            return validation_error(exc)
        except NotFoundError as exc:
            return ToolResult.error("NOT_FOUND", str(exc))
        except PermissionDeniedError as exc:
            return ToolResult.error("PERMISSION_DENIED", str(exc))
        write_mcp_audit(
            ctx=auth_context,
            operation="transition",
            entity_type="Requirement",
            entity_id=requirement_id,
            tool_name="requirement.release",
            api_key=api_key,
            details={"change_reason": change_reason},
        )
        return ToolResult.ok({"release": dict(result) if result else {}})

    # ------------------------------------------------------------------
    # requirement.decompose
    # ------------------------------------------------------------------

    def _handle_decompose(
        self, *, params: dict[str, Any], auth_context: AuthContext, api_key: str
    ) -> ToolResult:
        """requirement.decompose — AI-powered decomposition (LLM required)."""
        # ADR-L3-MC003-02: Early LLM check
        if not _check_llm_configured():
            return ToolResult.error(
                "LLM_NOT_CONFIGURED",
                "requirement.decompose requires an LLM provider. "
                "Set LLM_PROVIDER env variable.",
            )

        req_id = require_uuid(params, "requirement_id")

        try:
            result = self._service.decompose(
                requirement_id=req_id,
                ctx=auth_context,
            )
        except LlmNotConfiguredError:
            return ToolResult.error(
                "LLM_NOT_CONFIGURED",
                "LLM provider not configured for decomposition.",
            )
        except NotFoundError as exc:
            return ToolResult.error("NOT_FOUND", str(exc))
        except PermissionDeniedError as exc:
            return ToolResult.error("PERMISSION_DENIED", str(exc))

        write_mcp_audit(
            ctx=auth_context,
            operation="ai.decompose",
            entity_type="Requirement",
            entity_id=req_id,
            tool_name="requirement.decompose",
            api_key=api_key,
        )
        children = [
            {"id": str(c.id), "title": c.title, "description": c.description}
            for c in result.children
        ]
        payload: dict[str, Any] = {
            "parent_id": str(result.parent_id),
            "children": children,
        }
        if not children:
            # Issue #2000: the decomposition capability is registered as async
            # in the LLM router, so `children` is not populated in this call's
            # response -- the adapter hands back a task_id instead. Keep the
            # call a success but say so: a bare `children: []` is otherwise
            # indistinguishable from a broken pipeline. The cause-neutral code
            # and message must NOT claim the provider returned nothing or that
            # the requirement lacks detail (that would misinform every caller).
            # This is additive and distinct from the async task_id path.
            payload["degraded"] = True
            payload["degraded_reason"] = "NO_CHILDREN_DERIVED"
            payload["message"] = (
                "No child requirements are available from this call; the "
                "decomposition capability runs asynchronously — poll the task "
                "status or use the derivation flow."
            )
        return ToolResult.ok(payload)

    # ------------------------------------------------------------------
    # requirement.accept_decomposition
    # ------------------------------------------------------------------

    def _handle_accept_decomposition(
        self, *, params: dict[str, Any], auth_context: AuthContext, api_key: str
    ) -> ToolResult:
        """requirement.accept_decomposition — persist accepted preview drafts.

        Mirrors ``POST /api/v1/requirements/{id}/decompose-next-level/accept/``
        (#1368, W12b): the domain work is
        :meth:`AiDerivationService.persist_decomposed_requirements`, so this
        handler is transport only (ADR-01). Unknown keys inside a draft are
        rejected here, exactly as the REST view rejects them (#851); the value
        checks (empty title, batch cap) live in the service.

        No server-side human gate exists on the route, so an agent can already
        reach the same persisted state through
        ``ai_derivation.decompose_requirement_next_level(mode='write')``; this
        tool exposes the reviewed-drafts path, not a second capability.
        """
        from application.ai_derivation_service import AiDerivationService

        requirement_id = require_uuid(params, "id")
        drafts = accepted_drafts(params)

        result = AiDerivationService().persist_decomposed_requirements(
            auth_context, requirement_id=requirement_id, drafts=drafts
        )
        write_accepted_draft_audits(
            result=result,
            auth_context=auth_context,
            api_key=api_key,
            tool_name="requirement.accept_decomposition",
            details={"source_requirement_id": str(requirement_id)},
        )
        return ToolResult.ok(result)

    # ------------------------------------------------------------------
    # requirement.derive
    # ------------------------------------------------------------------

    def _handle_derive(
        self, *, params: dict[str, Any], auth_context: AuthContext, api_key: str
    ) -> ToolResult:
        """requirement.derive — derive a child requirement onto a mandatory
        ArchitectureElement (single-child decomposition, no LLM required)."""
        parent_id = require_uuid(params, "parent_requirement_id")
        architecture_element_id = require_uuid(params, "architecture_element_id")
        title = require_param(params, "title")
        description: str = params.get("description", "")

        try:
            result = self._service.derive_requirement(
                parent_requirement_id=parent_id,
                architecture_element_id=architecture_element_id,
                title=str(title),
                ctx=auth_context,
                description=description,
            )
        except NotFoundError as exc:
            return ToolResult.error("NOT_FOUND", str(exc))
        except ValidationError as exc:
            return validation_error(exc)
        except PermissionDeniedError as exc:
            return ToolResult.error("PERMISSION_DENIED", str(exc))

        if not result.children:
            # H-219: the service contract is "one child per derive" (it wraps a
            # single-child decompose), so an empty list is an internal
            # inconsistency, not a client error. Answer a structured error
            # instead of an IndexError the dispatcher would mask as INTERNAL_ERROR.
            logger.error(
                "requirement.derive returned no child requirement for parent=%s",
                parent_id,
            )
            return ToolResult.error(
                "INTERNAL_ERROR", "Derivation returned no child requirement."
            )
        child = result.children[0]
        write_mcp_audit(
            ctx=auth_context,
            operation="create",
            entity_type="Requirement",
            entity_id=child.id,
            tool_name="requirement.derive",
            api_key=api_key,
        )
        return ToolResult.ok({
            "requirement": {
                "id": str(child.id),
                "title": child.title,
                "description": child.description,
            },
            "parent_requirement_id": str(result.parent_id),
            "architecture_element_id": str(architecture_element_id),
            "trace_link_ids": [str(tl_id) for tl_id in result.trace_link_ids],
        })

    # ------------------------------------------------------------------
    # requirement.check_consistency
    # ------------------------------------------------------------------

    def _handle_check_consistency(
        self, *, params: dict[str, Any], auth_context: AuthContext, api_key: str
    ) -> ToolResult:
        """requirement.check_consistency — AI consistency check across a workspace.

        REQ-089: exposes the previously unreachable ``check_consistency``
        capability as a callable MCP tool. Delegates to the service, which
        forwards each requirement's title/content to the provider (REQ-046).
        Asynchronous — returns a ``task_id`` to poll via ``requirement`` status.
        """
        # ADR-L3-MC003-02: Early LLM check
        if not _check_llm_configured():
            return ToolResult.error(
                "LLM_NOT_CONFIGURED",
                "requirement.check_consistency requires an LLM provider. "
                "Set LLM_PROVIDER env variable.",
            )

        workspace_id = require_uuid(params, "workspace_id")

        try:
            result = self._service.check_consistency(workspace_id, auth_context)
        except LlmNotConfiguredError:
            return ToolResult.error(
                "LLM_NOT_CONFIGURED",
                "LLM provider not configured for consistency check.",
            )
        except NotFoundError as exc:
            return ToolResult.error("NOT_FOUND", str(exc))
        except PermissionDeniedError as exc:
            return ToolResult.error("PERMISSION_DENIED", str(exc))
        # #2312: no blanket ``except Exception`` here. It pre-empted the central
        # ``map_tool_exception`` seam, which already turns an unmapped cause into
        # the same CWE-209-masked INTERNAL_ERROR (``BaseToolGroup.execute_tool``)
        # while letting a typed refusal — e.g. the LLM capability gate — map to
        # its registered code instead of a server defect.

        write_mcp_audit(
            ctx=auth_context,
            operation="ai.check_consistency",
            entity_type="Workspace",
            entity_id=workspace_id,
            tool_name="requirement.check_consistency",
            api_key=api_key,
        )
        return ToolResult.ok({
            "workspace_id": str(workspace_id),
            "consistency_result": result,
        })

    # ------------------------------------------------------------------
    # requirement.check_consistency_status
    # ------------------------------------------------------------------

    def _handle_check_consistency_status(
        self, *, params: dict[str, Any], auth_context: AuthContext, api_key: str
    ) -> ToolResult:
        """requirement.check_consistency_status — poll a check_consistency task.

        GH-796: requirement.check_consistency returned a task_id with no way
        to ever retrieve the result (orphan task). Delegates to the service,
        which enforces tenant ownership of the task_id before proxying to
        the LlmAdapter's generic task-status query.
        """
        task_id = params.get("task_id")
        if not task_id or not isinstance(task_id, str):
            return ToolResult.error(
                "INVALID_PARAMS", "task_id is required and must be a string."
            )

        try:
            result = self._service.get_consistency_status(task_id, auth_context)
        except NotFoundError as exc:
            return ToolResult.error("NOT_FOUND", str(exc))
        except PermissionDeniedError as exc:
            return ToolResult.error("PERMISSION_DENIED", str(exc))
        except Exception:
            # #697 (CWE-209): mask the unmapped cause, log it server-side.
            logger.exception("requirement.check_consistency_status failed")
            return ToolResult.error("INTERNAL_ERROR", "An internal error occurred.")

        return ToolResult.ok(result)

    # ------------------------------------------------------------------
    # requirement.validate
    # ------------------------------------------------------------------

    def _handle_validate(
        self, *, params: dict[str, Any], auth_context: AuthContext, api_key: str
    ) -> ToolResult:
        """requirement.validate — AI-powered validation (LLM required)."""
        # ADR-L3-MC003-02: Early LLM check
        if not _check_llm_configured():
            return ToolResult.error(
                "LLM_NOT_CONFIGURED",
                "requirement.validate requires an LLM provider. "
                "Set LLM_PROVIDER env variable.",
            )

        req_id = require_uuid(params, "requirement_id")

        # REQ-089: route through the service's content-bearing entry point.
        # RequirementService.validate_requirement fetches the requirement and
        # forwards its title/description to the provider (REQ-046) instead of
        # this tool calling validate_artifact() with an ID only.
        try:
            validation_result = self._service.validate_requirement(
                req_id, auth_context
            )
        except LlmNotConfiguredError:
            return ToolResult.error(
                "LLM_NOT_CONFIGURED",
                "LLM provider not configured for validation.",
            )
        except NotFoundError as exc:
            return ToolResult.error("NOT_FOUND", str(exc))
        except PermissionDeniedError as exc:
            return ToolResult.error("PERMISSION_DENIED", str(exc))
        except Exception:
            # #697 (CWE-209): mask the unmapped cause, log it server-side.
            logger.exception("requirement.validate failed")
            return ToolResult.error("INTERNAL_ERROR", "An internal error occurred.")

        write_mcp_audit(
            ctx=auth_context,
            operation="ai.validate",
            entity_type="Requirement",
            entity_id=req_id,
            tool_name="requirement.validate",
            api_key=api_key,
        )
        return ToolResult.ok({
            "requirement_id": str(req_id),
            "validation_result": validation_result,
        })

    # ------------------------------------------------------------------
    # requirement.acceptance_criteria.get / set / check (#1288)
    # ------------------------------------------------------------------

    def _handle_acceptance_criteria_get(
        self, *, params: dict[str, Any], auth_context: AuthContext, api_key: str
    ) -> ToolResult:
        """requirement.acceptance_criteria.get — read all criteria, or one by index."""
        req_id = require_uuid(params, "id")
        index = params.get("index")
        try:
            if index is None:
                criteria = self._service.list_acceptance_criteria(req_id, auth_context)
                return ToolResult.ok({"criteria": criteria, "total": len(criteria)})
            return ToolResult.ok(
                self._service.get_acceptance_criterion(req_id, auth_context, int(index))
            )
        except NotFoundError as exc:
            return ToolResult.error("NOT_FOUND", str(exc))
        except PermissionDeniedError as exc:
            return ToolResult.error("PERMISSION_DENIED", str(exc))
        except (ValidationError, ValueError) as exc:
            return ToolResult.error("VALIDATION_ERROR", str(exc))

    def _handle_acceptance_criteria_set(
        self, *, params: dict[str, Any], auth_context: AuthContext, api_key: str
    ) -> ToolResult:
        """requirement.acceptance_criteria.set — replace the whole criteria list."""
        # #1357 security review (HIGH): same guard as requirement.suggest_level —
        # an undeclared ``workspace_id`` would let the dispatch shortcut scope
        # fence and RBAC to the caller's own workspace while this handler still
        # writes the (foreign) requirement named by ``id``.
        reject_unknown_params(
            params,
            allowed=self.schema_param_names("requirement.acceptance_criteria.set"),
            tool_name="requirement.acceptance_criteria.set",
        )
        req_id = require_uuid(params, "id")
        criteria = params.get("criteria")
        if not isinstance(criteria, list):
            return ToolResult.error(
                "VALIDATION_ERROR", "Parameter 'criteria' must be a list."
            )
        try:
            result = self._service.set_acceptance_criteria(
                req_id,
                auth_context,
                criteria,
                change_reason=params.get("change_reason"),
            )
        except NotFoundError as exc:
            return ToolResult.error("NOT_FOUND", str(exc))
        except ValidationError as exc:
            return validation_error(exc)
        except PermissionDeniedError as exc:
            return ToolResult.error("PERMISSION_DENIED", str(exc))
        write_mcp_audit(
            ctx=auth_context,
            operation="update",
            entity_type="Requirement",
            entity_id=req_id,
            tool_name="requirement.acceptance_criteria.set",
            api_key=api_key,
        )
        return ToolResult.ok(result)

    def _handle_acceptance_criteria_check(
        self, *, params: dict[str, Any], auth_context: AuthContext, api_key: str
    ) -> ToolResult:
        """requirement.acceptance_criteria.check — check off one criterion by index."""
        # #1357 security review (HIGH): same guard as its ``set`` sibling —
        # an undeclared ``workspace_id`` must not reopen the fence bypass.
        reject_unknown_params(
            params,
            allowed=self.schema_param_names("requirement.acceptance_criteria.check"),
            tool_name="requirement.acceptance_criteria.check",
        )
        req_id = require_uuid(params, "id")
        if "index" not in params:
            return ToolResult.error(
                "VALIDATION_ERROR", "Parameter 'index' is required for a check."
            )
        try:
            index = int(params["index"])
        except (TypeError, ValueError):
            return ToolResult.error(
                "VALIDATION_ERROR", "Parameter 'index' must be an integer."
            )
        try:
            result = self._service.update_acceptance_criterion(
                req_id,
                auth_context,
                index,
                text=params.get("text"),
                fulfilled=params.get("fulfilled"),
                evidence_ref=params.get("evidence_ref"),
                change_reason=params.get("change_reason"),
            )
        except NotFoundError as exc:
            return ToolResult.error("NOT_FOUND", str(exc))
        except ValidationError as exc:
            return validation_error(exc)
        except PermissionDeniedError as exc:
            return ToolResult.error("PERMISSION_DENIED", str(exc))
        write_mcp_audit(
            ctx=auth_context,
            operation="update",
            entity_type="Requirement",
            entity_id=req_id,
            tool_name="requirement.acceptance_criteria.check",
            api_key=api_key,
        )
        return ToolResult.ok(result)

    # ------------------------------------------------------------------
    # requirement.suggest_level (#1289)
    # ------------------------------------------------------------------

    def _handle_suggest_level(
        self, *, params: dict[str, Any], auth_context: AuthContext, api_key: str
    ) -> ToolResult:
        """requirement.suggest_level — persist a level suggestion (never silent)."""
        from application.requirement_level_service import RequirementLevelService

        # #1357 security review (HIGH): reject an undeclared ``workspace_id``
        # (or any extra key) before any read/mutation. The dispatch gate
        # short-circuits to a caller-supplied ``workspace_id`` and never
        # resolves the object's real workspace, so accepting it here would let
        # a key fenced to workspace A propose against a requirement in B.
        # Rejecting the undeclared parameter forces object-derived resolution
        # in the gate (mirrors the B-01 guards in comment/suggestion).
        reject_unknown_params(
            params,
            allowed=self.schema_param_names("requirement.suggest_level"),
            tool_name="requirement.suggest_level",
        )
        req_id = require_uuid(params, "id")
        try:
            suggestion = RequirementLevelService().propose_level(req_id, auth_context)
        except NotFoundError as exc:
            return ToolResult.error("NOT_FOUND", str(exc))
        except ProducerContextRequiredError as exc:
            return ToolResult.error("CONFLICT", str(exc))
        except ValidationError as exc:
            return validation_error(exc)
        except PermissionDeniedError as exc:
            return ToolResult.error("PERMISSION_DENIED", str(exc))
        return ToolResult.ok({"suggestion": suggestion})


__all__ = ["RequirementsToolGroup"]
