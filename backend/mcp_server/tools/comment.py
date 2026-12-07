"""CommentToolGroup — comment.* MCP tools (Menschen-im-System spec §4).

Tools implemented:
  comment.create   — add a comment to an artifact
  comment.list     — list an artifact's comments
  comment.resolve  — mark a comment resolved
  comment.delete   — remove a comment (author or admin only)

``comment.update`` is deliberately absent: REST's PATCH route is a 405 stub
(``comments are immutable``), so a write twin would advertise a capability that
does not exist. Editing a comment means posting a new one; resolving is the
only in-place state change.

Every value in a returned payload is stringified: the MCP transport serialises
with stdlib ``json.dumps``, which cannot encode ``UUID`` or ``datetime`` (see
issue #441 — an unencodable frame used to escape as a Django HTML 500).

Plan-deviation note: the plan block for this module is written against a
``group.dispatch(...)`` / ``ToolResult(payload=...)`` API that does not exist
here. This implementation uses the real seam — handlers are called as
``handler(params=..., auth_context=..., api_key=...)`` by
``BaseToolGroup.execute_tool`` and return ``ToolResult.ok(dict)``. The tool
names, schemas, service delegation and stringification contract are unchanged.
"""
from __future__ import annotations

import logging
from typing import Any
from uuid import UUID

from application.comment_service import CommentService
from auth_tenancy.context import AuthContext
from mcp_server.protocol_handler import ToolResult
from mcp_server.tools.base import (
    BaseToolGroup,
    reject_unknown_params,
    require_param,
    require_uuid,
)
from persistence.errors import NotFoundError, PermissionDeniedError

logger = logging.getLogger(__name__)


def _comment_to_dict(comment: Any) -> dict[str, Any]:
    """Serialise a Comment for MCP responses (all values JSON-native)."""
    return {
        "id": str(comment.id),
        "artifact_id": str(comment.artifact_id),
        "text": comment.text,
        "author_id": str(comment.author_id) if comment.author_id else None,
        "resolved": bool(comment.resolved),
        "resolved_by_id": str(comment.resolved_by_id) if comment.resolved_by_id else None,
        "resolved_at": comment.resolved_at.isoformat() if comment.resolved_at else None,
        "created_at": comment.created_at.isoformat() if comment.created_at else None,
    }


class CommentToolGroup(BaseToolGroup):
    """Comment tool group (3 tools) — wraps ``CommentService``."""

    _TOOL_MAP = {
        "comment.create": "_handle_create",
        "comment.list": "_handle_list",
        "comment.resolve": "_handle_resolve",
        "comment.delete": "_handle_delete",
    }

    _TOOL_SCHEMAS = [
        {
            "name": "comment.create",
            "description": "Add a comment to an artifact.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "artifact_id": {"type": "string", "description": "UUID of the artifact."},
                    "text": {"type": "string", "description": "Comment body."},
                },
                "required": ["artifact_id", "text"],
            },
        },
        {
            "name": "comment.list",
            "description": "List the comments on an artifact, oldest first.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "artifact_id": {"type": "string", "description": "UUID of the artifact."},
                    "include_resolved": {
                        "type": "boolean",
                        "description": "Include resolved comments (default true).",
                    },
                },
                "required": ["artifact_id"],
            },
        },
        {
            "name": "comment.resolve",
            "description": "Mark a comment as resolved.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "id": {"type": "string", "description": "UUID of the comment."},
                },
                "required": ["id"],
            },
        },
        {
            "name": "comment.delete",
            "description": (
                "Delete a comment (write, audited). Only the comment's author or "
                "a workspace admin may delete it; anyone else answers "
                "PERMISSION_DENIED. The delete is final (comments are not "
                "soft-deleted)."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "id": {"type": "string", "description": "UUID of the comment."},
                },
                "required": ["id"],
            },
        },
    ]

    @staticmethod
    def _get_service() -> CommentService:
        """Return a CommentService instance."""
        return CommentService()

    def _handle_create(
        self, *, params: dict[str, Any], auth_context: AuthContext, api_key: str
    ) -> ToolResult:
        """Handle ``comment.create``."""
        reject_unknown_params(params, ["artifact_id", "text"], "comment.create")
        artifact_id: UUID = require_uuid(params, "artifact_id")
        # Issue #982: name the missing field instead of letting an empty body
        # fall through to the service and surface as a generic internal error.
        text: str = require_param(params, "text")
        try:
            comment = self._get_service().create_comment(
                artifact_id=artifact_id, text=text, ctx=auth_context
            )
        except NotFoundError as exc:
            return ToolResult.error("NOT_FOUND", str(exc))
        except PermissionDeniedError as exc:
            return ToolResult.error("PERMISSION_DENIED", str(exc))
        return ToolResult.ok(_comment_to_dict(comment))

    def _handle_list(
        self, *, params: dict[str, Any], auth_context: AuthContext, api_key: str
    ) -> ToolResult:
        """Handle ``comment.list``."""
        reject_unknown_params(
            params, ["artifact_id", "include_resolved"], "comment.list"
        )
        artifact_id: UUID = require_uuid(params, "artifact_id")
        try:
            rows = self._get_service().list_for_artifact(
                artifact_id,
                auth_context,
                include_resolved=bool(params.get("include_resolved", True)),
            )
        except NotFoundError as exc:
            return ToolResult.error("NOT_FOUND", str(exc))
        except PermissionDeniedError as exc:
            return ToolResult.error("PERMISSION_DENIED", str(exc))
        return ToolResult.ok({"comments": [_comment_to_dict(row) for row in rows]})

    def _handle_resolve(
        self, *, params: dict[str, Any], auth_context: AuthContext, api_key: str
    ) -> ToolResult:
        """Handle ``comment.resolve``."""
        reject_unknown_params(params, ["id"], "comment.resolve")
        comment_id: UUID = require_uuid(params, "id")
        try:
            comment = self._get_service().resolve_comment(comment_id, auth_context)
        except NotFoundError as exc:
            return ToolResult.error("NOT_FOUND", str(exc))
        except PermissionDeniedError as exc:
            return ToolResult.error("PERMISSION_DENIED", str(exc))
        return ToolResult.ok(_comment_to_dict(comment))

    def _handle_delete(
        self, *, params: dict[str, Any], auth_context: AuthContext, api_key: str
    ) -> ToolResult:
        """Handle ``comment.delete`` — author or admin only (spec §4)."""
        reject_unknown_params(params, ["id"], "comment.delete")
        comment_id: UUID = require_uuid(params, "id")
        try:
            self._get_service().delete_comment(comment_id, auth_context)
        except NotFoundError as exc:
            return ToolResult.error("NOT_FOUND", str(exc))
        except PermissionDeniedError as exc:
            return ToolResult.error("PERMISSION_DENIED", str(exc))
        return ToolResult.ok({"id": str(comment_id), "deleted": True})


__all__ = ["CommentToolGroup"]