"""#2465 -- an unknown tool name names a valid alternative.

``needs.list`` used to answer only "Tool 'needs.list' not found in
StakeholderNeedsToolGroup.", which left an agent guessing and burned a turn.
``BaseToolGroup.execute_tool`` now appends the nearest valid names (or the
group's catalogue when nothing is close).
"""
from __future__ import annotations

from uuid import UUID

from auth_tenancy.context import AuthContext, AuthMethod
from mcp_server.protocol_handler import ToolResult
from mcp_server.tools.base import BaseToolGroup

CTX = AuthContext(
    user_id=UUID(int=1),
    tenant_id=UUID(int=2),
    active_roles=("admin",),
    auth_method=AuthMethod.API_KEY,
)


class _ProbeGroup(BaseToolGroup):
    """Minimal real group: two known tools, no services."""

    _TOOL_MAP = {"probe.read": "_read", "probe.query": "_query"}

    def _read(self, *, params, auth_context, api_key) -> ToolResult:
        return ToolResult.ok({})

    def _query(self, *, params, auth_context, api_key) -> ToolResult:
        return ToolResult.ok({})


def test_a_typo_suggests_the_nearest_valid_name() -> None:
    result = _ProbeGroup().execute_tool("probe.reed", {}, CTX, "reqlo_x")

    assert result.success is False
    assert result.error_code == "UNKNOWN_TOOL"
    assert "probe.read" in result.message


def test_a_far_off_name_lists_the_group_catalogue() -> None:
    result = _ProbeGroup().execute_tool("zzz", {}, CTX, "reqlo_x")

    assert result.error_code == "UNKNOWN_TOOL"
    assert "Available tools in this group" in result.message
    assert "probe.query" in result.message
