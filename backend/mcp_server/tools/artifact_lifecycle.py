"""``artifact.*`` lifecycle tools — generic transition/history/diff over MCP.

Issue #2233 (UI <-> REST <-> MCP parity). Four gaps had a REST route but no
agent-reachable tool: read the allowed workflow transitions, perform a single
transition, read the history, and list/diff revisions. Every one of them was
already reachable per entity type (``document.*``, ``review.*``) or only through
the bulk write (``artifact.bulk_transition``), so a generic agent had to guess
state names or could not inspect an artifact at all.

These tools are thin protocol adapters over
:class:`application.artifact_lifecycle_service.ArtifactLifecycleService` — the
Layer-2 seam that owns the artifact -> typed-row translation and delegates the
actual work to the existing ``WorkflowFacade`` / ``ArtifactDiffService`` (no
second state machine, no second differ). The handlers live in this mixin rather
than in ``cross_cutting.py`` so the ``artifact.*`` namespace stays declared in
one readable place; ``CrossCuttingToolGroup`` merges the map and schemas.

Scoping: every tool names its target by ``artifact_id`` and publishes no
``workspace_id``, so each one MUST appear in
``mcp_server.workspace_scope._TOOL_TARGETS`` — the dispatcher then gates the
call against the workspace that owns the artifact (never the caller's
tenant-wide role union). ``test_mcp_workspace_scope.py`` fails the build when
that entry is missing.
"""
from __future__ import annotations

from typing import Any
from uuid import UUID

from auth_tenancy.context import AuthContext
from mcp_server.protocol_handler import ToolResult
from mcp_server.tools.base import (
    require_param,
    require_uuid,
    write_mcp_audit,
)

#: Tool names handled by this mixin; merged into ``CrossCuttingToolGroup``.
ARTIFACT_LIFECYCLE_TOOL_MAP: dict[str, str] = {
    "artifact.transitions": "_handle_artifact_transitions",
    "artifact.transition": "_handle_artifact_transition",
    "artifact.history": "_handle_artifact_history",
    "artifact.versions": "_handle_artifact_versions",
    "artifact.diff": "_handle_artifact_diff",
}

_ARTIFACT_ID_SCHEMA = {
    "type": "string",
    "description": (
        "UUID of the backing Artifact (the ``artifact_id`` every entity read "
        "tool publishes) — not the typed row id."
    ),
}

_ITEM_TYPE_SCHEMA = {
    "type": "string",
    "description": (
        "Optional artifact type guard, e.g. 'Requirement'. When given it must "
        "match the artifact's stored type; a mismatch is a VALIDATION_ERROR "
        "instead of a silent retarget."
    ),
}

ARTIFACT_LIFECYCLE_SCHEMAS: list[dict[str, Any]] = [
    {
        "name": "artifact.transitions",
        "description": (
            "Read an artifact's current workflow state and every transition "
            "allowed from it (read-only), for any workflow-backed artifact "
            "type. Returns current_state, the workflow version to echo back as "
            "expected_version, the full states list and allowed_transitions[] "
            "with the EFFECTIVE change-reason and signature gates. MCP twin of "
            "GET /api/v1/<entity>/{id}/transitions/; call this before "
            "artifact.transition instead of guessing state names."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "artifact_id": _ARTIFACT_ID_SCHEMA,
                "item_type": _ITEM_TYPE_SCHEMA,
            },
            "required": ["artifact_id"],
        },
    },
    {
        "name": "artifact.transition",
        "description": (
            "Move ONE artifact into a workflow state (write, audited). Runs "
            "through the workspace's own workflow graph, so the usual gates "
            "apply: allowed roles, the change-reason policy and signature "
            "gates — no status column is written directly. Returns "
            "previous_state, new_state and the post-transition workflow "
            "version. Discover the legal targets with artifact.transitions. "
            "For 1..100 rows in one state use artifact.bulk_transition."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "artifact_id": _ARTIFACT_ID_SCHEMA,
                "target_state": {
                    "type": "string",
                    "description": (
                        "Target state name as declared in the workspace's "
                        "workflow graph."
                    ),
                },
                "change_reason": {
                    "type": "string",
                    "description": (
                        "Reason recorded on the transition; required when the "
                        "workspace preset or the transition demands one."
                    ),
                },
                "credential": {
                    "type": "string",
                    "description": (
                        "Password/TOTP token for a signature-gated transition."
                    ),
                },
                "expected_version": {
                    "type": "integer",
                    "description": (
                        "Optional last-seen workflow version (from "
                        "artifact.transitions). A stale value is refused as "
                        "CONFLICT instead of overwriting a concurrent change."
                    ),
                },
                "item_type": _ITEM_TYPE_SCHEMA,
            },
            "required": ["artifact_id", "target_state"],
        },
    },
    {
        "name": "artifact.history",
        "description": (
            "Read an artifact's append-only history (read-only). "
            "source='workflow' (default) returns the transition audit trail "
            "(from/to state, actor, change_reason, timestamp, sealed) — the MCP "
            "twin of GET .../workflow-history/. source='audit' returns the "
            "operation trail (create/update/transition ...) with pagination — "
            "the MCP twin of GET /requirements/{id}/history/, available for "
            "every artifact type here."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "artifact_id": _ARTIFACT_ID_SCHEMA,
                "source": {
                    "type": "string",
                    "enum": ["workflow", "audit"],
                    "description": (
                        "'workflow' (default) or 'audit'."
                    ),
                },
                "item_type": _ITEM_TYPE_SCHEMA,
                "page": {
                    "type": "integer",
                    "description": "1-based page (audit source only, default 1).",
                },
                "page_size": {
                    "type": "integer",
                    "description": (
                        "Entries per page (audit source only, default 50, "
                        "capped at 100)."
                    ),
                },
            },
            "required": ["artifact_id"],
        },
    },
    {
        "name": "artifact.versions",
        "description": (
            "List an artifact's retrievable content revisions, oldest first "
            "(read-only): version, label, modified_at, content_available and "
            "is_creation_baseline per row, starting with the synthetic v0 "
            "creation baseline. MCP twin of GET .../versions/ for every "
            "artifact type that has the REST route."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "artifact_id": _ARTIFACT_ID_SCHEMA,
                "item_type": _ITEM_TYPE_SCHEMA,
            },
            "required": ["artifact_id"],
        },
    },
    {
        "name": "artifact.diff",
        "description": (
            "Field-level diff between two revisions of an artifact (read-only). "
            "from_version defaults to 0 (creation baseline), to_version to the "
            "newest stored revision. Returns the shared ArtifactDiffService "
            "payload (from_version, to_version, entity_type, fields[], note) — "
            "the same contract GET .../diff/ serves, for every artifact type."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "artifact_id": _ARTIFACT_ID_SCHEMA,
                "from_version": {
                    "type": "integer",
                    "description": "Source revision (default 0).",
                },
                "to_version": {
                    "type": "integer",
                    "description": (
                        "Target revision; omit for the newest stored revision."
                    ),
                },
                "item_type": _ITEM_TYPE_SCHEMA,
            },
            "required": ["artifact_id"],
        },
    },
]


def _optional_int(params: dict[str, Any], name: str) -> int | None:
    """Return ``int(params[name])`` or ``None``; non-integers are a caller error."""
    raw = params.get(name)
    if raw is None or raw == "":
        return None
    try:
        return int(raw)
    except (TypeError, ValueError):
        from mcp_server.tools.base import ParameterError

        raise ParameterError(f"Parameter '{name}' must be an integer.") from None


class ArtifactLifecycleHandlers:
    """The five ``artifact.*`` lifecycle handlers (see the module docstring)."""

    @staticmethod
    def _lifecycle():
        # Imported lazily like every tool-group -> Layer-2 import in this
        # package: keeps MCP start-up independent of the ORM model graph.
        from application.artifact_lifecycle_service import ArtifactLifecycleService

        return ArtifactLifecycleService()

    def _handle_artifact_transitions(
        self, *, params: dict[str, Any], auth_context: AuthContext, api_key: str
    ) -> ToolResult:
        artifact_id: UUID = require_uuid(params, "artifact_id")
        item_type = params.get("item_type")
        payload = self._lifecycle().available_transitions(
            artifact_id, auth_context, item_type=item_type
        )
        return ToolResult.ok(payload)

    def _handle_artifact_transition(
        self, *, params: dict[str, Any], auth_context: AuthContext, api_key: str
    ) -> ToolResult:
        artifact_id = require_uuid(params, "artifact_id")
        target_state = str(require_param(params, "target_state"))
        change_reason = params.get("change_reason") or ""
        credential = params.get("credential") or ""
        expected_version = _optional_int(params, "expected_version")
        item_type = params.get("item_type")

        service = self._lifecycle()
        target = service.resolve(artifact_id, auth_context, item_type=item_type)
        payload = service.transition(
            artifact_id,
            target_state,
            auth_context,
            change_reason=change_reason,
            credential=credential,
            expected_version=expected_version,
            item_type=item_type,
        )
        write_mcp_audit(
            ctx=auth_context,
            operation="transition",
            entity_type=target.item_type,
            entity_id=target.artifact_id,
            tool_name="artifact.transition",
            api_key=api_key,
            details={
                "target_state": target_state,
                "previous_state": payload.get("previous_state"),
                "new_state": payload.get("new_state"),
            },
        )
        return ToolResult.ok(payload)

    def _handle_artifact_history(
        self, *, params: dict[str, Any], auth_context: AuthContext, api_key: str
    ) -> ToolResult:
        artifact_id = require_uuid(params, "artifact_id")
        source = str(params.get("source") or "workflow")
        item_type = params.get("item_type")
        page = _optional_int(params, "page") or 1
        page_size = _optional_int(params, "page_size") or 50
        payload = self._lifecycle().history(
            artifact_id,
            auth_context,
            source=source,
            item_type=item_type,
            page=page,
            page_size=page_size,
        )
        return ToolResult.ok(payload)

    def _handle_artifact_versions(
        self, *, params: dict[str, Any], auth_context: AuthContext, api_key: str
    ) -> ToolResult:
        artifact_id = require_uuid(params, "artifact_id")
        item_type = params.get("item_type")
        payload = self._lifecycle().versions(
            artifact_id, auth_context, item_type=item_type
        )
        return ToolResult.ok(payload)

    def _handle_artifact_diff(
        self, *, params: dict[str, Any], auth_context: AuthContext, api_key: str
    ) -> ToolResult:
        artifact_id = require_uuid(params, "artifact_id")
        from_version = _optional_int(params, "from_version") or 0
        to_version = _optional_int(params, "to_version")
        item_type = params.get("item_type")
        diff = self._lifecycle().diff(
            artifact_id,
            auth_context,
            from_version=from_version,
            to_version=to_version,
            item_type=item_type,
        )
        return ToolResult.ok({"diff": diff})


__all__ = [
    "ARTIFACT_LIFECYCLE_SCHEMAS",
    "ARTIFACT_LIFECYCLE_TOOL_MAP",
    "ArtifactLifecycleHandlers",
]
