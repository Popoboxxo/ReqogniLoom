"""
COMP-MC-003-style DiagramToolGroup — Diagram MCP tool group (Phase 1 Task 5).

leaf_id : COMP-DS-001 (DiagramManager, wrapped via diagram.services)
req_id  : REQ-L2-DS-001, REQ-L3-DM-001..004, REQ-L2-MC-012 (MCP audit trail)

Tools implemented:
  diagram.create      — create a new diagram + initial version (write, audited)
  diagram.get         — fetch a diagram (header + current/specific version)
  diagram.update      — append a new immutable version (write, audited)
  diagram.query       — list diagrams for a workspace
  diagram.outdate     — soft-delete via the workflow engine (write, audited)
  diagram.reactivate  — restore a previously outdated diagram (write, audited)

Unlike ``RequirementsToolGroup``/``StakeholderNeedsToolGroup``, ``diagram/
services.py`` exposes module-level functions rather than an
ApplicationService class — this tool group calls those functions directly
instead of wrapping a service instance (ADR-L3-MC003-01 analog: dedicated
handler method per tool, own tool group).
"""
from __future__ import annotations

import logging
from typing import Any

from auth_tenancy.context import AuthContext
from diagram.models import Diagram
from diagram.node_graph_renderer import NodeGraphRenderError
from diagram.renderer import DiagramRenderer
from diagram.services import (
    DiagramResult,
    DiagramValidationError,
    canvas_auto_save,
    create_diagram,
    delete_diagram,
    get_canvas_diagram,
    get_diagram,
    get_diagram_header,
    list_diagrams,
    resolve_tenant,
    resolve_user,
    update_diagram,
)
from application.base import ValidationError
from mcp_server.protocol_handler import ToolResult
from mcp_server.tools.base import (
    reject_unknown_params,
    BaseToolGroup,
    validation_error,
    mcp_audit_handoff,
    optional_uuid,
    require_param,
    require_uuid,
    soft_delete_reason,
    soft_delete_reason_properties,
    workspace_query_required,
    write_mcp_audit,
)

logger = logging.getLogger(__name__)

# GH-353 (Task 6): module-level singleton, mirrors diagram/services.py's
# pattern of stateless, lazily-shared renderer/manager instances.
_diagram_renderer = DiagramRenderer()


def _assert_write_permission(auth_context: AuthContext) -> None:
    """Raise if *auth_context* lacks a role that permits WRITE (Systemaudit #102).

    ``diagram.services`` exposes plain module-level functions (no
    ``AuthContext`` parameter, no internal check — unlike ``application/
    *_service.py``, which all call ``ServiceBase._assert_write_permission``
    as their last line of defence). Registry-level RBAC
    (``ToolRegistry._is_write_tool``) already fail-closed gates
    ``diagram.create``/``.update`` (Systemaudit #99), but this tool group had
    no defense-in-depth of its own — a Viewer-scoped API key that reached this
    handler through any future registry regression would otherwise write
    unchecked. Mirrors the check ``AuthTenancyAuthentication``/
    ``HasOperationPermission`` (auth_tenancy/rest.py) perform at the REST
    boundary.
    """
    from auth_tenancy.services.authorization import AuthorizationService, Operation

    decision = AuthorizationService().decide_access(
        auth_context.active_roles, Operation.WRITE
    )
    if not decision.allow:
        raise PermissionError(
            f"Permission denied: write operation requires at least 'editor' "
            f"role, user has {auth_context.active_roles}"
        )


def _diagram_header_to_dict(diagram: Diagram) -> dict[str, Any]:
    """Serialise a Diagram header (no version payload) for MCP responses."""
    # #1374: a Diagram is linkable only through its backing Artifact
    # (``Diagram.artifact``) — ``traceability.create_link`` resolves both
    # endpoints to Artifact ids. Publishing ``artifact_id`` (and the same value
    # as ``global_uuid``, #1261/#1270 parity) is what makes the id reachable for
    # an agent; ``None`` for a workspace-less legacy Diagram.
    artifact_id = str(diagram.artifact_id) if diagram.artifact_id else None
    return {
        "id": str(diagram.id),
        "name": diagram.name,
        "diagram_type": diagram.diagram_type,
        "description": diagram.description,
        "workspace_id": str(diagram.workspace_id) if diagram.workspace_id else None,
        "artifact_id": artifact_id,
        "global_uuid": artifact_id,
        # Task 28c-2: was the current DiagramVersion UUID; that row no
        # longer exists, so this is the revision number instead.
        "current_revision": diagram.current_revision,
    }


class DiagramToolGroup(BaseToolGroup):
    """Diagram tool group (8 tools) — wraps ``diagram.services`` module functions."""

    _TOOL_MAP = {
        "diagram.create": "_handle_create",
        "diagram.get": "_handle_get",
        "diagram.update": "_handle_update",
        "diagram.canvas_strokes": "_handle_canvas_strokes",
        "diagram.query": "_handle_query",
        "diagram.outdate": "_handle_outdate",
        # #2334: REST DELETE parity; same soft-delete service as diagram.outdate
        # (`diagram.services.outdate_diagram`), so it is an alias.
        "diagram.delete": "_handle_outdate",
        "diagram.reactivate": "_handle_reactivate",
    }

    _TOOL_SCHEMAS = [
        {
            "name": "diagram.create",
            "description": "Create a new diagram with its initial version (write).",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "workspace_id": {"type": "string", "description": "UUID of the owning workspace."},
                    "name": {"type": "string", "description": "Diagram name."},
                    "diagram_type": {
                        "type": "string",
                        "enum": ["block", "canvas", "context", "flow", "mermaid"],
                        "description": "One of 'block' | 'flow' | 'context' | 'canvas' | 'mermaid'.",
                    },
                    "payload_format": {
                        "type": "string",
                        "enum": ["mermaid", "plantuml", "json", "canvas_stroke", "node_graph"],
                        "description": "Diagram payload format: 'mermaid', 'plantuml', 'json', 'canvas_stroke', or 'node_graph'.",
                    },
                    "content": {"type": "string", "description": "Raw diagram payload string."},
                    "description": {"type": "string", "description": "Optional free-text description."},
                    "target_id": {
                        "type": "string",
                        "description": "Optional target Artifact UUID for a 'references' TraceLink.",
                    },
                },
                "required": ["workspace_id", "name", "diagram_type", "payload_format", "content"],
            },
        },
        {
            "name": "diagram.get",
            "description": "Fetch a diagram by ID (current or a specific version).",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "id": {"type": "string", "description": "UUID of the diagram."},
                    "version_number": {
                        "type": "integer",
                        "description": "Optional specific version. Defaults to current.",
                    },
                    "export_format": {
                        "type": "string",
                        "enum": ["svg"],
                        "description": (
                            "Optional export format. Omit for the default behaviour "
                            "(returns the canonical JSON payload). 'svg' renders the "
                            "diagram to an SVG string — currently only supported for "
                            "'node_graph' diagrams; requesting it for any other "
                            "payload_format returns a VALIDATION_ERROR."
                        ),
                    },
                },
                "required": ["id"],
            },
        },
        {
            "name": "diagram.update",
            "description": "Append a new immutable version to an existing diagram (write).",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "id": {"type": "string", "description": "UUID of the diagram."},
                    "payload_format": {
                        "type": "string",
                        "enum": ["mermaid", "plantuml", "json", "canvas_stroke", "node_graph"],
                        "description": "Diagram payload format: 'mermaid', 'plantuml', 'json', 'canvas_stroke', or 'node_graph'.",
                    },
                    "content": {"type": "string", "description": "New raw payload string."},
                    "target_id": {
                        "type": "string",
                        "description": "Optional target Artifact UUID for an additional TraceLink.",
                    },
                },
                "required": ["id", "payload_format", "content"],
            },
        },
        {
            "name": "diagram.query",
            "description": "List diagrams for a workspace.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "workspace_id": {"type": "string", "description": "UUID of the workspace."},
                    "include_outdated": {
                        "type": "boolean",
                        "description": (
                            "If true, include outdated (soft-deleted) diagrams. "
                            "include_outdated is the canonical key in MCP and "
                            "in REST; the historical include_deleted is still "
                            "accepted as a deprecated alias. Defaults to false."
                        ),
                    },
                    "include_deleted": {
                        "type": "boolean",
                        "deprecated": True,
                        "description": (
                            "Deprecated alias of 'include_outdated': supported "
                            "through 1.11.0 (inclusive); removal no earlier "
                            "than 1.12.0. Ignored when 'include_outdated' is "
                            "supplied."
                        ),
                    },
                },
                "required": workspace_query_required(),
            },
        },
        {
            "name": "diagram.outdate",
            "description": "Soft-delete a diagram via the workflow engine's outdate escape hatch (write).",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "id": {"type": "string", "description": "UUID of the diagram."},
                    **soft_delete_reason_properties(),
                },
                "required": ["id"],
            },
        },
        {
            "name": "diagram.delete",
            "description": (
                "Soft-delete a diagram (write) — the MCP twin of DELETE "
                "/api/v1/diagrams/{id}/. Alias of diagram.outdate: the row is "
                "kept as outdated and diagram.reactivate restores it."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "id": {"type": "string", "description": "UUID of the diagram."},
                    **soft_delete_reason_properties(),
                },
                "required": ["id"],
            },
        },
        {
            "name": "diagram.reactivate",
            "description": "Restore an outdated diagram to its previous state (write).",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "id": {"type": "string", "description": "UUID of the diagram."},
                },
                "required": ["id"],
            },
        },
        {
            "name": "diagram.canvas_strokes",
            "description": (
                "Persist a canvas diagram's stroke data (write, audited) — the "
                "auto-save the CanvasEditor pushes. Accepts the complete stroke "
                "list (POST and PUT of /diagrams/{id}/canvas-strokes/ share one "
                "handler upstream, so the MCP tool does too). Returns the "
                "updated strokes plus the exported SVG and the new version "
                "number."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "id": {"type": "string", "description": "UUID of the diagram."},
                    "strokes": {
                        "type": "array",
                        "items": {"type": "object"},
                        "description": (
                            "Canvas elements (pen/rect/circle/line/text/arrow/"
                            "connector). Validated server-side."
                        ),
                    },
                    "width": {"type": "integer"},
                    "height": {"type": "integer"},
                    "canvas_json": {
                        "type": ["object", "null"],
                        "description": "Optional full canvas JSON (e.g. fabric.js).",
                    },
                },
                "required": ["id", "strokes"],
            },
        },
    ]

    # ------------------------------------------------------------------
    # Tenant/user resolution — diagram/services.py's create/update take
    # ORM Tenant/User objects, not bare ids (TenantScopedModel requirement).
    # ADR-01 (#124): the lookups themselves now live in diagram/services.py
    # next to the contract that demands them; these stay as thin adapters
    # from AuthContext to that service call.
    # ------------------------------------------------------------------

    @staticmethod
    def _resolve_tenant(auth_context: AuthContext) -> Any:
        return resolve_tenant(auth_context.tenant_id)

    @staticmethod
    def _resolve_user(auth_context: AuthContext) -> Any | None:
        return resolve_user(auth_context.user_id)

    # ------------------------------------------------------------------
    # diagram.create
    # ------------------------------------------------------------------

    def _handle_create(
        self, *, params: dict[str, Any], auth_context: AuthContext, api_key: str
    ) -> ToolResult:
        """diagram.create — create a new diagram + initial version (write, audited)."""
        reject_unknown_params(params, self.schema_param_names("diagram.create"), "diagram.create")
        try:
            _assert_write_permission(auth_context)
        except PermissionError as exc:
            return ToolResult.error("PERMISSION_DENIED", str(exc))

        name = require_param(params, "name")
        diagram_type = require_param(params, "diagram_type")
        payload_format = require_param(params, "payload_format")
        content = require_param(params, "content")
        description: str = params.get("description", "")
        workspace_id = require_uuid(params, "workspace_id")
        target_id = optional_uuid(params, "target_id")

        tenant = self._resolve_tenant(auth_context)
        user = self._resolve_user(auth_context)

        try:
            # Codeberg #313: create_diagram writes its own audit entry via a
            # direct audit.services.log_write call (bypassing
            # ServiceBase._audit, unlike most other services) — suppress it
            # here so write_mcp_audit below is the sole entry.
            with mcp_audit_handoff():
                diagram = create_diagram(
                    name=str(name),
                    diagram_type=str(diagram_type),
                    payload_format=str(payload_format),
                    content=str(content),
                    tenant=tenant,
                    description=str(description),
                    created_by=user,
                    target_id=target_id,
                    workspace_id=workspace_id,
                    ctx=auth_context,
                )
        except ValidationError as exc:
            return validation_error(exc)
        except DiagramValidationError as exc:
            return ToolResult.error("VALIDATION_ERROR", str(exc))

        write_mcp_audit(
            ctx=auth_context,
            operation="create",
            entity_type="Diagram",
            entity_id=diagram.id,
            tool_name="diagram.create",
            api_key=api_key,
        )
        return ToolResult.ok({"diagram": _diagram_header_to_dict(diagram)})

    # ------------------------------------------------------------------
    # diagram.get
    # ------------------------------------------------------------------

    def _handle_get(
        self, *, params: dict[str, Any], auth_context: AuthContext, api_key: str
    ) -> ToolResult:
        """diagram.get — fetch a diagram (current or a specific version).

        GH-353 (Task 6): optional ``export_format="svg"`` renders the
        diagram to SVG instead of returning the canonical JSON payload —
        only implemented for ``node_graph`` diagrams (see
        ``diagram.renderer.DiagramRenderer.export_svg``); any other
        ``payload_format`` returns ``VALIDATION_ERROR``, not a 500.
        """
        reject_unknown_params(params, self.schema_param_names("diagram.get"), "diagram.get")
        diagram_id = require_uuid(params, "id")
        version_number = params.get("version_number")
        export_format = params.get("export_format")

        try:
            result: DiagramResult = get_diagram(
                diagram_id=diagram_id, version_number=version_number
            )
        except Diagram.DoesNotExist:
            return ToolResult.error("NOT_FOUND", f"Diagram {diagram_id} not found.")

        diagram = result.diagram
        version = result.version

        if export_format is not None:
            if export_format != "svg":
                return ToolResult.error(
                    "VALIDATION_ERROR",
                    f"Unsupported export_format {export_format!r}; only 'svg' is supported.",
                )
            if version is None or result.renderable is None:
                return ToolResult.error(
                    "VALIDATION_ERROR",
                    f"Diagram {diagram_id} has no version to export.",
                )
            try:
                svg = _diagram_renderer.export_svg(result.renderable)
            except NotImplementedError:
                return ToolResult.error(
                    "VALIDATION_ERROR",
                    f"export_format='svg' is not supported for payload_format "
                    f"{version.payload_format!r}; only 'node_graph' diagrams can "
                    "be exported to SVG.",
                )
            except NodeGraphRenderError as exc:
                return ToolResult.error("VALIDATION_ERROR", str(exc))

            return ToolResult.ok(
                {
                    "diagram": {
                        "id": str(diagram_id),
                        "export_format": "svg",
                        "svg": svg,
                    }
                }
            )

        payload = _diagram_header_to_dict(diagram)
        payload.update(
            {
                "payload_format": version.payload_format if version else None,
                "content": version.payload if version else None,
                "version_number": version.version_number if version else None,
            }
        )
        return ToolResult.ok({"diagram": payload})

    # ------------------------------------------------------------------
    # diagram.update
    # ------------------------------------------------------------------

    def _handle_update(
        self, *, params: dict[str, Any], auth_context: AuthContext, api_key: str
    ) -> ToolResult:
        """diagram.update — append a new immutable version (write, audited)."""
        reject_unknown_params(params, self.schema_param_names("diagram.update"), "diagram.update")
        try:
            _assert_write_permission(auth_context)
        except PermissionError as exc:
            return ToolResult.error("PERMISSION_DENIED", str(exc))

        diagram_id = require_uuid(params, "id")
        payload_format = require_param(params, "payload_format")
        content = require_param(params, "content")
        target_id = optional_uuid(params, "target_id")

        user = self._resolve_user(auth_context)

        try:
            # Codeberg #313: update_diagram writes its own audit entry via a
            # direct audit.services.log_write call — suppress it here so
            # write_mcp_audit below is the sole entry.
            with mcp_audit_handoff():
                new_version = update_diagram(
                    diagram_id=diagram_id,
                    payload_format=str(payload_format),
                    content=str(content),
                    modified_by=user,
                    target_id=target_id,
                    ctx=auth_context,
                )
        except Diagram.DoesNotExist:
            return ToolResult.error("NOT_FOUND", f"Diagram {diagram_id} not found.")
        except ValidationError as exc:
            return validation_error(exc)
        except DiagramValidationError as exc:
            return ToolResult.error("VALIDATION_ERROR", str(exc))

        write_mcp_audit(
            ctx=auth_context,
            operation="update",
            entity_type="Diagram",
            entity_id=diagram_id,
            tool_name="diagram.update",
            api_key=api_key,
        )
        return ToolResult.ok(
            {
                "diagram": {
                    "id": str(diagram_id),
                    "version_number": new_version.version_number,
                    "payload_format": new_version.payload_format,
                    "content": new_version.payload,
                }
            }
        )

    # ------------------------------------------------------------------
    # diagram.canvas_strokes (#2233)
    # ------------------------------------------------------------------

    def _handle_canvas_strokes(
        self, *, params: dict[str, Any], auth_context: AuthContext, api_key: str
    ) -> ToolResult:
        """diagram.canvas_strokes — persist a canvas stroke list (auto-save)."""
        reject_unknown_params(params, self.schema_param_names("diagram.canvas_strokes"), "diagram.canvas_strokes")
        try:
            _assert_write_permission(auth_context)
        except PermissionError as exc:
            return ToolResult.error("PERMISSION_DENIED", str(exc))

        diagram_id = require_uuid(params, "id")
        strokes = params.get("strokes")
        if not isinstance(strokes, list):
            return ToolResult.error(
                "VALIDATION_ERROR", "'strokes' must be an array."
            )
        stroke_data: dict[str, Any] = {"strokes": strokes}
        for key in ("width", "height"):
            if key in params and params[key] is not None:
                stroke_data[key] = params[key]
        if "canvas_json" in params:
            stroke_data["canvas_json"] = params["canvas_json"]

        try:
            get_diagram_header(diagram_id, auth_context.tenant_id)
        except Diagram.DoesNotExist:
            return ToolResult.error("NOT_FOUND", f"Diagram {diagram_id} not found.")

        try:
            diagram = canvas_auto_save(
                stroke_data=stroke_data,
                tenant=self._resolve_tenant(auth_context),
                diagram_id=diagram_id,
                user=self._resolve_user(auth_context),
                ctx=auth_context,
            )
            export = get_canvas_diagram(diagram_id=diagram.id)
        except ValidationError as exc:
            return validation_error(exc)
        except DiagramValidationError as exc:
            return ToolResult.error("VALIDATION_ERROR", str(exc))
        except Diagram.DoesNotExist:
            return ToolResult.error("NOT_FOUND", f"Diagram {diagram_id} not found.")

        export_stroke_data = export.stroke_data or {}
        write_mcp_audit(
            ctx=auth_context,
            operation="update",
            entity_type="Diagram",
            entity_id=diagram.id,
            tool_name="diagram.canvas_strokes",
            api_key=api_key,
        )
        return ToolResult.ok(
            {
                "diagram_id": str(export.diagram_id),
                "strokes": export_stroke_data.get("strokes", []),
                "width": export_stroke_data.get("width", 800),
                "height": export_stroke_data.get("height", 600),
                "svg": export.svg,
                "version_number": (
                    export.version.version_number if export.version else None
                ),
                "canvas_json": export.canvas_json,
            }
        )

    # ------------------------------------------------------------------
    # diagram.query
    # ------------------------------------------------------------------

    def _handle_query(
        self, *, params: dict[str, Any], auth_context: AuthContext, api_key: str
    ) -> ToolResult:
        """diagram.query — list diagrams for a workspace."""
        reject_unknown_params(params, self.schema_param_names("diagram.query"), "diagram.query")
        workspace_id = optional_uuid(params, "workspace_id")
        if not workspace_id:
            return ToolResult.error(
                "VALIDATION_ERROR",
                "Parameter 'workspace_id' is required for diagram.query.",
            )
        # AUD-035: ``include_outdated`` is the canonical key; the historical
        # ``include_deleted`` stays a deprecated alias and is only consulted
        # when the canonical key is absent (an explicit False wins).
        include_outdated = params.get("include_outdated")
        if include_outdated is None:
            include_outdated = params.get("include_deleted", False)

        diagrams = list_diagrams(
            workspace_id=workspace_id,
            tenant_id=auth_context.tenant_id,
            include_deleted=bool(include_outdated),
        )
        return ToolResult.ok(
            {
                "diagrams": [_diagram_header_to_dict(d) for d in diagrams],
                "count": len(diagrams),
            }
        )

    # ------------------------------------------------------------------
    # diagram.outdate
    # ------------------------------------------------------------------

    def _handle_outdate(
        self, *, params: dict[str, Any], auth_context: AuthContext, api_key: str
    ) -> ToolResult:
        """diagram.outdate — soft-delete through the diagram service (write, audited).

        P1.10: routed through ``diagram.services.delete_diagram`` — the same
        call REST's ``DELETE /api/v1/diagrams/{id}/`` makes — instead of the raw
        ``workflow.services.outdate`` escape hatch, which ignores its ``reason``
        argument since Phase 4. The service writes the ``AuditEntry`` carrying
        the resolved reason.
        """
        reject_unknown_params(params, self.schema_param_names("diagram.outdate"), "diagram.outdate")
        try:
            _assert_write_permission(auth_context)
        except PermissionError as exc:
            return ToolResult.error("PERMISSION_DENIED", str(exc))

        diagram_id = require_uuid(params, "id")
        reason: str = soft_delete_reason(params)

        try:
            diagram = get_diagram_header(diagram_id, auth_context.tenant_id)
        except Diagram.DoesNotExist:
            return ToolResult.error("NOT_FOUND", f"Diagram {diagram_id} not found.")

        if diagram.workspace_id is None:
            return ToolResult.error(
                "VALIDATION_ERROR",
                f"Diagram {diagram_id} has no workspace assigned; workflow unavailable.",
            )

        # Preset gate: delete_diagram does not consult the workspace's
        # change_reason policy, so the MCP surface enforces it here rather than
        # let a mandated reason go unrecorded (§7.2 of docs/api/MCP-SURFACE.md).
        from application.preset_policy_service import get_preset_policy_service

        if not reason and get_preset_policy_service().is_change_reason_required(
            str(diagram.workspace_id)
        ):
            return ToolResult.error(
                "VALIDATION_ERROR", "change_reason is required by preset policy."
            )

        # Domain errors are mapped centrally by BaseToolGroup.execute_tool.
        delete_diagram(
            diagram_id,
            auth_context.tenant_id,
            ctx=auth_context,
            change_reason=reason,
        )

        write_mcp_audit(
            ctx=auth_context,
            # #626: reuse "delete", the REST pendant for a soft-delete (was
            # the undeclared "outdate", silently rejected by full_clean()).
            operation="delete",
            entity_type="Diagram",
            entity_id=diagram_id,
            tool_name="diagram.outdate",
            api_key=api_key,
            # REQ-L2-MC-012 provenance the domain entry does not carry; the
            # resolved reason rides along for audit-trail comparability.
            details={"change_reason": reason},
        )
        return ToolResult.ok({"id": str(diagram_id), "status": "outdated"})

    # ------------------------------------------------------------------
    # diagram.reactivate
    # ------------------------------------------------------------------

    def _handle_reactivate(
        self, *, params: dict[str, Any], auth_context: AuthContext, api_key: str
    ) -> ToolResult:
        """diagram.reactivate — restore a previously outdated diagram (write, audited)."""
        reject_unknown_params(params, self.schema_param_names("diagram.reactivate"), "diagram.reactivate")
        try:
            _assert_write_permission(auth_context)
        except PermissionError as exc:
            return ToolResult.error("PERMISSION_DENIED", str(exc))

        diagram_id = require_uuid(params, "id")

        try:
            diagram = get_diagram_header(diagram_id, auth_context.tenant_id)
        except Diagram.DoesNotExist:
            return ToolResult.error("NOT_FOUND", f"Diagram {diagram_id} not found.")

        if diagram.workspace_id is None:
            return ToolResult.error(
                "VALIDATION_ERROR",
                f"Diagram {diagram_id} has no workspace assigned; workflow unavailable.",
            )

        from workflow.services import reactivate

        try:
            result = reactivate(
                item_id=diagram_id,
                item_type="Diagram",
                workspace_id=diagram.workspace_id,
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
            entity_type="Diagram",
            entity_id=diagram_id,
            tool_name="diagram.reactivate",
            api_key=api_key,
        )
        return ToolResult.ok({"id": str(diagram_id), "status": result.new_state})


__all__ = ["DiagramToolGroup"]
