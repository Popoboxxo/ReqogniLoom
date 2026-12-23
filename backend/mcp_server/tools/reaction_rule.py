"""MCP ``reaction_rule.*`` read-only tool group (SPEC-reaction-rules 6.7).

v1 exposes exactly two read tools over
:class:`application.reaction_rule_service.ReactionRuleService` (ADR-01, no ORM
here):

  reaction_rule.list  — rules of the readable workspaces plus tenant-wide rules
  reaction_rule.get   — one rule by id

Writes are deliberately REST-only in v1 (REQ-L2-MC-022). Both handlers delegate
to the same service methods REST calls, so the admin/editor read gate and the
API-key workspace fence cannot drift between the two transports.
"""
from __future__ import annotations

from typing import Any
from uuid import UUID

from application.reaction_rule_service import ReactionRuleService
from auth_tenancy.context import AuthContext
from mcp_server.protocol_handler import ToolResult
from mcp_server.tools.base import (
    BaseToolGroup,
    ParameterError,
    optional_uuid,
)


def _rule_id(params: dict[str, Any]) -> UUID:
    raw = params.get("rule_id")
    if raw in (None, ""):
        raw = params.get("id")
    if raw in (None, ""):
        raise ParameterError(
            "Required parameter 'rule_id' (or its alias 'id') is missing."
        )
    try:
        return UUID(str(raw))
    except (ValueError, TypeError, AttributeError):
        raise ParameterError("Parameter 'rule_id' must be a valid UUID.") from None


class ReactionRuleToolGroup(BaseToolGroup):
    """Two read-only tools over the reaction-rule administration service."""

    _TOOL_MAP = {
        "reaction_rule.list": "_handle_list",
        "reaction_rule.get": "_handle_get",
    }

    _TOOL_SCHEMAS = [
        {
            "name": "reaction_rule.list",
            "description": (
                "List reaction rules visible to the caller (read-only). Returns "
                "the readable workspaces' rules and the tenant-wide rules. "
                "Requires an admin or editor role in a readable workspace; a "
                "viewer is denied. Optional filters: workspace_id (admin/editor "
                "in that workspace required) and item_type. Mirrors "
                "GET /api/v1/reaction-rules/."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "workspace_id": {
                        "type": "string",
                        "description": "Optional workspace UUID filter.",
                    },
                    "item_type": {
                        "type": "string",
                        "description": (
                            "Optional artifact type filter, e.g. 'Requirement'."
                        ),
                    },
                },
            },
        },
        {
            "name": "reaction_rule.get",
            "description": (
                "Fetch one reaction rule by id (read-only). Requires an admin or "
                "editor role in the rule's workspace (tenant-wide rules: admin "
                "or editor in a readable workspace / tenant admin). Mirrors "
                "GET /api/v1/reaction-rules/{id}/."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "rule_id": {
                        "type": "string",
                        "description": "UUID of the reaction rule.",
                    },
                    "id": {
                        "type": "string",
                        "description": "Deprecated alias of 'rule_id'.",
                    },
                },
            },
        },
    ]

    def _handle_list(
        self, *, params: dict[str, Any], auth_context: AuthContext, api_key: str
    ) -> ToolResult:
        workspace_id = optional_uuid(params, "workspace_id")
        item_type = params.get("item_type")
        if item_type is not None and not isinstance(item_type, str):
            raise ParameterError("Parameter 'item_type' must be a string.")
        item_type = item_type.strip() or None if isinstance(item_type, str) else None
        service = ReactionRuleService()
        rows = service.list(
            auth_context, workspace_id=workspace_id, item_type=item_type
        )
        payload = [service.rule_payload(row) for row in rows]
        return ToolResult.ok({"reaction_rules": payload, "count": len(payload)})

    def _handle_get(
        self, *, params: dict[str, Any], auth_context: AuthContext, api_key: str
    ) -> ToolResult:
        identifier = _rule_id(params)
        service = ReactionRuleService()
        rule = service.get(auth_context, identifier)
        return ToolResult.ok({"reaction_rule": service.rule_payload(rule)})


__all__ = ["ReactionRuleToolGroup"]
