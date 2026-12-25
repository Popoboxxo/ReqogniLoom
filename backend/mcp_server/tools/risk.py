"""Risk-specific MCP write actions beyond the generic CRUD group.

The ``risk.*`` prefix is served by :class:`GenericCrudToolGroup` for the
standard surface (create/read/update/outdate/reactivate/query).
``risk.reset_override`` is a reaction-rule automation action with no generic
CRUD/service-method convention, so it follows the same wrapper pattern as
``GlossaryReferenceToolGroup``: the extra action lives in its own
:class:`BaseToolGroup` and every other ``risk.*`` call is delegated to the
wrapped generic group.

The handler is a thin transport over ``RiskService.reset_manual_override``
(REQ-L2-AS-049 AC-5 / #2632): the service owns the tenant + item-level write
gates, the reaction-engine reset and the audit trail. The MCP-side workspace
fence is resolved from the risk id via ``_TOOL_TARGETS`` and the action is
classified as a write through the ``risk`` policy ``_GroupSpec``.
"""

from __future__ import annotations

import logging
from typing import Any

from application.base import NotFoundError, PermissionDeniedError, ValidationError
from auth_tenancy.context import AuthContext
from mcp_server.tools.base import (
    BaseToolGroup,
    ToolResult,
    reject_unknown_params,
    require_uuid,
)
from mcp_server.tools.generic import GenericCrudToolGroup

logger = logging.getLogger(__name__)


class RiskActionToolGroup(BaseToolGroup):
    """Extra ``risk.*`` actions, forwarding the generic CRUD prefix."""

    _TOOL_MAP = {
        "risk.reset_override": "_handle_reset_override",
    }

    _TOOL_SCHEMAS = [
        {
            "name": "risk.reset_override",
            "description": (
                "Clear one manually kept automation override on a risk and "
                "recompute its value through the reaction rule (write). "
                "Mirrors POST /api/v1/risks/{id}/reset-override/: the field is "
                "reset to its rule-computed value and the manual_overrides "
                "marker is cleared; no target value is accepted. Requires the "
                "same workspace/item write authority as risk.update; the "
                "reaction engine still runs every rule, so a blocking rule "
                "refusal is not bypassed. Returns the updated risk."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "id": {
                        "type": "string",
                        "description": "Required. UUID of the risk.",
                    },
                    "attribute": {
                        "type": "string",
                        "description": (
                            "Required. Name of the overridden automation "
                            "attribute to reset, e.g. 'severity'."
                        ),
                    },
                    "change_reason": {
                        "type": "string",
                        "description": (
                            "Optional audit reason recorded on the reset."
                        ),
                    },
                },
                "required": ["id", "attribute"],
            },
        },
    ]

    def __init__(self, generic_group: GenericCrudToolGroup | None = None) -> None:
        # The wrapped generic group owns the CRUD half of the ``risk`` prefix.
        # It is injected at registration so the registry keeps one instance.
        self._generic = generic_group

    def execute_tool(
        self,
        tool_name: str,
        params: dict[str, Any],
        auth_context: AuthContext,
        api_key: str,
    ) -> ToolResult:
        """Dispatch to the risk action handler, else fall through to CRUD."""
        if tool_name in self._TOOL_MAP:
            return super().execute_tool(
                tool_name=tool_name,
                params=params,
                auth_context=auth_context,
                api_key=api_key,
            )
        if self._generic is None:  # defensive: only buildable via registration
            return ToolResult.error(
                "UNKNOWN_TOOL", f"Tool '{tool_name}' not found in the risk group."
            )
        return self._generic.execute_tool(
            tool_name=tool_name,
            params=params,
            auth_context=auth_context,
            api_key=api_key,
        )

    def get_tool_schemas(self) -> list[dict[str, Any]]:
        """Publish the risk action tools plus the wrapped generic CRUD tools."""
        schemas = list(self._TOOL_SCHEMAS)
        if self._generic is not None:
            schemas.extend(self._generic.get_tool_schemas())
        return schemas

    # ---------- Handlers ----------

    def _handle_reset_override(
        self, *, params: dict[str, Any], auth_context: AuthContext, api_key: str
    ) -> ToolResult:
        """risk.reset_override — clear one manual automation override."""
        reject_unknown_params(
            params,
            ["id", "attribute", "change_reason"],
            "risk.reset_override",
        )
        risk_id = require_uuid(params, "id")

        attribute = params.get("attribute")
        if not isinstance(attribute, str) or not attribute.strip():
            return ToolResult.error("VALIDATION_ERROR", "'attribute' is required.")
        attribute = attribute.strip()

        change_reason = params.get("change_reason")
        if change_reason is not None and not isinstance(change_reason, str):
            return ToolResult.error(
                "VALIDATION_ERROR", "'change_reason' must be a string."
            )

        generic = self._generic
        if generic is None:
            return ToolResult.error(
                "INTERNAL_ERROR", "risk tool group is not initialized."
            )

        try:
            risk = generic._service.reset_manual_override(
                risk_id=risk_id,
                attribute=attribute,
                ctx=auth_context,
                change_reason=change_reason,
            )
            return ToolResult.ok({"data": generic._to_dict(risk)})
        except PermissionDeniedError as exc:
            return ToolResult.error("PERMISSION_DENIED", str(exc))
        except NotFoundError as exc:
            return ToolResult.error("NOT_FOUND", str(exc))
        except (ValidationError, ValueError) as exc:
            return ToolResult.error("VALIDATION_ERROR", str(exc))
        except Exception as exc:  # noqa: BLE001 — never leak internals (#1995)
            logger.warning("risk.reset_override service error: %s", exc)
            return ToolResult.error(
                "INTERNAL_ERROR", "reset_override could not be completed."
            )


__all__ = ["RiskActionToolGroup"]
