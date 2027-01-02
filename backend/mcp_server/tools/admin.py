"""
COMP-MC-007 AdminToolGroup — 12 workspace.* MCP tools (REQ-L1-042).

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
  workspace.update      (write) — PATCH the workspace metadata (#2214 wave 3)
  workspace.set_preset  (write) — switch the rigor tier (#2214 wave 3)
  workspace.set_tiers   (write) — replace the tier ladder (#2214 wave 3)
  workspace.set_review_policy (write) — upsert the AI review policy
  workspace.context_graph_settings (write) — enable/configure the soft-edge layer
  workspace.rebuild_context_graph  (write) — queue a rebuild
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
from auth_tenancy.models import ROLE_ADMIN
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
    """COMP-MC-007 — Workspace MCP tool group (12 tools).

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
        # #2214 wave 3: the six configuration writes REST published with no
        # agent-reachable twin.
        "workspace.update": "_handle_update",
        "workspace.set_preset": "_handle_set_preset",
        "workspace.set_tiers": "_handle_set_tiers",
        "workspace.set_review_policy": "_handle_set_review_policy",
        "workspace.context_graph_settings": "_handle_context_graph_settings",
        "workspace.rebuild_context_graph": "_handle_rebuild_context_graph",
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
            "name": "workspace.update",
            "description": (
                "Update workspace metadata (write, audited, ADMIN-tier API key). "
                "The MCP twin of PATCH /api/v1/workspaces/{id}/: only the "
                "parameters you send are written, so an omitted key keeps its "
                "stored value (the REST PATCH's partial semantics). "
                "``expected_version`` is the caller's last-seen ``version`` — a "
                "stale value answers CONFLICT and nothing is written. The "
                "lifecycle toggle REST accepts on the same route "
                "(``is_active``) is NOT part of this tool: use workspace.close "
                "/ workspace.reactivate, which is the service path REST routes "
                "it to as well. Returns the updated workspace."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "workspace_id": {
                        "type": "string",
                        "description": "UUID of the workspace to update.",
                    },
                    "name": {
                        "type": "string",
                        "description": "New workspace name (unique in the tenant).",
                    },
                    "description": {
                        "type": "string",
                        "description": "New free-text description (empty string clears it).",
                    },
                    "language": {
                        "type": "string",
                        "description": "Content/UI language stored on the preset blob.",
                    },
                    "theme": {
                        "type": "string",
                        "description": "UI theme stored on the preset blob.",
                    },
                    "decomposition_link_type": {
                        "type": "string",
                        "description": "Link type used for decompositions.",
                    },
                    "default_link_type": {
                        "type": "string",
                        "description": "Default trace link type.",
                    },
                    "terminology_profile": {
                        "type": "string",
                        "enum": ["dev_mode", "se_mode"],
                        "description": "Terminology profile (runs the preset switch).",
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
                        "description": "How version-bound glossary references resolve.",
                    },
                    "ai_language": {
                        "type": "string",
                        "enum": ["auto", "de", "en"],
                        "description": "Language every AI-generated text uses.",
                    },
                    "expected_version": {
                        "type": "integer",
                        "description": (
                            "Optimistic-lock precondition: the workspace version "
                            "the caller last read. A stale value answers CONFLICT."
                        ),
                    },
                },
                "required": ["workspace_id"],
            },
        },
        {
            "name": "workspace.set_preset",
            "description": (
                "Switch the active rigor preset tier of a workspace (write, "
                "audited, ADMIN-tier API key). The MCP twin of "
                "PATCH /api/v1/workspaces/{id}/preset/: ``preset`` accepts a tier "
                "string (minimal|standard|extended) or the resolved object shape "
                "the read returns ({'tier': 'standard'})."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "workspace_id": {
                        "type": "string",
                        "description": "UUID of the workspace.",
                    },
                    "preset": {
                        "type": ["string", "object"],
                        "description": (
                            "Tier string (minimal|standard|extended) or an object "
                            "carrying it under 'tier'/'name'."
                        ),
                    },
                },
                "required": ["workspace_id", "preset"],
            },
        },
        {
            "name": "workspace.set_tiers",
            "description": (
                "Replace the whole tier ladder of a workspace (write, audited, "
                "ADMIN-tier API key; the service itself requires the admin role). "
                "The MCP twin of PUT /api/v1/workspaces/{id}/tiers/: ``tiers`` is "
                "the complete ordered ladder — an entry missing from the list is "
                "REMOVED, and removing a tier still referenced by a requirement is "
                "refused unless the entry carries ``merge_into``."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "workspace_id": {
                        "type": "string",
                        "description": "UUID of the workspace.",
                    },
                    "tiers": {
                        "type": "array",
                        "description": "The complete replacement ladder, in order.",
                        "items": {
                            "type": "object",
                            "properties": {
                                "tier_key": {
                                    "type": "string",
                                    "description": "Stable key requirements reference.",
                                },
                                "name": {
                                    "type": "string",
                                    "description": "Display name of the tier.",
                                },
                                "position": {
                                    "type": "integer",
                                    "description": "Zero-based position in the ladder.",
                                },
                                "rule": {
                                    "type": "string",
                                    "description": "Optional inclusion rule for the tier.",
                                },
                                "from_end": {
                                    "type": "boolean",
                                    "description": "Count the position from the top end.",
                                },
                                "merge_into": {
                                    "type": "string",
                                    "description": (
                                        "Surviving tier key; requirements on a "
                                        "removed tier are moved to it."
                                    ),
                                },
                            },
                            "required": ["tier_key"],
                        },
                    },
                },
                "required": ["workspace_id", "tiers"],
            },
        },
        {
            "name": "workspace.set_review_policy",
            "description": (
                "Upsert the AI review policy of a workspace (write, audited, "
                "ADMIN-tier API key + admin role). The MCP twin of "
                "PUT /api/v1/workspaces/{id}/review-policy/. ``mode`` is one of "
                "review_all, review_high_risk, review_changes or auto; the "
                "'extended' preset tier refuses 'auto'/'review_changes' because it "
                "mandates a human approval gate."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "workspace_id": {
                        "type": "string",
                        "description": "UUID of the workspace.",
                    },
                    "mode": {
                        "type": "string",
                        "description": (
                            "review_all | review_high_risk | review_changes | auto."
                        ),
                    },
                    "min_confidence": {
                        "type": "number",
                        "description": "Confidence floor in [0.0, 1.0].",
                    },
                },
                "required": ["workspace_id", "mode", "min_confidence"],
            },
        },
        {
            "name": "workspace.context_graph_settings",
            "description": (
                "Create/update the Context Graph settings of a workspace (write, "
                "audited, ADMIN-tier API key + admin role). The MCP twin of "
                "PUT /api/v1/workspaces/{id}/context-graph-settings/. Enabling it "
                "for the first time (or flipping False -> True) queues an async "
                "rebuild; disabling it keeps the derived edges until the next "
                "refresh. 'enabled' must be a JSON boolean (true/false, not the "
                "string \"true\"). The response is the resulting settings row."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "workspace_id": {
                        "type": "string",
                        "format": "uuid",
                        "description": "UUID of the workspace.",
                    },
                    "enabled": {
                        "type": "boolean",
                        "description": (
                            "Whether the derived soft-edge layer is on. Must be "
                            "a JSON boolean (true/false) — a string or number is "
                            "rejected with VALIDATION_ERROR."
                        ),
                    },
                    "enabled_generators": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": (
                            "Generators to run (default ['glossary']); an unknown "
                            "name answers VALIDATION_ERROR."
                        ),
                    },
                },
                "required": ["workspace_id", "enabled"],
                "examples": [
                    {
                        "workspace_id": "00000000-0000-0000-0000-000000000000",
                        "enabled": True,
                        "enabled_generators": ["glossary"],
                    }
                ],
            },
        },
        {
            "name": "workspace.rebuild_context_graph",
            "description": (
                "Queue an asynchronous rebuild of a workspace's Context Graph "
                "(write, audited, ADMIN-tier API key + admin role). The MCP twin "
                "of POST /api/v1/workspaces/{id}/context-graph-settings/rebuild/ "
                "('Rebuild now'). Requires an existing settings row — enable the "
                "feature first; the rebuild itself runs in a Celery worker."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "workspace_id": {
                        "type": "string",
                        "description": "UUID of the workspace.",
                    },
                },
                "required": ["workspace_id"],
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
        # Fallthrough for shared namespace (workspace.* only; M-1751).
        if tool_name.startswith("workspace."):
            return self._cross_cutting.execute_tool(
                tool_name=tool_name,
                params=params,
                auth_context=auth_context,
                api_key=api_key,
            )
        return ToolResult.error(
            "UNKNOWN_TOOL",
            f"Tool '{tool_name}' not found in {type(self).__name__}.",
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
        reject_unknown_params(params, ["workspace_id"], "workspace.close")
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
        reject_unknown_params(params, ["workspace_id"], "workspace.reactivate")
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
        reject_unknown_params(
            params, ["workspace_id", "confirmation_text"], "workspace.delete"
        )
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
    # #2214 wave 3 — workspace configuration writes
    #
    # Every handler below mirrors ONE REST route and delegates to the exact
    # service the REST view calls (ADR-01: no domain logic on the transport).
    # The role gate is the REST view's own: the two ``settings_views`` routes
    # check ``ctx.has_role(ROLE_ADMIN)`` in the view, so the MCP twin has to
    # check it here (the service does not), while ``TierLadderService.replace``
    # already asserts admin itself. The whole ``workspace`` namespace is a
    # governance namespace, so the dispatcher additionally requires an
    # ADMIN-tier API key for all six.
    # ------------------------------------------------------------------

    def _handle_update(
        self, *, params: dict[str, Any], auth_context: AuthContext, api_key: str
    ) -> ToolResult:
        """workspace.update — PATCH /api/v1/workspaces/{id}/ (REQ-L2-RF-012).

        Only the fields the caller sent are forwarded: ``update_metadata``
        treats an omitted keyword as "not supplied" (``_UNSET``), which is what
        makes this a PATCH rather than a whole-object replace. ``is_active`` is
        deliberately absent — REST routes it to close/reactivate, and those have
        their own tools (``workspace.close`` / ``workspace.reactivate``).

        ``expected_version`` is the optimistic-lock precondition (#1244): a stale
        value raises ``OptimisticLockError``, which the base dispatcher maps to
        CONFLICT, and the service's row lock makes the comparison race-free.
        """
        reject_unknown_params(
            params,
            [
                "workspace_id",
                "name",
                "description",
                "language",
                "theme",
                "decomposition_link_type",
                "default_link_type",
                "terminology_profile",
                "goals_enabled",
                "goals_ai_enabled",
                "glossary_reference_mode",
                "ai_language",
                "expected_version",
            ],
            "workspace.update",
        )
        workspace_id = require_uuid(params, "workspace_id")

        fields: dict[str, Any] = {}
        for key in (
            "name",
            "description",
            "language",
            "theme",
            "decomposition_link_type",
            "default_link_type",
            "terminology_profile",
            "glossary_reference_mode",
            "ai_language",
        ):
            if key in params:
                fields[key] = params[key]
        for key in ("goals_enabled", "goals_ai_enabled"):
            value = _optional_bool(params, key)
            if value is not None:
                fields[key] = value

        expected_version = params.get("expected_version")
        if expected_version is not None:
            try:
                expected_version = int(expected_version)
            except (TypeError, ValueError):
                return ToolResult.error(
                    "VALIDATION_ERROR", "Parameter 'expected_version' must be an integer."
                )

        try:
            with mcp_audit_handoff():
                workspace = self._service.update_metadata(
                    auth_context,
                    workspace_id,
                    expected_version=expected_version,
                    **fields,
                )
        except NotFoundError as exc:
            return ToolResult.error("NOT_FOUND", str(exc))
        except PermissionDeniedError as exc:
            return ToolResult.error("PERMISSION_DENIED", str(exc))
        except ValidationError as exc:
            return ToolResult.error("VALIDATION_ERROR", str(exc))

        write_mcp_audit(
            ctx=auth_context,
            operation="workspace.update",
            entity_type="Workspace",
            entity_id=workspace.id,
            tool_name="workspace.update",
            api_key=api_key,
            details={"fields": sorted(fields)},
            # Governance write: an unaudited config change must not report ok.
            fail_closed=True,
        )
        return ToolResult.ok({"workspace": _workspace_to_dict(workspace)})

    def _handle_set_preset(
        self, *, params: dict[str, Any], auth_context: AuthContext, api_key: str
    ) -> ToolResult:
        """workspace.set_preset — PATCH .../preset/ (REQ-L2-RF-007).

        GH-411: ``preset`` takes the same two shapes REST accepts — a tier
        string or the resolved object the read returns.
        """
        reject_unknown_params(
            params, ["workspace_id", "preset"], "workspace.set_preset"
        )
        workspace_id = require_uuid(params, "workspace_id")
        target_tier = _coerce_preset_tier(require_param(params, "preset"))
        if target_tier is None:
            return ToolResult.error(
                "VALIDATION_ERROR",
                "Parameter 'preset' must be a tier string (e.g. 'standard') or an "
                "object carrying one (e.g. {'tier': 'standard'}).",
            )

        # The preset gate resolves the raw id through unscoped managers, so a
        # missing workspace arrives as Workspace.DoesNotExist and a foreign-tenant
        # one as CrossTenantWorkspaceError — neither is a domain error
        # ``map_tool_exception`` knows. REST catches both explicitly
        # (``WorkspaceViewSet.set_preset``); mirror that here so the transport
        # does not answer INTERNAL_ERROR for a caller mistake.
        from django.core.exceptions import ObjectDoesNotExist

        from presets.exceptions import CrossTenantWorkspaceError

        try:
            self._service.switch_preset_tier(auth_context, workspace_id, target_tier)
        except ObjectDoesNotExist:
            return ToolResult.error("NOT_FOUND", "Workspace not found.")
        except CrossTenantWorkspaceError:
            return ToolResult.error(
                "PERMISSION_DENIED",
                "Workspace not found in the caller's tenant.",
            )
        except NotFoundError as exc:
            return ToolResult.error("NOT_FOUND", str(exc))
        except PermissionDeniedError as exc:
            return ToolResult.error("PERMISSION_DENIED", str(exc))
        except ValidationError as exc:
            return ToolResult.error("VALIDATION_ERROR", str(exc))

        write_mcp_audit(
            ctx=auth_context,
            operation="workspace.set_preset",
            entity_type="Workspace",
            entity_id=workspace_id,
            tool_name="workspace.set_preset",
            api_key=api_key,
            details={"preset": target_tier},
            fail_closed=True,
        )
        return ToolResult.ok(
            {"workspace_id": str(workspace_id), "preset": target_tier}
        )

    def _handle_set_tiers(
        self, *, params: dict[str, Any], auth_context: AuthContext, api_key: str
    ) -> ToolResult:
        """workspace.set_tiers — PUT /api/v1/workspaces/{id}/tiers/ (P2).

        ``TierLadderService.replace`` performs the whole replacement under one
        transaction, enforces the admin role itself and refuses to drop a tier
        that requirements still reference unless the entry carries
        ``merge_into``.
        """
        from application.tier_ladder_service import TierLadderService

        reject_unknown_params(
            params, ["workspace_id", "tiers"], "workspace.set_tiers"
        )
        workspace_id = require_uuid(params, "workspace_id")
        tiers = params.get("tiers")
        if not isinstance(tiers, list):
            return ToolResult.error(
                "VALIDATION_ERROR",
                "Parameter 'tiers' must be the complete ordered ladder (a list).",
            )

        try:
            entries = TierLadderService().replace(workspace_id, tiers, auth_context)
        except NotFoundError as exc:
            return ToolResult.error("NOT_FOUND", str(exc))
        except PermissionDeniedError as exc:
            return ToolResult.error("PERMISSION_DENIED", str(exc))
        except ValidationError as exc:
            return ToolResult.error("VALIDATION_ERROR", str(exc))

        write_mcp_audit(
            ctx=auth_context,
            operation="workspace.set_tiers",
            entity_type="Workspace",
            entity_id=workspace_id,
            tool_name="workspace.set_tiers",
            api_key=api_key,
            details={"tier_keys": [entry.tier_key for entry in entries]},
            fail_closed=True,
        )
        return ToolResult.ok(
            {
                "workspace_id": str(workspace_id),
                "tiers": [
                    {
                        "tier_key": entry.tier_key,
                        "name": entry.name,
                        "position": entry.position,
                        "rule": entry.rule,
                        "from_end": entry.from_end,
                        "level": entry.position + 1,
                    }
                    for entry in entries
                ],
            }
        )

    def _handle_set_review_policy(
        self, *, params: dict[str, Any], auth_context: AuthContext, api_key: str
    ) -> ToolResult:
        """workspace.set_review_policy — PUT .../review-policy/ (REQ-L2-RV-001).

        The admin role check is the REST view's (``ReviewPolicyView.put``):
        ``SettingsService.update_review_policy`` validates the values but does
        not authorise the caller.
        """
        from application.settings_service import SettingsService

        reject_unknown_params(
            params,
            ["workspace_id", "mode", "min_confidence"],
            "workspace.set_review_policy",
        )
        workspace_id = require_uuid(params, "workspace_id")
        mode = str(require_param(params, "mode"))
        raw_confidence = require_param(params, "min_confidence")
        try:
            min_confidence = float(raw_confidence)
        except (TypeError, ValueError):
            return ToolResult.error(
                "VALIDATION_ERROR", "Parameter 'min_confidence' must be a number."
            )

        if not auth_context.has_role(ROLE_ADMIN):
            return ToolResult.error(
                "PERMISSION_DENIED",
                "Admin role required to change the review policy.",
            )

        try:
            policy = SettingsService().update_review_policy(
                auth_context,
                workspace_id=str(workspace_id),
                mode=mode,
                min_confidence=min_confidence,
            )
        except NotFoundError as exc:
            return ToolResult.error("NOT_FOUND", str(exc))
        except PermissionDeniedError as exc:
            return ToolResult.error("PERMISSION_DENIED", str(exc))
        except ValidationError as exc:
            return ToolResult.error("VALIDATION_ERROR", str(exc))
        write_mcp_audit(
            ctx=auth_context,
            operation="workspace.set_review_policy",
            entity_type="Workspace",
            entity_id=workspace_id,
            tool_name="workspace.set_review_policy",
            api_key=api_key,
            details={"mode": policy.mode, "min_confidence": policy.min_confidence},
            fail_closed=True,
        )
        return ToolResult.ok(
            {"mode": policy.mode, "min_confidence": policy.min_confidence}
        )

    def _handle_context_graph_settings(
        self, *, params: dict[str, Any], auth_context: AuthContext, api_key: str
    ) -> ToolResult:
        """workspace.context_graph_settings — PUT .../context-graph-settings/.

        Issue #377, Task 9. ``context_service.update_settings`` is a module-level
        function with no role check (the REST view does it), so the admin gate
        lives here. Enabling for the first time queues the async rebuild, exactly
        as the REST route does — this handler adds none of its own scheduling.
        """
        from application import context_service

        reject_unknown_params(
            params,
            ["workspace_id", "enabled", "enabled_generators"],
            "workspace.context_graph_settings",
        )
        workspace_id = require_uuid(params, "workspace_id")
        enabled = params.get("enabled")
        if "enabled" not in params or enabled is None:
            return ToolResult.error(
                "VALIDATION_ERROR",
                "Required parameter 'enabled' is missing; it must be a JSON "
                "boolean (true/false).",
            )
        if not isinstance(enabled, bool):
            return ToolResult.error(
                "VALIDATION_ERROR",
                "Parameter 'enabled' must be a JSON boolean (true/false), not "
                f"{type(enabled).__name__}.",
            )
        generators = params.get("enabled_generators")
        if generators is not None and not isinstance(generators, list):
            return ToolResult.error(
                "VALIDATION_ERROR",
                "Parameter 'enabled_generators' must be a list of generator names.",
            )

        if not auth_context.has_role(ROLE_ADMIN):
            return ToolResult.error(
                "PERMISSION_DENIED",
                "Admin role required to change context graph settings.",
            )

        try:
            dto = context_service.update_settings(
                workspace_id,
                auth_context,
                enabled=enabled,
                enabled_generators=(
                    [str(item) for item in generators] if generators is not None else None
                ),
            )
        except NotFoundError as exc:
            return ToolResult.error("NOT_FOUND", str(exc))
        except PermissionDeniedError as exc:
            return ToolResult.error("PERMISSION_DENIED", str(exc))
        except ValidationError as exc:
            return ToolResult.error("VALIDATION_ERROR", str(exc))

        write_mcp_audit(
            ctx=auth_context,
            operation="workspace.context_graph_settings",
            entity_type="Workspace",
            entity_id=workspace_id,
            tool_name="workspace.context_graph_settings",
            api_key=api_key,
            details={
                "enabled": dto.enabled,
                "enabled_generators": list(dto.enabled_generators),
            },
            fail_closed=True,
        )
        return ToolResult.ok(
            {
                "enabled": dto.enabled,
                "enabled_generators": list(dto.enabled_generators),
                "provider": dto.provider,
                "last_projected_at": dto.last_projected_at,
                "last_refresh_at": dto.last_refresh_at,
                "last_error": dto.last_error,
                "node_count": dto.node_count,
                "edge_count": dto.edge_count,
            }
        )

    def _handle_rebuild_context_graph(
        self, *, params: dict[str, Any], auth_context: AuthContext, api_key: str
    ) -> ToolResult:
        """workspace.rebuild_context_graph — POST .../rebuild/ ('Rebuild now').

        Issue #377, Task 9. The rebuild is queued through
        ``transaction.on_commit`` inside ``trigger_manual_rebuild`` — never run
        synchronously in the request/response cycle — so the tool answers
        immediately with the same ``{"status": "queued"}`` body REST's 202 does.
        """
        from application import context_service

        reject_unknown_params(
            params, ["workspace_id"], "workspace.rebuild_context_graph"
        )
        workspace_id = require_uuid(params, "workspace_id")

        if not auth_context.has_role(ROLE_ADMIN):
            return ToolResult.error(
                "PERMISSION_DENIED",
                "Admin role required to rebuild the context graph.",
            )

        try:
            context_service.trigger_manual_rebuild(workspace_id, auth_context)
        except NotFoundError as exc:
            return ToolResult.error("NOT_FOUND", str(exc))
        except PermissionDeniedError as exc:
            return ToolResult.error("PERMISSION_DENIED", str(exc))
        except ValidationError as exc:
            return ToolResult.error("VALIDATION_ERROR", str(exc))

        write_mcp_audit(
            ctx=auth_context,
            operation="workspace.context_graph_rebuild",
            entity_type="Workspace",
            entity_id=workspace_id,
            tool_name="workspace.rebuild_context_graph",
            api_key=api_key,
            fail_closed=True,
        )
        return ToolResult.ok({"status": "queued"})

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
        reject_unknown_params(params, ["workspace_id"], "workspace.get_preferences")
        workspace_id = require_uuid(params, "workspace_id")

        try:
            workspace = self._service.get_workspace(workspace_id, auth_context)
        except NotFoundError as exc:
            return ToolResult.error("NOT_FOUND", str(exc))
        except PermissionDeniedError as exc:
            return ToolResult.error("PERMISSION_DENIED", str(exc))
        except ValidationError as exc:
            return ToolResult.error("VALIDATION_ERROR", str(exc))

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
