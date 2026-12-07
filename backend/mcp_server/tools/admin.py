"""
COMP-MC-007 AdminToolGroup — 6 workspace.* MCP tools (REQ-L1-042).

leaf_id : COMP-MC-007
req_id  : REQ-L1-042 (Workspace-Lifecycle MCP-Wrapper),
          REQ-L2-MC-009 (direct ApplicationService access),
          REQ-L2-MC-012 (MCP audit trail)

Tools implemented:
  workspace.create      (write) — create a workspace + its preset config
  workspace.clone       (write) — clone a workspace (SN-33 sandbox)
  workspace.close       (write) — soft-delete a workspace (is_active=False)
  workspace.reactivate  (write) — undo a soft-delete
  workspace.delete      (write) — hard-delete with captcha confirmation
  workspace.get_preferences (read) — the workspace configuration blob

``workspace.create``/``workspace.clone`` mirror their REST twins
(``POST /api/v1/workspaces/`` and ``POST /api/v1/workspaces/{pk}/clone/``):
both delegate to ``WorkspaceService.create_workspace``/``clone_workspace``,
which enforce the same role gate as REST (``_assert_write_permission`` — the
RBAC matrix's WRITE operation, i.e. Editor or above). The whole ``workspace``
namespace is additionally a governance namespace, so the dispatcher already
requires an ADMIN-tier API key for every write here.

Architecture:
- Tools use the ``workspace.*`` namespace, sharing the prefix with the
  existing ``workspace.get_context`` tool owned by ``CrossCuttingToolGroup``.
- To avoid breaking ``workspace.get_context`` while still routing lifecycle
  tools here, ``AdminToolGroup`` is registered under the ``workspace``
  prefix in ``tool_registry._ensure_groups()`` and forwards non-handled
  tool names to a wrapped ``CrossCuttingToolGroup`` instance (fallthrough).
- All three handlers delegate to the existing ``WorkspaceService``
  lifecycle methods (``close_workspace``, ``reactivate_workspace``,
  ``delete_workspace``) and never duplicate the business logic
  (transaction wrapping, audit hooks, cascade order, captcha check).

ADR-L3-MC007-01: Reuse ``WorkspaceService`` strictly — MCP wrapper is a
  thin handler that adds parameter validation, error mapping and the
  MCP-specific audit log entry.
ADR-L3-MC007-02: ``workspace.*`` namespace shared with ``CrossCuttingToolGroup``
  via prefix fallthrough (this group owns lifecycle tools, the wrapped
  group owns ``workspace.get_context``).
ADR-L3-MC007-03: Hard-delete requires the same captcha confirmation text
  as the REST API; the check happens inside ``WorkspaceService.delete_workspace``.
"""
from __future__ import annotations

import logging
from typing import Any
from uuid import UUID

from application.services import (
    NotFoundError,
    PermissionDeniedError,
    ValidationError,
    WorkspaceService,
)
from auth_tenancy.context import AuthContext
from link_types.defaults import (
    default_decomposition_link_type,
    default_trace_link_type,
)
from mcp_server.protocol_handler import ToolResult
from mcp_server.tools.base import (
    BaseToolGroup,
    ParameterError,
    mcp_audit_handoff,
    reject_unknown_params,
    require_param,
    require_uuid,
    write_mcp_audit,
)
from mcp_server.tools.cross_cutting import CrossCuttingToolGroup

logger = logging.getLogger(__name__)


def _workspace_to_dict(workspace: Any) -> dict[str, Any]:
    """Serialise a Workspace ORM object to a dict for MCP response.

    Only fields that are stable across the workspace lifecycle are returned;
    the wrapper intentionally does not leak internal columns.

    #2297: ``description`` is included because it is a real, publicly writable
    REST field (``POST``/``PATCH /api/v1/workspaces/``). Leaving it out made
    the two transports disagree about the same workspace; it is an OUTPUT-only
    addition, so no published tool ``inputSchema`` changes.
    """
    return {
        "id": str(workspace.id),
        "name": workspace.name,
        "description": getattr(workspace, "description", "") or "",
        "is_active": bool(workspace.is_active),
        "closed_at": (
            workspace.closed_at.isoformat()
            if getattr(workspace, "closed_at", None) is not None
            else None
        ),
        "closed_by": (
            str(workspace.closed_by_id)
            if getattr(workspace, "closed_by_id", None) is not None
            else None
        ),
    }


def _workspace_created_to_dict(workspace: Any) -> dict[str, Any]:
    """Serialise a freshly created/cloned Workspace for MCP response.

    Extends the lifecycle DTO with the configuration the call just produced:
    the ``preset`` blob carries the tier, terminology profile, language and
    (when chosen) theme, so an agent gets the new workspace's identity and its
    settings from one response instead of a second
    ``workspace.get_preferences`` round trip. ``parent_workspace_id`` is set
    only by the clone path (SN-33 sandbox children).
    """
    data = _workspace_to_dict(workspace)
    data["preset"] = getattr(workspace, "preset", None)
    parent_id = getattr(workspace, "parent_workspace_id", None)
    data["parent_workspace_id"] = str(parent_id) if parent_id is not None else None
    created_at = getattr(workspace, "created_at", None)
    data["created_at"] = created_at.isoformat() if created_at is not None else None
    return data


def _coerce_preset_tier(raw: Any) -> str | None:
    """Extract a tier string from the two shapes REST accepts (GH-411).

    ``POST /api/v1/workspaces/`` takes either a bare tier string
    (``"standard"``) or the resolved object shape a GET round-trips
    (``{"tier": "standard"}`` / ``{"name": "standard"}``) — see
    ``rest_api.serializers_common.extract_preset_tier``. The MCP tool mirrors
    that contract without importing from the REST layer (ADR-01 keeps the two
    transports independent).

    Returns ``None`` when no tier string can be extracted at all, so the
    handler can answer a clear ``VALIDATION_ERROR`` instead of handing an
    untyped value to the service.
    """
    if isinstance(raw, str):
        return raw
    if isinstance(raw, dict):
        tier = raw.get("tier") or raw.get("name")
        return tier if isinstance(tier, str) else None
    return None


def _optional_bool(params: dict[str, Any], name: str) -> bool | None:
    """Return ``None`` when *name* was not supplied, else a real bool.

    The dispatcher's schema type gate already accepts the legacy string forms
    (``"true"``/``"false"``), so the handler must coerce them the same way
    instead of rejecting what the gate let through. Anything else is a
    parameter error (``VALIDATION_ERROR``).
    """
    raw = params.get(name)
    if raw is None:
        return None
    if isinstance(raw, bool):
        return raw
    lowered = str(raw).strip().lower()
    if lowered == "true":
        return True
    if lowered == "false":
        return False
    raise ParameterError(f"Parameter '{name}' must be a boolean.")


class AdminToolGroup(BaseToolGroup):
    """COMP-MC-007 — Workspace MCP tool group (6 tools).

    ``workspace.create``, ``workspace.clone`` and the three lifecycle tools are
    admin-namespace write operations. The underlying ``WorkspaceService``
    enforces the RBAC write gate and writes an ``AuditLogEntry``; the MCP layer
    additionally writes an MCP-specific audit entry with the agent identity and
    api-key hash (REQ-L2-MC-012). ``workspace.get_preferences`` is read-only.
    """

    _TOOL_MAP = {
        "workspace.create": "_handle_create",
        "workspace.clone": "_handle_clone",
        "workspace.close": "_handle_close",
        "workspace.reactivate": "_handle_reactivate",
        "workspace.delete": "_handle_delete",
        "workspace.get_preferences": "_handle_get_preferences",
    }

    _TOOL_SCHEMAS = [
        {
            "name": "workspace.create",
            "description": (
                "Create a workspace plus its preset configuration (write, "
                "audited). The MCP twin of POST /api/v1/workspaces/: ``name`` "
                "is required; ``preset`` accepts a tier string or the "
                "round-tripped object shape ({'tier': ...}); "
                "``terminology_profile`` defaults to se_mode and ``language`` "
                "to de. Requires editor-or-above in the tenant (the service's "
                "own write gate) and an ADMIN-tier API key (governance "
                "namespace). The creator is granted the admin role in the new "
                "workspace."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "name": {
                        "type": "string",
                        "description": "Workspace name (unique within the tenant).",
                    },
                    "preset": {
                        "type": ["string", "object"],
                        "description": (
                            "Rigor tier: a tier string (e.g. 'standard') or an "
                            "object carrying it under 'tier'/'name'. "
                            "Default 'standard'."
                        ),
                    },
                    "terminology_profile": {
                        "type": "string",
                        "description": "dev_mode | se_mode (default 'se_mode').",
                    },
                    "language": {
                        "type": "string",
                        "description": "Content language (default 'de').",
                    },
                    "theme": {
                        "type": "string",
                        "description": "Optional UI theme stored on the preset blob.",
                    },
                    "decomposition_link_type": {
                        "type": "string",
                        "description": (
                            "Link type used for decompositions; omit for the "
                            "deployment default."
                        ),
                    },
                    "default_link_type": {
                        "type": "string",
                        "description": (
                            "Default trace link type; omit for the deployment "
                            "default."
                        ),
                    },
                    "goals_enabled": {
                        "type": "boolean",
                        "description": "Enable the goals surface in this workspace.",
                    },
                    "goals_ai_enabled": {
                        "type": "boolean",
                        "description": "Enable AI-assisted goal aggregation.",
                    },
                    "glossary_reference_mode": {
                        "type": "string",
                        "enum": ["pinned", "always_head"],
                        "description": (
                            "How version-bound glossary reference tokens "
                            "resolve: 'pinned' keeps the revision stored in the "
                            "token (default), 'always_head' tracks the term's "
                            "current head. Omit for the model default."
                        ),
                    },
                    "ai_language": {
                        "type": "string",
                        "enum": ["auto", "de", "en"],
                        "description": (
                            "Language every AI-generated text uses: 'auto' "
                            "inherits the content language (default), 'de'/'en' "
                            "override it. Omit for the model default."
                        ),
                    },
                },
                "required": ["name"],
            },
        },
        {
            "name": "workspace.clone",
            "description": (
                "Clone a workspace into a new sandbox workspace (SN-33; write, "
                "audited). The MCP twin of POST /api/v1/workspaces/{pk}/clone/: "
                "``workspace_id`` names the SOURCE, ``target_name`` the new "
                "workspace. Requires editor-or-above in the source workspace "
                "(the dispatcher narrows the caller's roles to ``workspace_id``) "
                "and an ADMIN-tier API key. Response: the new workspace."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "workspace_id": {
                        "type": "string",
                        "description": "UUID of the SOURCE workspace to clone.",
                    },
                    "target_name": {
                        "type": "string",
                        "description": "Name of the new clone (unique in the tenant).",
                    },
                },
                "required": ["workspace_id", "target_name"],
            },
        },
        {
            "name": "workspace.close",
            "description": "Soft-delete a workspace (is_active=False), admin-only, audited.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "workspace_id": {"type": "string", "description": "UUID of the workspace to close."},
                },
                "required": ["workspace_id"],
            },
        },
        {
            "name": "workspace.reactivate",
            "description": "Undo a workspace close (is_active=True), admin-only, audited.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "workspace_id": {"type": "string", "description": "UUID of the workspace to reactivate."},
                },
                "required": ["workspace_id"],
            },
        },
        {
            "name": "workspace.delete",
            "description": "Hard-delete a workspace with captcha confirmation, admin-only, audited.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "workspace_id": {"type": "string", "description": "UUID of the workspace to delete."},
                    "confirmation_text": {
                        "type": "string",
                        "description": "Must equal the workspace name (case-sensitive captcha).",
                    },
                },
                "required": ["workspace_id", "confirmation_text"],
            },
        },
        {
            "name": "workspace.get_preferences",
            "description": "Retrieve workspace configuration preferences (read-only).",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "workspace_id": {"type": "string", "description": "UUID of the workspace."},
                },
                "required": ["workspace_id"],
            },
        },
    ]

    def __init__(
        self,
        service: WorkspaceService | None = None,
        cross_cutting: CrossCuttingToolGroup | None = None,
    ) -> None:
        self._service = service or WorkspaceService()
        # Wrapped read-side group for fallthrough (e.g. workspace.get_context)
        self._cross_cutting = cross_cutting or CrossCuttingToolGroup()

    # ------------------------------------------------------------------
    # Dispatcher override (ADR-L3-MC007-02)
    # ------------------------------------------------------------------

    def execute_tool(
        self,
        tool_name: str,
        params: dict[str, Any],
        auth_context: AuthContext,
        api_key: str,
    ) -> ToolResult:
        """Dispatch *tool_name* to the lifecycle handler or fall through.

        Tools present in ``_TOOL_MAP`` are handled directly. Any other
        ``workspace.*`` tool is forwarded to the wrapped
        ``CrossCuttingToolGroup`` so that read-only tools like
        ``workspace.get_context`` keep working without a second registry
        entry.
        """
        if tool_name in self._TOOL_MAP:
            return super().execute_tool(
                tool_name=tool_name,
                params=params,
                auth_context=auth_context,
                api_key=api_key,
            )
        # Fallthrough for shared namespace
        return self._cross_cutting.execute_tool(
            tool_name=tool_name,
            params=params,
            auth_context=auth_context,
            api_key=api_key,
        )

    # ------------------------------------------------------------------
    # workspace.create
    # ------------------------------------------------------------------

    def _handle_create(
        self, *, params: dict[str, Any], auth_context: AuthContext, api_key: str
    ) -> ToolResult:
        """workspace.create — create a workspace + its preset config.

        Mirrors ``POST /api/v1/workspaces/`` (``WorkspaceViewSet.create``):
        only the fields the REST endpoint forwards to the service are accepted,
        and the same defaults apply (``preset='standard'``,
        ``terminology_profile='se_mode'``, ``language='de'``). ``preset`` takes
        either shape REST accepts (GH-411). The optional configuration keys
        mirror REST's ``_creatable`` tuple — including
        ``glossary_reference_mode`` and ``ai_language`` — and are forwarded
        only when the caller supplies them, so an omitted key keeps the model
        default just like REST.

        The role gate is the service's own ``_assert_write_permission`` (the
        RBAC matrix's WRITE operation — Editor or above, evaluated on the
        caller's tenant-wide roles because no target workspace exists yet), so
        this handler adds none of its own. The governance namespace still
        requires an ADMIN-tier API key at the dispatcher.
        """
        reject_unknown_params(
            params,
            [
                "name",
                "preset",
                "terminology_profile",
                "language",
                "theme",
                "decomposition_link_type",
                "default_link_type",
                "goals_enabled",
                "goals_ai_enabled",
                "glossary_reference_mode",
                "ai_language",
            ],
            "workspace.create",
        )
        name = str(require_param(params, "name")).strip()

        preset = _coerce_preset_tier(params.get("preset", "standard"))
        if preset is None:
            return ToolResult.error(
                "VALIDATION_ERROR",
                "Parameter 'preset' must be a tier string (e.g. 'standard') or "
                "an object carrying one (e.g. {'tier': 'standard'}).",
            )
        terminology_profile = str(
            params.get("terminology_profile") or "se_mode"
        )
        language = str(params.get("language") or "de")

        config_kwargs: dict[str, Any] = {}
        for key in (
            "theme",
            "decomposition_link_type",
            "default_link_type",
            "glossary_reference_mode",
            "ai_language",
        ):
            value = params.get(key)
            if value is not None and str(value).strip():
                config_kwargs[key] = str(value)
        for key in ("goals_enabled", "goals_ai_enabled"):
            value = _optional_bool(params, key)
            if value is not None:
                config_kwargs[key] = value

        try:
            # Codeberg #313: suppress create_workspace's single internal
            # _audit() call (same operation/entity) — write_mcp_audit below
            # is the sole entry.
            with mcp_audit_handoff():
                workspace = self._service.create_workspace(
                    ctx=auth_context,
                    name=name,
                    preset=preset,
                    terminology_profile=terminology_profile,
                    language=language,
                    **config_kwargs,
                )
        except NotFoundError as exc:
            return ToolResult.error("NOT_FOUND", str(exc))
        except PermissionDeniedError as exc:
            return ToolResult.error("PERMISSION_DENIED", str(exc))
        except ValidationError as exc:
            return ToolResult.error("VALIDATION_ERROR", str(exc))

        write_mcp_audit(
            ctx=auth_context,
            operation="workspace.create",
            entity_type="Workspace",
            entity_id=workspace.id,
            tool_name="workspace.create",
            api_key=api_key,
            details={
                "name": name,
                "preset": preset,
                "terminology_profile": terminology_profile,
                "language": language,
            },
        )
        return ToolResult.ok({"workspace": _workspace_created_to_dict(workspace)})

    # ------------------------------------------------------------------
    # workspace.clone
    # ------------------------------------------------------------------

    def _handle_clone(
        self, *, params: dict[str, Any], auth_context: AuthContext, api_key: str
    ) -> ToolResult:
        """workspace.clone — clone a workspace into a sandbox (SN-33).

        Mirrors ``POST /api/v1/workspaces/{pk}/clone/``: ``workspace_id`` names
        the source (the REST path parameter), ``target_name`` the required,
        non-blank name of the new workspace. The data copy, provisioning and
        the creator's admin role all live in
        ``WorkspaceService.clone_workspace``.

        Scoping: ``workspace_id`` is required, so the dispatcher narrows the
        caller's roles to the source workspace before the gate runs — a source
        the caller holds no role in is ``PERMISSION_DENIED``, and a source
        outside the caller's tenant is ``NOT_FOUND`` (the pre-auth existence
        probe never reaches beyond the tenant). No ``_TOOL_TARGETS`` entry is
        needed for exactly that reason.
        """
        reject_unknown_params(
            params, ["workspace_id", "target_name"], "workspace.clone"
        )
        source_id = require_uuid(params, "workspace_id")
        target_name = str(require_param(params, "target_name")).strip()

        try:
            # Codeberg #313: suppress clone_workspace's single internal
            # _audit() call (same operation/entity) — write_mcp_audit below
            # is the sole entry.
            with mcp_audit_handoff():
                workspace = self._service.clone_workspace(
                    ctx=auth_context,
                    source_id=source_id,
                    target_name=target_name,
                )
        except NotFoundError as exc:
            return ToolResult.error("NOT_FOUND", str(exc))
        except PermissionDeniedError as exc:
            return ToolResult.error("PERMISSION_DENIED", str(exc))
        except ValidationError as exc:
            return ToolResult.error("VALIDATION_ERROR", str(exc))

        write_mcp_audit(
            ctx=auth_context,
            operation="workspace.clone",
            entity_type="Workspace",
            entity_id=workspace.id,
            tool_name="workspace.clone",
            api_key=api_key,
            details={
                "source_id": str(source_id),
                "target_name": target_name,
            },
        )
        return ToolResult.ok({"workspace": _workspace_created_to_dict(workspace)})

    # ------------------------------------------------------------------
    # workspace.close
    # ------------------------------------------------------------------

    def _handle_close(
        self, *, params: dict[str, Any], auth_context: AuthContext, api_key: str
    ) -> ToolResult:
        """workspace.close — soft-delete a workspace (REQ-L1-042).

        Sets ``is_active=False`` and records ``closed_at``/``closed_by``.
        Data is preserved; the workspace can be reactivated later.
        Requires admin role — enforced inside ``WorkspaceService``.
        """
        workspace_id = require_uuid(params, "workspace_id")

        try:
            # Codeberg #313: suppress close_workspace's single internal
            # _audit() call (same operation/entity) — write_mcp_audit below
            # is the sole entry.
            with mcp_audit_handoff():
                workspace = self._service.close_workspace(workspace_id, auth_context)
        except NotFoundError as exc:
            return ToolResult.error("NOT_FOUND", str(exc))
        except PermissionDeniedError as exc:
            return ToolResult.error("PERMISSION_DENIED", str(exc))
        except ValidationError as exc:
            return ToolResult.error("VALIDATION_ERROR", str(exc))

        write_mcp_audit(
            ctx=auth_context,
            operation="workspace.close",
            entity_type="Workspace",
            entity_id=workspace.id,
            tool_name="workspace.close",
            api_key=api_key,
        )
        return ToolResult.ok({"workspace": _workspace_to_dict(workspace)})

    # ------------------------------------------------------------------
    # workspace.reactivate
    # ------------------------------------------------------------------

    def _handle_reactivate(
        self, *, params: dict[str, Any], auth_context: AuthContext, api_key: str
    ) -> ToolResult:
        """workspace.reactivate — undo a workspace close (REQ-L1-042).

        Sets ``is_active=True`` and clears ``closed_at``/``closed_by``.
        Requires admin role — enforced inside ``WorkspaceService``.
        """
        workspace_id = require_uuid(params, "workspace_id")

        try:
            # Codeberg #313: suppress reactivate_workspace's single internal
            # _audit() call (same operation/entity) — write_mcp_audit below
            # is the sole entry.
            with mcp_audit_handoff():
                workspace = self._service.reactivate_workspace(workspace_id, auth_context)
        except NotFoundError as exc:
            return ToolResult.error("NOT_FOUND", str(exc))
        except PermissionDeniedError as exc:
            return ToolResult.error("PERMISSION_DENIED", str(exc))
        except ValidationError as exc:
            return ToolResult.error("VALIDATION_ERROR", str(exc))

        write_mcp_audit(
            ctx=auth_context,
            operation="workspace.reactivate",
            entity_type="Workspace",
            entity_id=workspace.id,
            tool_name="workspace.reactivate",
            api_key=api_key,
        )
        return ToolResult.ok({"workspace": _workspace_to_dict(workspace)})

    # ------------------------------------------------------------------
    # workspace.delete
    # ------------------------------------------------------------------

    def _handle_delete(
        self, *, params: dict[str, Any], auth_context: AuthContext, api_key: str
    ) -> ToolResult:
        """workspace.delete — hard-delete a workspace (REQ-L1-042).

        Requires ``confirmation_text`` to match the workspace name
        (case-sensitive) — the captcha check happens inside
        ``WorkspaceService.delete_workspace``. The MCP wrapper does NOT
        duplicate the validation; it only forwards the parameter.
        """
        workspace_id = require_uuid(params, "workspace_id")
        confirmation_text = require_param(params, "confirmation_text")

        try:
            # Codeberg #313: suppress delete_workspace's single internal
            # _audit() call (same operation/entity) — write_mcp_audit below
            # is the sole entry.
            with mcp_audit_handoff():
                self._service.delete_workspace(
                    workspace_id=workspace_id,
                    confirmation_text=str(confirmation_text),
                    ctx=auth_context,
                )
        except NotFoundError as exc:
            return ToolResult.error("NOT_FOUND", str(exc))
        except PermissionDeniedError as exc:
            return ToolResult.error("PERMISSION_DENIED", str(exc))
        except ValidationError as exc:
            return ToolResult.error("VALIDATION_ERROR", str(exc))

        write_mcp_audit(
            ctx=auth_context,
            operation="workspace.delete",
            entity_type="Workspace",
            entity_id=UUID(str(workspace_id)),
            tool_name="workspace.delete",
            api_key=api_key,
        )
        return ToolResult.ok(
            {"deleted": True, "workspace_id": str(workspace_id)}
        )

    # ------------------------------------------------------------------
    # workspace.get_preferences (read-only)
    # ------------------------------------------------------------------

    def _handle_get_preferences(
        self, *, params: dict[str, Any], auth_context: AuthContext, api_key: str
    ) -> ToolResult:
        """workspace.get_preferences — retrieve workspace config preferences (read-only).

        Returns the 5 configuration fields: preset, ai_prompts,
        decomposition_link_type, default_link_type, language.
        No audit is written (read-only tool).
        """
        workspace_id = require_uuid(params, "workspace_id")

        try:
            workspace = self._service.get_workspace(workspace_id, auth_context)
        except NotFoundError as exc:
            return ToolResult.error("NOT_FOUND", str(exc))

        return ToolResult.ok({
            "result": {
                "workspace_id": str(workspace_id),
                "preset": workspace.preset,
                "ai_prompts": workspace.ai_prompts,
                # #989: empty columns fall back to the deployment default.
                "decomposition_link_type": (
                    workspace.decomposition_link_type
                    or default_decomposition_link_type()
                ),
                "default_link_type": (
                    workspace.default_link_type or default_trace_link_type()
                ),
                # REQ-013 stores the content language in the ``preset`` blob;
                # the legacy column can be stale and disagree with it (#2029).
                # Keep the blob intact and expose one authoritative value in
                # this response, falling back to the column on legacy rows.
                "language": (
                    (workspace.preset or {}).get("language")
                    or getattr(workspace, "language", "")
                    or "de"
                ),
                # S7 (spec §7.6): the AI output language, separate from the
                # UI/content language above.
                "ai_language": getattr(workspace, "ai_language", "") or "auto",
            }
        })


__all__ = ["AdminToolGroup"]
