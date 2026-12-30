"""
COMP-MC-004 ArchitectureToolGroup — 5 architecture.* MCP tools.

leaf_id : COMP-MC-004
req_id  : REQ-L2-MC-002 (5 Architecture Tools),
          REQ-L2-MC-009 (direct ApplicationService access),
          REQ-L2-MC-012 (MCP audit trail)

Tools implemented:
  architecture.get      — fetch single ArchitectureElement by ID
  architecture.query    — list ArchitectureElements with optional workspace filter
  architecture.create   — create a new ArchitectureElement (write, audited)
  architecture.update   — update an ArchitectureElement (write, audited)
  architecture.link     — create a TraceLink between arch element and target (write, audited)

Interface contracts implemented:
  IF-MC-INT-003  — inbound: execute_tool(tool_name, params, auth_context) -> ToolResult
  IF-MC-EXT-OUT-003 — outbound: ApplicationService (ArchitectureService, TraceLinkService)

Architecture:
  docs/se/L1/Gesamtsystem/L2/McpServerSystem/Components/
    COMP-MC-004_ArchitectureToolGroup/
      L3_COMP-MC-004_ArchitectureToolGroup_Architecture.md

ADR-L3-MC004-01: TraceLink via separate create_trace_link call.
ADR-L3-MC004-02: Dedicated handler method per tool.
ADR-L3-MC004-03: link_type validated server-side against the resolved,
                  workspace-scoped link-type catalog (no fixed set here).
"""
from __future__ import annotations

import logging
from typing import Any
from uuid import UUID

from application.services import (
    ArchitectureService,
    NotFoundError,
    OptimisticLockError,
    PermissionDeniedError,
    TraceLinkService,
    ValidationError,
)
from auth_tenancy.context import AuthContext
from application.base import ReleaseStateError, ReleaseTooLargeError
from application.release_service import ReleaseService
from mcp_server.protocol_handler import ToolResult
from mcp_server.tools.base import (
    coerce_bool,
    BaseToolGroup,
    artifact_custom_fields,
    mcp_audit_handoff,
    optional_uuid,
    require_param,
    require_uuid,
    resolve_engine_status,
    resolve_status_map,
    soft_delete_reason,
    soft_delete_reason_properties,
    validate_artifact_write,
    workspace_query_required,
    validation_error,
    write_mcp_audit,
)
from mcp_server.tools.system_fields import (
    SYSTEM_FIELD_SCHEMA,
    add_system_fields,
    apply_system_fields,
    system_field_values,
)
from application.reaction_rules.writes import (
    rule_write,
    sent_names,
)

logger = logging.getLogger(__name__)


def _arch_el_to_dict(
    el: Any, status_map: dict[str, str] | None = None
) -> dict[str, Any]:
    """Serialise an ArchitectureElement ORM object to a dict.

    Pass a pre-batched *status_map* (:func:`resolve_status_map`) from list-shaped
    handlers so a page of N elements resolves its ``status`` in one engine query
    instead of N. On the single-item paths it stays ``None`` and
    :func:`resolve_engine_status` keeps its per-item fallback behaviour.
    """
    result: dict[str, Any] = {
        "id": str(el.id),
        # Epic #934 WS1: ``uid`` is a visible read-only attribute on the
        # ArchitectureElement definition (the REST serializer returns it); the
        # MCP projection omitted it.
        "uid": getattr(el, "uid", None),
        "title": el.title,
        "description": el.description,
        "element_type": el.element_type,
        "version": el.version,
        "parent_id": str(el.parent_id) if getattr(el, "parent_id", None) else None,
    }
    # REQ-L2-AS-037 / Epic #934 WS1: the SE classification attributes
    # (asil_level, make_or_buy) and the extended custom_fields map must be
    # readable — the create used to accept/drop them and the read omitted them.
    result["asil_level"] = getattr(el, "asil_level", None)
    result["make_or_buy"] = getattr(el, "make_or_buy", None)
    # Epic #934 WS1: ``status`` is a visible system attribute on every
    # bootstrapped definition (``editable="workflow"``). The REST
    # ``ArchitectureElementSerializer`` already resolves it from the workflow
    # engine; the MCP projection omitted it, so the read-back could not satisfy
    # the Attribute Usability Contract's R check (class ``SYSTEM``).
    result["status"] = resolve_engine_status(
        "ArchitectureElement", el.id, status_map=status_map
    )
    result["custom_fields"] = artifact_custom_fields(el)
    if hasattr(el, "artifact") and el.artifact:
        result["workspace_id"] = str(el.artifact.workspace_id)
        # Expose the backing Artifact id so callers can resolve
        # requirement_bundle.export's item-level 'found_under_element_id'
        # (which is this same artifact_id, not an ArchitectureElement id).
        # Restores parity with ArchitectureElementSerializer
        # (rest_api/serializers.py), which already exposes artifact_id via a
        # read-only UUIDField.
        result["artifact_id"] = str(el.artifact_id)
    # Attribut v3 WS2 (#936): Artifact-level system fields, actor wire form.
    add_system_fields(result, el)
    return result


class ArchitectureToolGroup(BaseToolGroup):
    """COMP-MC-004 — Architecture tool group (11 tools)."""

    _TOOL_MAP = {
        "architecture.get": "_handle_get",
        "architecture.query": "_handle_query",
        "architecture.create": "_handle_create",
        "architecture.update": "_handle_update",
        "architecture.link": "_handle_link",
        "architecture.outdate": "_handle_outdate",
        # #2334: REST DELETE parity; same soft-delete service as
        # architecture.outdate
        # (`ArchitectureService.delete_architecture_element`).
        "architecture.delete": "_handle_outdate",
        "architecture.reactivate": "_handle_reactivate",
        "architecture.release": "_handle_release",
        # SysEng 2.0 N1 — Draft-Staging copilot (§3.1). generate = no DB write;
        # commit = single-transaction persist + SE-Auditor verification.
        "architecture.decompose": "_handle_decompose",
        "architecture.decompose_commit": "_handle_decompose_commit",
    }

    _TOOL_SCHEMAS = [
        {
            "name": "architecture.get",
            "description": "Fetch a single ArchitectureElement by ID.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "id": {"type": "string", "description": "UUID of the architecture element."},
                },
                "required": ["id"],
            },
        },
        {
            "name": "architecture.query",
            "description": "List ArchitectureElements in a workspace.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "workspace_id": {"type": "string", "description": "UUID of the workspace."},
                    "include_outdated": {
                        "type": "boolean",
                        "description": "If true, include outdated (soft-deleted) elements. Defaults to false.",
                    },
                },
                "required": workspace_query_required(),
            },
        },
        {
            "name": "architecture.create",
            "description": "Create a new ArchitectureElement (write, audited).",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "workspace_id": {"type": "string", "description": "UUID of the target workspace."},
                    "title": {"type": "string", "description": "Element title."},
                    "description": {"type": "string", "description": "Element description."},
                    "element_type": {
                        "type": "string",
                        "description": "Element type (default 'component').",
                    },
                    "parent_id": {
                        "type": "string",
                        "description": (
                            "Optional UUID of the parent ArchitectureElement. "
                            "If omitted, a root element is created (subject to "
                            "the workspace's single-root invariant I5). If "
                            "provided, the new element is attached as a child "
                            "of that element (invariants I1/I3 apply)."
                        ),
                    },
                    "asil_level": {
                        "type": "string",
                        "description": "Functional-safety ASIL level (REQ-L3-RF004-004).",
                    },
                    "make_or_buy": {
                        "type": "string",
                        "description": "Make-or-buy decision (REQ-L3-RF004-004).",
                    },
                    "custom_fields": {
                        "type": "object",
                        "additionalProperties": True,
                        "description": (
                            "Extended user-defined attributes (flat key/value "
                            "map) defined by this workspace's attribute definition."
                        ),
                    },
                    # Attribut v3 WS2 (#936): Artifact-level system fields.
                    **SYSTEM_FIELD_SCHEMA,
                },
                "required": ["workspace_id", "title"],
            },
        },
        {
            "name": "architecture.update",
            "description": "Update an ArchitectureElement (write, audited).",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "id": {"type": "string", "description": "UUID of the architecture element."},
                    "expected_version": {
                        "type": "integer",
                        "description": "Expected version for optimistic locking.",
                    },
                    "data": {
                        "type": "object",
                        "description": (
                            "Fields to update (title, description, element_type, "
                            "asil_level, make_or_buy, custom_fields, "
                            "expected_version, parent_id). 'parent_id' is optional: "
                            "omit it to leave the current parent unchanged, set it "
                            "to a UUID to re-parent, or set it to null to detach "
                            "the element to root (subject to invariants I1/I3/I5)."
                        ),
                        "properties": {
                            "title": {"type": "string"},
                            "description": {"type": "string"},
                            "element_type": {"type": "string"},
                            "asil_level": {"type": "string"},
                            "make_or_buy": {"type": "string"},
                            "custom_fields": {
                                "type": "object",
                                "additionalProperties": True,
                                "description": (
                                    "Extended user-defined attributes (flat "
                                    "key/value map). Replaces the stored map."
                                ),
                            },
                            "parent_id": {"type": ["string", "null"]},
                            "expected_version": {"type": "integer"},
                            # Attribut v3 WS2 (#936): Artifact-level system
                            # fields are applied through the gateway.
                            **SYSTEM_FIELD_SCHEMA,
                        },
                    },
                },
                "required": ["id"],
            },
        },
        {
            "name": "architecture.link",
            "description": "Create a TraceLink between an architecture element and a target (write, audited).",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "arch_id": {"type": "string", "description": "UUID of the source architecture element."},
                    "target_id": {"type": "string", "description": "UUID of the link target."},
                    "link_type": {
                        "type": "string",
                        # Deliberately NOT an enum, identical treatment to
                        # traceability.create_link (cross_cutting.py): the
                        # catalog is tenant- and workspace-configurable, so a
                        # published enum would make the tools/list manifest
                        # tenant-specific and break the "manifest built once"
                        # model. Validation happens server-side against the
                        # resolved catalog and the error lists the valid
                        # values; call link_type.list to discover them.
                        "description": (
                            "TraceLink type key. Call link_type.list for the "
                            "values this workspace accepts and their allowed "
                            "source/target artifact types."
                        ),
                    },
                },
                "required": ["arch_id", "target_id", "link_type"],
            },
        },
        {
            "name": "architecture.outdate",
            "description": "Soft-delete an ArchitectureElement via the workflow engine's outdate escape hatch (write).",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "id": {"type": "string", "description": "UUID of the architecture element."},
                    **soft_delete_reason_properties(),
                },
                "required": ["id"],
            },
        },
        {
            "name": "architecture.delete",
            "description": (
                "Soft-delete an ArchitectureElement (write) — the MCP twin of "
                "DELETE /api/v1/architecture/{id}/. Alias of "
                "architecture.outdate: the row is kept as outdated and "
                "architecture.reactivate restores it."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "id": {"type": "string", "description": "UUID of the architecture element."},
                    **soft_delete_reason_properties(),
                },
                "required": ["id"],
            },
        },
        {
            "name": "architecture.reactivate",
            "description": "Restore an outdated ArchitectureElement to its previous state (write).",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "id": {"type": "string", "description": "UUID of the architecture element."},
                },
                "required": ["id"],
            },
        },
        {
            "name": "architecture.release",
            "description": (
                "Release an architecture element, all its descendants and every "
                "requirement allocated to them (write, audited) — the ADR-028 "
                "cascade. Every affected item is validated before the first "
                "transition, so a rejected request changes nothing. A "
                "non-releasable state answers RELEASE_NOT_ALLOWED; a cascade "
                "too large for a request thread answers RELEASE_TOO_LARGE."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "element_id": {
                        "type": "string",
                        "description": "UUID of the ArchitectureElement to release.",
                    },
                    "change_reason": {
                        "type": "string",
                        "description": "Required rationale recorded on the transitions.",
                    },
                },
                "required": ["element_id", "change_reason"],
            },
        },
        {
            "name": "architecture.decompose",
            "description": (
                "SysEng 2.0 N1: generate a non-persistent decomposition draft "
                "for an ArchitectureElement (child elements + derived "
                "requirements + internal trace links). The AI decides how "
                "many children and levels are justified by the content; "
                "max_breadth and max_depth are optional upper bounds that "
                "override the workspace's configured caps for this call "
                "only. Review the returned draft, then persist it via "
                "architecture.decompose_commit. Available only in "
                "standard/extended rigor."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "element_id": {
                        "type": "string",
                        "description": "UUID of the ArchitectureElement (Subsystem) to decompose.",
                    },
                    "max_breadth": {
                        "type": "integer",
                        "description": (
                            "Upper bound on child elements per level (the AI "
                            "decides the actual number); omit to use the "
                            "workspace's configured max_breadth (factory "
                            "default 5). Always hard-capped at 10 regardless "
                            "of what is requested."
                        ),
                    },
                    "max_depth": {
                        "type": "integer",
                        "description": (
                            "Upper bound on recursion depth (the AI decides "
                            "the actual number of levels); omit to use the "
                            "workspace's configured max_depth (factory "
                            "default 3). Always hard-capped at 4 regardless "
                            "of what is requested."
                        ),
                    },
                },
                "required": ["element_id"],
            },
        },
        {
            "name": "architecture.decompose_commit",
            "description": (
                "SysEng 2.0 N1: commit a reviewed decomposition draft in one "
                "transaction. Rolls back entirely if any part fails or the "
                "result violates ARCH-003/TRACE-P4/P5 (write, audited)."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "draft": {
                        "type": "object",
                        "description": "The draft object returned by architecture.decompose.",
                    },
                },
                "required": ["draft"],
            },
        },
    ]

    def __init__(
        self,
        service: ArchitectureService | None = None,
        trace_service: TraceLinkService | None = None,
    ) -> None:
        self._service = service or ArchitectureService()
        self._trace_service = trace_service or TraceLinkService()

    # ------------------------------------------------------------------
    # architecture.get
    # ------------------------------------------------------------------

    def _handle_get(
        self, *, params: dict[str, Any], auth_context: AuthContext, api_key: str
    ) -> ToolResult:
        """architecture.get — fetch a single ArchitectureElement by UUID."""
        arch_id = require_uuid(params, "id")
        try:
            el = self._service.get_architecture_element(arch_id, auth_context)
        except NotFoundError as exc:
            return ToolResult.error("NOT_FOUND", str(exc))
        except PermissionDeniedError as exc:
            return ToolResult.error("PERMISSION_DENIED", str(exc))
        return ToolResult.ok({"architecture_element": _arch_el_to_dict(el)})

    # ------------------------------------------------------------------
    # architecture.query
    # ------------------------------------------------------------------

    def _handle_query(
        self, *, params: dict[str, Any], auth_context: AuthContext, api_key: str
    ) -> ToolResult:
        """architecture.query — list ArchitectureElements by workspace."""
        workspace_id = optional_uuid(params, "workspace_id")
        if not workspace_id:
            return ToolResult.error(
                "VALIDATION_ERROR",
                "Parameter 'workspace_id' is required for architecture.query.",
            )
        include_outdated = coerce_bool(params.get("include_outdated", False))
        try:
            elements = self._service.list_architecture_elements(
                workspace_id, auth_context, include_deleted=include_outdated
            )
        except PermissionDeniedError as exc:
            return ToolResult.error("PERMISSION_DENIED", str(exc))
        # Batch-resolve status for the whole page in one query instead of one
        # engine lookup per row (N+1 avoidance -- mirrors requirements/tests/
        # goals/interview and rest_api/mixins/workflow_state.py's rationale).
        status_map = resolve_status_map(
            "ArchitectureElement", [el.id for el in elements]
        )
        return ToolResult.ok({
            "architecture_elements": [
                _arch_el_to_dict(el, status_map) for el in elements
            ],
            "count": len(elements),
        })

    # ------------------------------------------------------------------
    # architecture.create
    # ------------------------------------------------------------------

    def _handle_create(
        self, *, params: dict[str, Any], auth_context: AuthContext, api_key: str
    ) -> ToolResult:
        """architecture.create — create a new ArchitectureElement (write, audited)."""
        title = require_param(params, "title")
        workspace_id = require_uuid(params, "workspace_id")
        description: str = params.get("description", "")
        element_type: str = params.get("element_type", "component")
        parent_id = optional_uuid(params, "parent_id")
        # Epic #934 WS1: these writable defined attributes were silently
        # dropped here even though ArchitectureService already accepted them.
        asil_level = params.get("asil_level")
        make_or_buy = params.get("make_or_buy")
        custom_fields = params.get("custom_fields")

        # Ledger gap #1 / issue #881: same central gate as
        # ArchitectureElementViewSet.create.
        definition_error = validate_artifact_write(
            auth_context, "ArchitectureElement", workspace_id, dict(params), None
        )
        if definition_error is not None:
            return definition_error

        try:
            # Codeberg #313: suppress create_architecture_element's single
            # internal _audit() call for the same entity — write_mcp_audit
            # below is the sole entry.
            with rule_write(sent=sent_names(params)):
                with mcp_audit_handoff():
                    el = self._service.create_architecture_element(
                        workspace_id=workspace_id,
                        title=str(title),
                        ctx=auth_context,
                        description=description,
                        element_type=element_type,
                        parent_id=parent_id,
                        asil_level=asil_level,
                        make_or_buy=make_or_buy,
                        custom_fields=custom_fields,
                    )
                # Attribut v3 WS2 (#936): owner/reporter/priority live on Artifact.
                apply_system_fields(
                    "ArchitectureElement",
                    el,
                    system_field_values(params),
                    auth_context,
                )
        except NotFoundError as exc:
            return ToolResult.error("NOT_FOUND", str(exc))
        except ValidationError as exc:
            return validation_error(exc)
        except PermissionDeniedError as exc:
            return ToolResult.error("PERMISSION_DENIED", str(exc))

        write_mcp_audit(
            ctx=auth_context,
            operation="create",
            entity_type="ArchitectureElement",
            entity_id=el.id,
            tool_name="architecture.create",
            api_key=api_key,
        )
        return ToolResult.ok({"architecture_element": _arch_el_to_dict(el)})

    # ------------------------------------------------------------------
    # architecture.update
    # ------------------------------------------------------------------

    def _handle_update(
        self, *, params: dict[str, Any], auth_context: AuthContext, api_key: str
    ) -> ToolResult:
        """architecture.update — update an ArchitectureElement (write, audited)."""
        arch_id = require_uuid(params, "id")
        data: dict[str, Any] = params.get("data") or {}
        # expected_version is required for optimistic locking
        if "expected_version" in data:
            expected_version = data.get("expected_version")
        elif "expected_version" in params:
            expected_version = params.get("expected_version")
        else:
            expected_version = 1  # fallback for agents not tracking versions

        try:
            expected_version = int(expected_version)
        except (TypeError, ValueError):
            return ToolResult.error("VALIDATION_ERROR", "'expected_version' must be an integer.")

        # REQ-L1-044: 'parent_id' is optional and tri-state — distinguish
        # "omitted" (leave current parent unchanged) from "set to null"
        # (detach to root), matching the REST partial_update contract.
        update_kwargs: dict[str, Any] = {}
        if "parent_id" in data:
            raw_parent_id = data["parent_id"]
            if raw_parent_id is None:
                update_kwargs["parent_id"] = None
            else:
                try:
                    update_kwargs["parent_id"] = UUID(str(raw_parent_id))
                except (ValueError, AttributeError):
                    return ToolResult.error(
                        "VALIDATION_ERROR",
                        f"Parameter 'parent_id' is not a valid UUID: '{raw_parent_id}'",
                    )

        try:
            # Ledger gap #1 / issue #881: same central gate as
            # ArchitectureElementViewSet.partial_update. workspace_id is not
            # part of this tool's params, so it is resolved via a lookup
            # first (mirrors architecture.outdate's own resolution).
            existing_el = self._service.get_architecture_element(arch_id, auth_context)
            # Attribut v3 WS2 (#936): owner/reporter/priority live on Artifact
            # (nested under `data` for this group) and must be part of the
            # definition gate, not only of the post-call gateway write.
            system_values = system_field_values(data)
            changed_fields = {
                name: data[name]
                for name in (
                    "title",
                    "description",
                    "element_type",
                    "parent_id",
                    "asil_level",
                    "make_or_buy",
                    "custom_fields",
                )
                if name in data
            }
            changed_fields.update(system_values)
            definition_error = validate_artifact_write(
                auth_context,
                "ArchitectureElement",
                getattr(getattr(existing_el, "artifact", None), "workspace_id", None),
                changed_fields,
                {"__exists__": True},
            )
            if definition_error is not None:
                return definition_error

            # Only forward optional attributes the caller actually sent: the
            # service uses `_UNSET` sentinels, so an absent key must not clear
            # the stored value.
            for optional_name in ("asil_level", "make_or_buy", "custom_fields"):
                if optional_name in data:
                    update_kwargs[optional_name] = data[optional_name]
            # #2518 (H-218): same rule for the core fields. They used to be
            # forwarded via ``data.get(...)``, which sends ``None`` for an
            # absent key; the service reads ``None`` as "keep the stored
            # value", so an omission and an explicit null were indistinguishable
            # and a partial update could never address them deliberately.
            for core_name in ("title", "description", "element_type"):
                if core_name in data:
                    update_kwargs[core_name] = data[core_name]

            # Codeberg #313: suppress update_architecture_element's single
            # internal _audit() call for the same entity — write_mcp_audit
            # below is the sole entry.
            with rule_write(sent=sent_names(data)):
                with mcp_audit_handoff():
                    el = self._service.update_architecture_element(
                        arch_el_id=arch_id,
                        ctx=auth_context,
                        expected_version=expected_version,
                        **update_kwargs,
                    )
                # Attribut v3 WS2 (#936): owner/reporter/priority live on Artifact;
                # the nested `data` object carries them for this tool group.
                apply_system_fields(
                    "ArchitectureElement", el, system_values, auth_context
                )
        except NotFoundError as exc:
            return ToolResult.error("NOT_FOUND", str(exc))
        except OptimisticLockError as exc:
            return ToolResult.error("VALIDATION_ERROR", f"Version conflict: {exc}")
        except ValidationError as exc:
            return validation_error(exc)
        except PermissionDeniedError as exc:
            return ToolResult.error("PERMISSION_DENIED", str(exc))

        write_mcp_audit(
            ctx=auth_context,
            operation="update",
            entity_type="ArchitectureElement",
            entity_id=el.id,
            tool_name="architecture.update",
            api_key=api_key,
        )
        return ToolResult.ok({"architecture_element": _arch_el_to_dict(el)})

    # ------------------------------------------------------------------
    # architecture.link
    # ------------------------------------------------------------------

    def _handle_link(
        self, *, params: dict[str, Any], auth_context: AuthContext, api_key: str
    ) -> ToolResult:
        """architecture.link — create TraceLink between arch element and target.

        ADR-L3-MC004-01: TraceLink is created via TraceLinkService, not as
        an update to ArchitectureElement itself.
        ADR-L3-MC004-03: link_type is validated by the workspace catalog.
        """
        arch_id = require_uuid(params, "arch_id")
        target_id = require_uuid(params, "target_id")
        link_type = require_param(params, "link_type")

        # The fixed-set pre-check that used to live here
        # (`link_type not in MANUAL_LINK_TYPES`) was removed, same treatment
        # Task 21 gave traceability.create_link: a hardcoded gate silently
        # rejects tenant-invented custom types before they ever reach the
        # real, workspace-aware validation. create_trace_link's catalog check
        # (unknown/inactive/not-manual/disallowed-pair — including the
        # reconciler-owned 'diagram-ref') is the sole validation authority
        # now; it already raises ValidationError, caught right below.
        try:
            # Codeberg #313: suppress create_trace_link's single internal
            # _audit() call for the same TraceLink — write_mcp_audit below
            # is the sole entry.
            with mcp_audit_handoff():
                trace_link = self._trace_service.create_trace_link(
                    source_id=arch_id,
                    target_id=target_id,
                    link_type=link_type,
                    ctx=auth_context,
                )
        except NotFoundError as exc:
            return ToolResult.error("NOT_FOUND", str(exc))
        except ValidationError as exc:
            return validation_error(exc)
        except PermissionDeniedError as exc:
            return ToolResult.error("PERMISSION_DENIED", str(exc))

        if not hasattr(trace_link, "id") or trace_link.id is None:
            return ToolResult.error("INTERNAL_ERROR", "Trace link creation returned no id.")
        trace_link_id = str(trace_link.id)

        # Issue #2007: ``arch_id``/``target_id`` are business-entity ids; the
        # persisted TraceLink stores the backing Artifact ids. Mirroring the
        # traceability.create_link fix (#264), report both so the success is
        # verifiable against traceability.query and no caller has to guess
        # which id kind ``source_id``/``target_id`` carry. The existing keys
        # keep their meaning (raw input) for backwards compatibility.
        resolved_source_id = str(getattr(trace_link, "source_id", arch_id))
        resolved_target_id = str(getattr(trace_link, "target_id", target_id))

        write_mcp_audit(
            ctx=auth_context,
            operation="create",
            entity_type="TraceLink",
            entity_id=UUID(trace_link_id),
            tool_name="architecture.link",
            api_key=api_key,
            details={
                "source_id": str(arch_id),
                "target_id": str(target_id),
                "link_type": link_type,
            },
        )
        return ToolResult.ok({
            "trace_link": {
                "id": trace_link_id,
                "source_id": str(arch_id),
                "target_id": str(target_id),
                "link_type": link_type,
                # Artifact-level endpoints as actually persisted (#2007).
                "source_artifact_id": resolved_source_id,
                "target_artifact_id": resolved_target_id,
            }
        })

    # ------------------------------------------------------------------
    # architecture.outdate
    # ------------------------------------------------------------------

    def _handle_outdate(
        self, *, params: dict[str, Any], auth_context: AuthContext, api_key: str
    ) -> ToolResult:
        """architecture.outdate — soft-delete through ArchitectureService (write, audited).

        P1.10: routed through
        ``ArchitectureService.delete_architecture_element`` — the same call
        REST's ``DELETE /api/v1/architecture/{id}/`` makes — instead of the raw
        ``workflow.services.outdate`` escape hatch, which ignores its ``reason``
        argument since Phase 4. The service enforces the item-level write rule
        (#1716) and writes the ``AuditEntry`` carrying the resolved reason.
        """
        arch_id = require_uuid(params, "id")
        reason: str = soft_delete_reason(params)

        try:
            el = self._service.get_architecture_element(arch_id, auth_context)
        except NotFoundError as exc:
            return ToolResult.error("NOT_FOUND", str(exc))
        except PermissionDeniedError as exc:
            return ToolResult.error("PERMISSION_DENIED", str(exc))

        # Preset gate: unlike Requirement/StakeholderNeed, the architecture
        # service's delete does not consult the workspace's change_reason
        # policy, so the MCP surface enforces it here rather than let a
        # mandated reason go unrecorded (§7.2 of docs/api/MCP-SURFACE.md).
        from application.preset_policy_service import get_preset_policy_service

        if not reason and get_preset_policy_service().is_change_reason_required(
            str(el.artifact.workspace_id)
        ):
            return ToolResult.error(
                "VALIDATION_ERROR", "change_reason is required by preset policy."
            )

        # Domain errors are mapped centrally by BaseToolGroup.execute_tool.
        self._service.delete_architecture_element(
            arch_id, auth_context, change_reason=reason
        )

        write_mcp_audit(
            ctx=auth_context,
            # #626: reuse "delete", the REST pendant for a soft-delete (was
            # the undeclared "outdate", silently rejected by full_clean()).
            operation="delete",
            entity_type="ArchitectureElement",
            entity_id=arch_id,
            tool_name="architecture.outdate",
            api_key=api_key,
            # REQ-L2-MC-012 provenance the domain entry does not carry; the
            # resolved reason rides along for audit-trail comparability.
            details={"change_reason": reason},
        )
        return ToolResult.ok({"id": str(arch_id), "status": "outdated"})

    # ------------------------------------------------------------------
    # architecture.reactivate
    # ------------------------------------------------------------------

    def _handle_reactivate(
        self, *, params: dict[str, Any], auth_context: AuthContext, api_key: str
    ) -> ToolResult:
        """architecture.reactivate — restore a previously outdated ArchitectureElement (write, audited)."""
        arch_id = require_uuid(params, "id")

        try:
            el = self._service.get_architecture_element(arch_id, auth_context, include_deleted=True)
        except NotFoundError as exc:
            return ToolResult.error("NOT_FOUND", str(exc))
        except PermissionDeniedError as exc:
            return ToolResult.error("PERMISSION_DENIED", str(exc))

        from workflow.services import reactivate

        try:
            result = reactivate(
                item_id=arch_id,
                item_type="ArchitectureElement",
                workspace_id=el.artifact.workspace_id,
                ctx=auth_context,
            )
        except ValidationError as exc:
            return validation_error(exc)
        except ValueError as exc:
            return ToolResult.error("INVALID_STATE", str(exc))

        write_mcp_audit(
            ctx=auth_context,
            # #626: reuse "transition" (was the undeclared "reactivate",
            # silently rejected by full_clean()) -- same convention as #573.
            operation="transition",
            entity_type="ArchitectureElement",
            entity_id=arch_id,
            tool_name="architecture.reactivate",
            api_key=api_key,
        )
        return ToolResult.ok({"id": str(arch_id), "status": result.new_state})

    # ------------------------------------------------------------------
    # architecture.release (ADR-028, #2233)
    # ------------------------------------------------------------------

    def _handle_release(
        self, *, params: dict[str, Any], auth_context: AuthContext, api_key: str
    ) -> ToolResult:
        """architecture.release — release an element subtree and allocations."""
        element_id = require_uuid(params, "element_id")
        try:
            change_reason = str(require_param(params, "change_reason"))
        except ValueError as exc:
            return ToolResult.error("VALIDATION_ERROR", str(exc))
        try:
            result = ReleaseService().release_element(
                element_id=element_id,
                ctx=auth_context,
                change_reason=change_reason,
            )
        except ReleaseStateError as exc:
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
            entity_type="ArchitectureElement",
            entity_id=element_id,
            tool_name="architecture.release",
            api_key=api_key,
            details={"change_reason": change_reason},
        )
        return ToolResult.ok({"release": dict(result) if result else {}})

    # ------------------------------------------------------------------
    # architecture.decompose (SysEng 2.0 N1 — generate draft, no DB write)
    # ------------------------------------------------------------------

    def _handle_decompose(
        self, *, params: dict[str, Any], auth_context: AuthContext, api_key: str
    ) -> ToolResult:
        """architecture.decompose — generate a non-persistent decomposition draft."""
        from application.architecture_decompose_service import (
            ArchitectureDecomposeService,
            DecompositionNotAvailableError,
        )

        element_id = require_uuid(params, "element_id")
        # None (not a literal default) so the workspace's configured caps win
        # when the caller omits the parameter — spec §3.3's precedence chain.
        raw_breadth = params.get("max_breadth")
        raw_depth = params.get("max_depth")
        try:
            max_breadth = int(raw_breadth) if raw_breadth is not None else None
            max_depth = int(raw_depth) if raw_depth is not None else None
        except (TypeError, ValueError):
            return ToolResult.error(
                "VALIDATION_ERROR", "'max_breadth' and 'max_depth' must be integers."
            )
        try:
            draft = ArchitectureDecomposeService().generate_draft(
                auth_context,
                element_id,
                max_breadth=max_breadth,
                max_depth=max_depth,
            )
        except DecompositionNotAvailableError as exc:
            return ToolResult.error("FEATURE_NOT_ENABLED", str(exc))
        except NotFoundError as exc:
            return ToolResult.error("NOT_FOUND", str(exc))
        except ValidationError as exc:
            return validation_error(exc)
        except PermissionDeniedError as exc:
            return ToolResult.error("PERMISSION_DENIED", str(exc))
        return ToolResult.ok({"draft": draft.to_dict()})

    # ------------------------------------------------------------------
    # architecture.decompose_commit (SysEng 2.0 N1 — transactional commit)
    # ------------------------------------------------------------------

    def _handle_decompose_commit(
        self, *, params: dict[str, Any], auth_context: AuthContext, api_key: str
    ) -> ToolResult:
        """architecture.decompose_commit — persist a reviewed draft atomically."""
        from application.architecture_decompose_service import (
            ArchitectureDecomposeService,
            DecompositionAuditError,
            DecompositionDraft,
            DecompositionNotAvailableError,
        )

        raw_draft = params.get("draft")
        if not isinstance(raw_draft, dict):
            return ToolResult.error(
                "VALIDATION_ERROR", "Parameter 'draft' (object) is required."
            )
        try:
            draft = DecompositionDraft.from_dict(raw_draft)
            result = ArchitectureDecomposeService().commit_draft(auth_context, draft)
        except DecompositionNotAvailableError as exc:
            return ToolResult.error("FEATURE_NOT_ENABLED", str(exc))
        except DecompositionAuditError as exc:
            return ToolResult.error(
                "VALIDATION_ERROR",
                str(exc),
            )
        except NotFoundError as exc:
            return ToolResult.error("NOT_FOUND", str(exc))
        except ValidationError as exc:
            return validation_error(exc)
        except PermissionDeniedError as exc:
            return ToolResult.error("PERMISSION_DENIED", str(exc))

        write_mcp_audit(
            ctx=auth_context,
            operation="create",
            entity_type="ArchitectureElement",
            entity_id=UUID(result.root_element_id),
            tool_name="architecture.decompose_commit",
            api_key=api_key,
            details={
                "created_element_ids": result.created_element_ids,
                "created_requirement_ids": result.created_requirement_ids,
            },
        )
        return ToolResult.ok(result.to_dict())


__all__ = ["ArchitectureToolGroup"]
