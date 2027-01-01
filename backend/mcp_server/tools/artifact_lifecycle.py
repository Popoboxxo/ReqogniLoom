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
    reject_unknown_params,
    mcp_audit_handoff,
    require_param,
    require_uuid,
    transport_safe,
    validation_error,
    write_mcp_audit,
)

#: Tool names handled by this mixin; merged into ``CrossCuttingToolGroup``.
ARTIFACT_LIFECYCLE_TOOL_MAP: dict[str, str] = {
    "artifact.transitions": "_handle_artifact_transitions",
    "artifact.transition": "_handle_artifact_transition",
    "artifact.history": "_handle_artifact_history",
    "artifact.versions": "_handle_artifact_versions",
    "artifact.diff": "_handle_artifact_diff",
    # #2233: the generic single-artifact CRUD of REST's /artifacts/ collection.
    "artifact.create": "_handle_artifact_create",
    "artifact.update": "_handle_artifact_update",
    "artifact.delete": "_handle_artifact_delete",
}


def _artifact_payload(artifact: Any) -> dict[str, Any]:
    """Serialise an ``Artifact`` like REST's ``ArtifactSerializer`` (#2233)."""
    return transport_safe(
        {
            "id": artifact.id,
            "workspace_id": getattr(artifact, "workspace_id", None),
            "artifact_type": getattr(artifact, "artifact_type", ""),
            "parent_id": getattr(artifact, "parent_id", None),
            "sort_key": getattr(artifact, "sort_key", None),
            "custom_fields": getattr(artifact, "custom_fields", None) or {},
            "version": getattr(artifact, "version", None),
            "created_at": getattr(artifact, "created_at", None),
            "updated_at": getattr(artifact, "modified_at", None),
        }
    )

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
    {
        "name": "artifact.create",
        "description": (
            "Create a generic Artifact row (write, audited) — the MCP twin of "
            "POST /api/v1/artifacts/. Prefer a typed tool (requirement.create, "
            "test.create, ...) when the item has a domain type: this one writes "
            "only the generic row and bypasses the type-specific create "
            "services and their validation."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "workspace_id": {
                    "type": "string",
                    "description": "Required. UUID of the target workspace.",
                },
                "artifact_type": {
                    "type": "string",
                    "description": "Artifact type tag; defaults to 'generic'.",
                },
                "parent_id": {
                    "type": "string",
                    "description": "Optional parent Artifact UUID.",
                },
                "custom_fields": {
                    "type": "object",
                    "additionalProperties": True,
                    "description": "Extended user-defined attributes (flat map).",
                },
            },
            "required": ["workspace_id"],
        },
    },
    {
        "name": "artifact.update",
        "description": (
            "Update a generic Artifact's type, parent or custom fields (write, "
            "audited). Omitted keys keep their current value. A parent change "
            "is cycle-checked."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "artifact_id": _ARTIFACT_ID_SCHEMA,
                "artifact_type": {
                    "type": "string",
                    "description": "New artifact type tag.",
                },
                "parent_id": {
                    "type": "string",
                    "description": "New parent Artifact UUID (omit to keep it).",
                },
                "custom_fields": {
                    "type": "object",
                    "additionalProperties": True,
                    "description": "Replacement extended-attribute map.",
                },
            },
            "required": ["artifact_id"],
        },
    },
    {
        "name": "artifact.delete",
        "description": (
            "Hard-delete a generic Artifact and cascade its TraceLinks (write, "
            "audited). This is the only hard-delete on the artifact surface: "
            "every typed tool offers a soft ``outdate`` instead. An AI agent "
            "may not delete its own *proposed* artifact (PERMISSION_DENIED); a "
            "human has to confirm or reject the proposal."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {"artifact_id": _ARTIFACT_ID_SCHEMA},
            "required": ["artifact_id"],
        },
    },
]


def _optional_int(params: dict[str, Any], name: str) -> int | None:
    """Return ``int(params[name])`` or ``None``; non-integers are a caller error.

    Kept as the module-private name its five call sites already use; the parser
    itself lives in ``mcp_server.tools.base.optional_int`` so a second
    transition-style tool group cannot grow a third copy.
    """
    from mcp_server.tools.base import optional_int

    return optional_int(params, name)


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
        reject_unknown_params(params, self.schema_param_names("artifact.transitions"), "artifact.transitions")
        artifact_id: UUID = require_uuid(params, "artifact_id")
        item_type = params.get("item_type")
        payload = self._lifecycle().available_transitions(
            artifact_id, auth_context, item_type=item_type
        )
        return ToolResult.ok(payload)

    def _handle_artifact_transition(
        self, *, params: dict[str, Any], auth_context: AuthContext, api_key: str
    ) -> ToolResult:
        reject_unknown_params(params, self.schema_param_names("artifact.transition"), "artifact.transition")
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
        reject_unknown_params(params, self.schema_param_names("artifact.history"), "artifact.history")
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
        reject_unknown_params(params, self.schema_param_names("artifact.versions"), "artifact.versions")
        artifact_id = require_uuid(params, "artifact_id")
        item_type = params.get("item_type")
        payload = self._lifecycle().versions(
            artifact_id, auth_context, item_type=item_type
        )
        return ToolResult.ok(payload)

    def _handle_artifact_diff(
        self, *, params: dict[str, Any], auth_context: AuthContext, api_key: str
    ) -> ToolResult:
        reject_unknown_params(params, self.schema_param_names("artifact.diff"), "artifact.diff")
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

    # ------------------------------------------------------------------
    # Generic single-artifact CRUD (#2233)
    # ------------------------------------------------------------------

    def _artifact_crud_service(self) -> Any:
        """Return the group's ArtifactService, or a fresh one for a bare mixin."""
        service = getattr(self, "_artifact_service", None)
        if service is not None:
            return service
        from application.services import ArtifactService

        return ArtifactService()

    def _handle_artifact_create(
        self, *, params: dict[str, Any], auth_context: AuthContext, api_key: str
    ) -> ToolResult:
        """artifact.create — generic Artifact create (REST POST /artifacts/)."""
        reject_unknown_params(params, self.schema_param_names("artifact.create"), "artifact.create")
        from application.base import NotFoundError, ValidationError

        workspace_id = require_uuid(params, "workspace_id")
        artifact_type = str(params.get("artifact_type") or "generic").strip()
        if not artifact_type:
            return ToolResult.error(
                "VALIDATION_ERROR", "'artifact_type' must not be empty."
            )
        if len(artifact_type) > 64:
            return ToolResult.error(
                "VALIDATION_ERROR", "'artifact_type' must be at most 64 characters."
            )
        parent_id = params.get("parent_id") or None
        if parent_id is not None:
            parent_id = require_uuid(params, "parent_id")
        custom_fields = params.get("custom_fields")
        if custom_fields is not None and not isinstance(custom_fields, dict):
            return ToolResult.error(
                "VALIDATION_ERROR", "'custom_fields' must be an object."
            )
        try:
            with mcp_audit_handoff():
                artifact = self._artifact_crud_service().create_artifact(
                    workspace_id=workspace_id,
                    artifact_type=artifact_type,
                    ctx=auth_context,
                    parent_id=parent_id,
                    custom_fields=custom_fields,
                )
        except NotFoundError as exc:
            return ToolResult.error("NOT_FOUND", str(exc))
        except ValidationError as exc:
            return validation_error(exc)
        write_mcp_audit(
            ctx=auth_context,
            operation="create",
            entity_type="Artifact",
            entity_id=artifact.id,
            tool_name="artifact.create",
            api_key=api_key,
        )
        return ToolResult.ok({"artifact": _artifact_payload(artifact)})

    def _handle_artifact_update(
        self, *, params: dict[str, Any], auth_context: AuthContext, api_key: str
    ) -> ToolResult:
        """artifact.update — generic Artifact update (REST PATCH /artifacts/)."""
        reject_unknown_params(params, self.schema_param_names("artifact.update"), "artifact.update")
        from application.base import NotFoundError, ValidationError

        artifact_id = require_uuid(params, "artifact_id")
        artifact_type = params.get("artifact_type")
        if artifact_type is not None:
            artifact_type = str(artifact_type).strip()
            if not artifact_type:
                return ToolResult.error(
                    "VALIDATION_ERROR", "'artifact_type' must not be empty."
                )
            if len(artifact_type) > 64:
                return ToolResult.error(
                    "VALIDATION_ERROR",
                    "'artifact_type' must be at most 64 characters.",
                )
        parent_id = None
        if "parent_id" in params and params["parent_id"] is not None:
            parent_id = require_uuid(params, "parent_id")
        extra: dict[str, Any] = {}
        if "custom_fields" in params:
            custom_fields = params.get("custom_fields")
            if custom_fields is not None and not isinstance(custom_fields, dict):
                return ToolResult.error(
                    "VALIDATION_ERROR", "'custom_fields' must be an object."
                )
            extra["custom_fields"] = custom_fields
        if artifact_type is None and parent_id is None and not extra:
            return ToolResult.error(
                "VALIDATION_ERROR",
                "No updatable field supplied; name at least one of artifact_type, "
                "parent_id, custom_fields.",
            )
        try:
            with mcp_audit_handoff():
                artifact = self._artifact_crud_service().update_artifact(
                    artifact_id=artifact_id,
                    ctx=auth_context,
                    parent_id=parent_id,
                    artifact_type=artifact_type,
                    **extra,
                )
        except NotFoundError as exc:
            return ToolResult.error("NOT_FOUND", str(exc))
        except ValidationError as exc:
            return validation_error(exc)
        write_mcp_audit(
            ctx=auth_context,
            operation="update",
            entity_type="Artifact",
            entity_id=artifact.id,
            tool_name="artifact.update",
            api_key=api_key,
        )
        return ToolResult.ok({"artifact": _artifact_payload(artifact)})

    def _handle_artifact_delete(
        self, *, params: dict[str, Any], auth_context: AuthContext, api_key: str
    ) -> ToolResult:
        """artifact.delete — generic hard delete (REST DELETE /artifacts/)."""
        reject_unknown_params(params, self.schema_param_names("artifact.delete"), "artifact.delete")
        from application.base import NotFoundError
        from workflow.services import WorkflowTransitionError
        from workflow.transition_validator import EC_AGENT_SELF_CONFIRM

        artifact_id = require_uuid(params, "artifact_id")
        try:
            with mcp_audit_handoff():
                self._artifact_crud_service().delete_artifact(artifact_id, auth_context)
        except NotFoundError as exc:
            return ToolResult.error("NOT_FOUND", str(exc))
        except WorkflowTransitionError as exc:
            if getattr(exc, "error_code", "") == EC_AGENT_SELF_CONFIRM:
                return ToolResult.error("PERMISSION_DENIED", str(exc))
            return ToolResult.error("VALIDATION_ERROR", str(exc))
        write_mcp_audit(
            ctx=auth_context,
            operation="delete",
            entity_type="Artifact",
            entity_id=artifact_id,
            tool_name="artifact.delete",
            api_key=api_key,
        )
        return ToolResult.ok({"id": str(artifact_id), "deleted": True})


__all__ = [
    "ARTIFACT_LIFECYCLE_SCHEMAS",
    "ARTIFACT_LIFECYCLE_TOOL_MAP",
    "ArtifactLifecycleHandlers",
]
