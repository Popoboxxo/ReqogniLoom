"""
Tests for COMP-MC-007 AdminToolGroup (REQ-L1-042).

leaf_id : COMP-MC-007
req_id  : REQ-L1-042 (Workspace-Lifecycle MCP-Wrapper),
          REQ-L2-MC-009 (direct ApplicationService access),
          REQ-L2-MC-012 (MCP audit trail)

Covers:
- workspace.close: calls service, audits, error mapping (NOT_FOUND, PERMISSION_DENIED, VALIDATION_ERROR)
- workspace.reactivate: calls service, audits, error mapping
- workspace.delete: calls service, audits, captcha mismatch mapped to VALIDATION_ERROR
- Fallthrough: workspace.get_context delegates to wrapped CrossCuttingToolGroup
- Unknown workspace.* tool returns UNKNOWN_TOOL via fallthrough
- Audit is written for every successful write tool, never on read tools
"""
from __future__ import annotations

from datetime import UTC, datetime
from unittest.mock import MagicMock, patch
from uuid import UUID

from application.base import (
    NotFoundError,
    PermissionDeniedError,
    ValidationError,
)
from auth_tenancy.context import AuthContext, AuthMethod
from mcp_server.protocol_handler import ToolResult
from mcp_server.tools.admin import AdminToolGroup

# ---------------------------------------------------------------------------
# Shared fixtures
# ---------------------------------------------------------------------------


ADMIN_CTX = AuthContext(
    user_id=UUID("00000000-0000-0000-0000-000000000001"),
    tenant_id=UUID("00000000-0000-0000-0000-000000000002"),
    active_roles=("admin",),
    auth_method=AuthMethod.API_KEY,
    api_key_id=UUID("00000000-0000-0000-0000-000000000003"),
)

EDITOR_CTX = AuthContext(
    user_id=UUID("00000000-0000-0000-0000-000000000001"),
    tenant_id=UUID("00000000-0000-0000-0000-000000000002"),
    active_roles=("editor",),
    auth_method=AuthMethod.API_KEY,
    api_key_id=UUID("00000000-0000-0000-0000-000000000003"),
)

VIEWER_CTX = AuthContext(
    user_id=UUID("00000000-0000-0000-0000-000000000001"),
    tenant_id=UUID("00000000-0000-0000-0000-000000000002"),
    active_roles=("viewer",),
    auth_method=AuthMethod.API_KEY,
    api_key_id=UUID("00000000-0000-0000-0000-000000000003"),
)

VALID_API_KEY = "reqlo_admin_test_key"
WORKSPACE_UUID = UUID("00000000-0000-0000-0000-000000000010")
WORKSPACE_NAME = "Production Workspace"


def _mock_workspace(
    *,
    id_val: UUID = None,
    name: str = WORKSPACE_NAME,
    description: str = "",
    is_active: bool = False,
    closed_at: datetime = None,
    closed_by_id: UUID = None,
) -> MagicMock:
    """Build a MagicMock that mimics a Workspace ORM instance."""
    ws = MagicMock()
    ws.id = id_val or WORKSPACE_UUID
    ws.name = name
    # #2297: the DTO publishes ``description`` now, so the mock must carry a
    # real value — an unset MagicMock attribute is not JSON-serialisable.
    ws.description = description
    ws.is_active = is_active
    ws.closed_at = closed_at
    ws.closed_by_id = closed_by_id
    return ws


def _mock_created_workspace(
    *,
    id_val: UUID = None,
    name: str = "Fresh Workspace",
    preset: dict | None = None,
    parent_workspace_id: UUID = None,
    created_at: datetime = None,
) -> MagicMock:
    """Build a MagicMock shaped like a freshly created/cloned Workspace."""
    ws = _mock_workspace(id_val=id_val, name=name, is_active=True)
    ws.preset = preset if preset is not None else {"tier": "standard"}
    ws.parent_workspace_id = parent_workspace_id
    ws.created_at = created_at
    return ws


# ---------------------------------------------------------------------------
# AdminToolGroup tests
# ---------------------------------------------------------------------------


class TestAdminToolGroup:
    """Unit tests for AdminToolGroup lifecycle tools."""

    def _group(self, service=None, cross_cutting=None):
        """Build an AdminToolGroup with mocked dependencies."""
        service = service or MagicMock()
        cross_cutting = cross_cutting or MagicMock()
        return (
            AdminToolGroup(service=service, cross_cutting=cross_cutting),
            service,
            cross_cutting,
        )

    # ------------------------------------------------------------------
    # workspace.close
    # ------------------------------------------------------------------

    @patch("mcp_server.tools.admin.write_mcp_audit")
    def test_workspace_close_calls_service_and_audits(self, mock_audit):
        group, svc, _ = self._group()
        ws = _mock_workspace(is_active=False, closed_at=datetime.now(UTC))
        svc.close_workspace.return_value = ws

        result = group.execute_tool(
            tool_name="workspace.close",
            params={"workspace_id": str(WORKSPACE_UUID)},
            auth_context=ADMIN_CTX,
            api_key=VALID_API_KEY,
        )

        assert result.success is True
        assert result.data["workspace"]["id"] == str(WORKSPACE_UUID)
        assert result.data["workspace"]["is_active"] is False
        svc.close_workspace.assert_called_once_with(WORKSPACE_UUID, ADMIN_CTX)
        mock_audit.assert_called_once()
        audit_kwargs = mock_audit.call_args.kwargs
        assert audit_kwargs["tool_name"] == "workspace.close"
        assert audit_kwargs["operation"] == "workspace.close"
        assert audit_kwargs["entity_type"] == "Workspace"
        assert audit_kwargs["entity_id"] == WORKSPACE_UUID

    def test_workspace_close_missing_workspace_id_returns_validation_error(self):
        group, svc, _ = self._group()
        result = group.execute_tool(
            tool_name="workspace.close",
            params={},
            auth_context=ADMIN_CTX,
            api_key=VALID_API_KEY,
        )
        assert result.success is False
        assert result.error_code == "VALIDATION_ERROR"
        svc.close_workspace.assert_not_called()

    def test_workspace_close_invalid_uuid_returns_validation_error(self):
        group, svc, _ = self._group()
        result = group.execute_tool(
            tool_name="workspace.close",
            params={"workspace_id": "not-a-uuid"},
            auth_context=ADMIN_CTX,
            api_key=VALID_API_KEY,
        )
        assert result.success is False
        assert result.error_code == "VALIDATION_ERROR"
        svc.close_workspace.assert_not_called()

    def test_workspace_close_not_found(self):
        group, svc, _ = self._group()
        svc.close_workspace.side_effect = NotFoundError("Workspace not found")

        result = group.execute_tool(
            tool_name="workspace.close",
            params={"workspace_id": str(WORKSPACE_UUID)},
            auth_context=ADMIN_CTX,
            api_key=VALID_API_KEY,
        )
        assert result.success is False
        assert result.error_code == "NOT_FOUND"

    def test_workspace_close_permission_denied(self):
        group, svc, _ = self._group()
        svc.close_workspace.side_effect = PermissionDeniedError("admin required")

        result = group.execute_tool(
            tool_name="workspace.close",
            params={"workspace_id": str(WORKSPACE_UUID)},
            auth_context=EDITOR_CTX,
            api_key=VALID_API_KEY,
        )
        assert result.success is False
        assert result.error_code == "PERMISSION_DENIED"

    def test_workspace_close_validation_error(self):
        group, svc, _ = self._group()
        svc.close_workspace.side_effect = ValidationError("invalid state")

        result = group.execute_tool(
            tool_name="workspace.close",
            params={"workspace_id": str(WORKSPACE_UUID)},
            auth_context=ADMIN_CTX,
            api_key=VALID_API_KEY,
        )
        assert result.success is False
        assert result.error_code == "VALIDATION_ERROR"

    # ------------------------------------------------------------------
    # workspace.reactivate
    # ------------------------------------------------------------------

    @patch("mcp_server.tools.admin.write_mcp_audit")
    def test_workspace_reactivate_calls_service_and_audits(self, mock_audit):
        group, svc, _ = self._group()
        ws = _mock_workspace(is_active=True, closed_at=None, closed_by_id=None)
        svc.reactivate_workspace.return_value = ws

        result = group.execute_tool(
            tool_name="workspace.reactivate",
            params={"workspace_id": str(WORKSPACE_UUID)},
            auth_context=ADMIN_CTX,
            api_key=VALID_API_KEY,
        )

        assert result.success is True
        assert result.data["workspace"]["is_active"] is True
        assert result.data["workspace"]["closed_at"] is None
        svc.reactivate_workspace.assert_called_once_with(WORKSPACE_UUID, ADMIN_CTX)
        mock_audit.assert_called_once()
        audit_kwargs = mock_audit.call_args.kwargs
        assert audit_kwargs["tool_name"] == "workspace.reactivate"
        assert audit_kwargs["operation"] == "workspace.reactivate"

    def test_workspace_reactivate_not_found(self):
        group, svc, _ = self._group()
        svc.reactivate_workspace.side_effect = NotFoundError("Workspace not found")

        result = group.execute_tool(
            tool_name="workspace.reactivate",
            params={"workspace_id": str(WORKSPACE_UUID)},
            auth_context=ADMIN_CTX,
            api_key=VALID_API_KEY,
        )
        assert result.success is False
        assert result.error_code == "NOT_FOUND"

    def test_workspace_reactivate_permission_denied(self):
        group, svc, _ = self._group()
        svc.reactivate_workspace.side_effect = PermissionDeniedError("admin required")

        result = group.execute_tool(
            tool_name="workspace.reactivate",
            params={"workspace_id": str(WORKSPACE_UUID)},
            auth_context=EDITOR_CTX,
            api_key=VALID_API_KEY,
        )
        assert result.success is False
        assert result.error_code == "PERMISSION_DENIED"

    def test_workspace_reactivate_missing_workspace_id_returns_validation_error(self):
        group, svc, _ = self._group()
        result = group.execute_tool(
            tool_name="workspace.reactivate",
            params={},
            auth_context=ADMIN_CTX,
            api_key=VALID_API_KEY,
        )
        assert result.success is False
        assert result.error_code == "VALIDATION_ERROR"
        svc.reactivate_workspace.assert_not_called()

    # ------------------------------------------------------------------
    # workspace.delete
    # ------------------------------------------------------------------

    @patch("mcp_server.tools.admin.write_mcp_audit")
    def test_workspace_delete_calls_service_and_audits(self, mock_audit):
        group, svc, _ = self._group()
        svc.delete_workspace.return_value = None

        result = group.execute_tool(
            tool_name="workspace.delete",
            params={
                "workspace_id": str(WORKSPACE_UUID),
                "confirmation_text": WORKSPACE_NAME,
            },
            auth_context=ADMIN_CTX,
            api_key=VALID_API_KEY,
        )

        assert result.success is True
        assert result.data == {"deleted": True, "workspace_id": str(WORKSPACE_UUID)}
        svc.delete_workspace.assert_called_once_with(
            workspace_id=WORKSPACE_UUID,
            confirmation_text=WORKSPACE_NAME,
            ctx=ADMIN_CTX,
        )
        mock_audit.assert_called_once()
        audit_kwargs = mock_audit.call_args.kwargs
        assert audit_kwargs["tool_name"] == "workspace.delete"
        assert audit_kwargs["operation"] == "workspace.delete"
        assert audit_kwargs["entity_id"] == WORKSPACE_UUID

    def test_workspace_delete_captcha_mismatch_returns_validation_error(self):
        group, svc, _ = self._group()
        # The service raises ValidationError when confirmation_text does not
        # match the workspace name; MCP wrapper must propagate as
        # VALIDATION_ERROR without rewriting the message.
        svc.delete_workspace.side_effect = ValidationError(
            f"Confirmation mismatch: expected '{WORKSPACE_NAME}', got 'wrong'"
        )

        result = group.execute_tool(
            tool_name="workspace.delete",
            params={
                "workspace_id": str(WORKSPACE_UUID),
                "confirmation_text": "wrong",
            },
            auth_context=ADMIN_CTX,
            api_key=VALID_API_KEY,
        )
        assert result.success is False
        assert result.error_code == "VALIDATION_ERROR"
        assert "Confirmation mismatch" in result.message

    def test_workspace_delete_not_found(self):
        group, svc, _ = self._group()
        svc.delete_workspace.side_effect = NotFoundError("Workspace not found")

        result = group.execute_tool(
            tool_name="workspace.delete",
            params={
                "workspace_id": str(WORKSPACE_UUID),
                "confirmation_text": WORKSPACE_NAME,
            },
            auth_context=ADMIN_CTX,
            api_key=VALID_API_KEY,
        )
        assert result.success is False
        assert result.error_code == "NOT_FOUND"

    def test_workspace_delete_permission_denied(self):
        group, svc, _ = self._group()
        svc.delete_workspace.side_effect = PermissionDeniedError("admin required")

        result = group.execute_tool(
            tool_name="workspace.delete",
            params={
                "workspace_id": str(WORKSPACE_UUID),
                "confirmation_text": WORKSPACE_NAME,
            },
            auth_context=EDITOR_CTX,
            api_key=VALID_API_KEY,
        )
        assert result.success is False
        assert result.error_code == "PERMISSION_DENIED"

    def test_workspace_delete_missing_confirmation_text_returns_validation_error(self):
        group, svc, _ = self._group()
        result = group.execute_tool(
            tool_name="workspace.delete",
            params={"workspace_id": str(WORKSPACE_UUID)},
            auth_context=ADMIN_CTX,
            api_key=VALID_API_KEY,
        )
        assert result.success is False
        assert result.error_code == "VALIDATION_ERROR"
        svc.delete_workspace.assert_not_called()

    def test_workspace_delete_missing_workspace_id_returns_validation_error(self):
        group, svc, _ = self._group()
        result = group.execute_tool(
            tool_name="workspace.delete",
            params={"confirmation_text": WORKSPACE_NAME},
            auth_context=ADMIN_CTX,
            api_key=VALID_API_KEY,
        )
        assert result.success is False
        assert result.error_code == "VALIDATION_ERROR"
        svc.delete_workspace.assert_not_called()

    # ------------------------------------------------------------------
    # workspace.get_preferences (read-only)
    # ------------------------------------------------------------------

    def test_get_preferences_returns_workspace_config_fields(self):
        """workspace.get_preferences returns the 5 config fields from Workspace."""
        group, svc, _ = self._group()
        ws = _mock_workspace()
        ws.preset = {"type": "standard"}
        ws.ai_prompts = {"level_1": "prompt text"}
        ws.decomposition_link_type = "decomposes"
        ws.default_link_type = "derives-from"
        ws.language = "en"
        svc.get_workspace.return_value = ws

        result = group.execute_tool(
            tool_name="workspace.get_preferences",
            params={"workspace_id": str(WORKSPACE_UUID)},
            auth_context=ADMIN_CTX,
            api_key=VALID_API_KEY,
        )

        assert result.success is True
        assert "result" in result.data
        data = result.data["result"]
        assert data["workspace_id"] == str(WORKSPACE_UUID)
        assert "preset" in data
        assert data["preset"] == {"type": "standard"}
        assert "ai_prompts" in data
        assert data["ai_prompts"] == {"level_1": "prompt text"}
        assert "decomposition_link_type" in data
        assert data["decomposition_link_type"] == "decomposes"
        assert "default_link_type" in data
        assert data["default_link_type"] == "derives-from"
        assert "language" in data
        assert data["language"] == "en"
        svc.get_workspace.assert_called_once_with(WORKSPACE_UUID, ADMIN_CTX)

    def test_get_preferences_exposes_one_language_from_the_preset(self):
        """#2029: preset.language is authoritative; the legacy column is stale.

        The preset blob is returned intact and the top-level language agrees
        with it instead of reporting a second, conflicting value.
        """
        group, svc, _ = self._group()
        ws = _mock_workspace()
        ws.preset = {"tier": "standard", "language": "de"}
        ws.ai_prompts = {}
        ws.decomposition_link_type = "decomposes"
        ws.default_link_type = "derives-from"
        ws.language = "en"  # stale legacy column (#2029)
        svc.get_workspace.return_value = ws

        result = group.execute_tool(
            tool_name="workspace.get_preferences",
            params={"workspace_id": str(WORKSPACE_UUID)},
            auth_context=ADMIN_CTX,
            api_key=VALID_API_KEY,
        )

        assert result.success is True
        data = result.data["result"]
        assert data["preset"] == {"tier": "standard", "language": "de"}
        assert data["language"] == "de"
        assert data["language"] == data["preset"]["language"]

    def test_get_preferences_not_found(self):
        """workspace.get_preferences returns NOT_FOUND when workspace missing."""
        group, svc, _ = self._group()
        svc.get_workspace.side_effect = NotFoundError("Workspace not found")

        result = group.execute_tool(
            tool_name="workspace.get_preferences",
            params={"workspace_id": str(WORKSPACE_UUID)},
            auth_context=ADMIN_CTX,
            api_key=VALID_API_KEY,
        )
        assert result.success is False
        assert result.error_code == "NOT_FOUND"

    def test_get_preferences_missing_workspace_id_returns_validation_error(self):
        """workspace.get_preferences requires workspace_id parameter."""
        group, svc, _ = self._group()
        result = group.execute_tool(
            tool_name="workspace.get_preferences",
            params={},
            auth_context=ADMIN_CTX,
            api_key=VALID_API_KEY,
        )
        assert result.success is False
        assert result.error_code == "VALIDATION_ERROR"
        svc.get_workspace.assert_not_called()

    # ------------------------------------------------------------------
    # Fallthrough: workspace.get_context + unknown workspace.* tools
    # ------------------------------------------------------------------

    def test_workspace_get_context_falls_through_to_cross_cutting(self):
        group, _, cross_cutting = self._group()
        cross_cutting.execute_tool.return_value = ToolResult.ok(
            {"workspace_context": {"tenant_id": str(ADMIN_CTX.tenant_id)}}
        )

        result = group.execute_tool(
            tool_name="workspace.get_context",
            params={},
            auth_context=ADMIN_CTX,
            api_key=VALID_API_KEY,
        )

        assert result.success is True
        assert result.data["workspace_context"]["tenant_id"] == str(ADMIN_CTX.tenant_id)
        cross_cutting.execute_tool.assert_called_once()
        call_kwargs = cross_cutting.execute_tool.call_args.kwargs
        assert call_kwargs["tool_name"] == "workspace.get_context"
        assert call_kwargs["auth_context"] is ADMIN_CTX

    def test_unknown_workspace_tool_falls_through_and_returns_unknown_tool(self):
        """A non-lifecycle workspace.* tool the wrapped group also does not
        know about must still return UNKNOWN_TOOL (via fallthrough)."""
        group, _, cross_cutting = self._group()
        cross_cutting.execute_tool.return_value = ToolResult.error(
            "UNKNOWN_TOOL", "Tool 'workspace.does_not_exist' not found."
        )

        result = group.execute_tool(
            tool_name="workspace.does_not_exist",
            params={},
            auth_context=ADMIN_CTX,
            api_key=VALID_API_KEY,
        )
        assert result.success is False
        assert result.error_code == "UNKNOWN_TOOL"
        cross_cutting.execute_tool.assert_called_once()

    def test_lifecycle_handler_does_not_call_cross_cutting(self):
        """Lifecycle tools must be handled locally — the wrapped
        CrossCuttingToolGroup must NOT be invoked for them."""
        group, svc, cross_cutting = self._group()
        ws = _mock_workspace(is_active=False, closed_at=datetime.now(UTC))
        svc.close_workspace.return_value = ws

        with patch("mcp_server.tools.admin.write_mcp_audit"):
            group.execute_tool(
                tool_name="workspace.close",
                params={"workspace_id": str(WORKSPACE_UUID)},
                auth_context=ADMIN_CTX,
                api_key=VALID_API_KEY,
            )

        cross_cutting.execute_tool.assert_not_called()


# ---------------------------------------------------------------------------
# workspace.create / workspace.clone (#2233 follow-ups)
# ---------------------------------------------------------------------------


class TestWorkspaceCreateTool:
    """``workspace.create`` — the MCP twin of ``POST /api/v1/workspaces/``."""

    def _group(self, service=None):
        service = service or MagicMock()
        return AdminToolGroup(service=service, cross_cutting=MagicMock()), service

    @patch("mcp_server.tools.admin.write_mcp_audit")
    def test_forwards_the_documented_defaults_and_audits(self, mock_audit):
        group, svc = self._group()
        ws = _mock_created_workspace(created_at=datetime.now(UTC))
        svc.create_workspace.return_value = ws

        result = group.execute_tool(
            tool_name="workspace.create",
            params={"name": "  Fresh Workspace  "},
            auth_context=EDITOR_CTX,
            api_key=VALID_API_KEY,
        )

        assert result.success is True
        assert result.data["workspace"]["id"] == str(WORKSPACE_UUID)
        assert result.data["workspace"]["parent_workspace_id"] is None
        svc.create_workspace.assert_called_once_with(
            ctx=EDITOR_CTX,
            name="Fresh Workspace",
            preset="standard",
            terminology_profile="se_mode",
            language="de",
        )
        audit_kwargs = mock_audit.call_args.kwargs
        assert audit_kwargs["tool_name"] == "workspace.create"
        assert audit_kwargs["operation"] == "workspace.create"
        assert audit_kwargs["entity_type"] == "Workspace"
        assert audit_kwargs["entity_id"] == WORKSPACE_UUID
        assert audit_kwargs["details"]["preset"] == "standard"

    @patch("mcp_server.tools.admin.write_mcp_audit")
    def test_accepts_the_round_tripped_preset_object_shape(self, mock_audit):
        """GH-411: a GET response round-tripped back must not be rejected."""
        group, svc = self._group()
        svc.create_workspace.return_value = _mock_created_workspace()

        result = group.execute_tool(
            tool_name="workspace.create",
            params={"name": "X", "preset": {"tier": "extended", "name": "extended"}},
            auth_context=EDITOR_CTX,
            api_key=VALID_API_KEY,
        )

        assert result.success is True
        assert svc.create_workspace.call_args.kwargs["preset"] == "extended"

    @patch("mcp_server.tools.admin.write_mcp_audit")
    def test_forwards_configuration_fields(self, mock_audit):
        group, svc = self._group()
        svc.create_workspace.return_value = _mock_created_workspace()

        result = group.execute_tool(
            tool_name="workspace.create",
            params={
                "name": "Configured",
                "terminology_profile": "dev_mode",
                "language": "en",
                "theme": "dark",
                "decomposition_link_type": "decomposes",
                "default_link_type": "derives-from",
                "goals_enabled": True,
                "goals_ai_enabled": "false",
                "glossary_reference_mode": "always_head",
                "ai_language": "en",
            },
            auth_context=EDITOR_CTX,
            api_key=VALID_API_KEY,
        )

        assert result.success is True
        kwargs = svc.create_workspace.call_args.kwargs
        assert kwargs["terminology_profile"] == "dev_mode"
        assert kwargs["language"] == "en"
        assert kwargs["theme"] == "dark"
        assert kwargs["decomposition_link_type"] == "decomposes"
        assert kwargs["default_link_type"] == "derives-from"
        assert kwargs["goals_enabled"] is True
        assert kwargs["goals_ai_enabled"] is False
        # Parity with WorkspaceViewSet.create's ``_creatable`` tuple: these
        # two are forwarded only when supplied (GH-2214 follow-up).
        assert kwargs["glossary_reference_mode"] == "always_head"
        assert kwargs["ai_language"] == "en"

    @patch("mcp_server.tools.admin.write_mcp_audit")
    def test_create_schema_advertises_glossary_and_ai_language(self, mock_audit):
        """The two forwarded fields must be published, optional properties."""
        group, _svc = self._group()
        schema = {
            s["name"]: s for s in group.get_tool_schemas()
        }["workspace.create"]
        properties = schema["inputSchema"]["properties"]
        assert properties["glossary_reference_mode"]["enum"] == [
            "pinned",
            "always_head",
        ]
        assert properties["ai_language"]["enum"] == ["auto", "de", "en"]
        assert "glossary_reference_mode" not in schema["inputSchema"]["required"]
        assert "ai_language" not in schema["inputSchema"]["required"]

    def test_invalid_preset_shape_is_a_validation_error(self):
        group, svc = self._group()
        result = group.execute_tool(
            tool_name="workspace.create",
            params={"name": "X", "preset": ["standard"]},
            auth_context=EDITOR_CTX,
            api_key=VALID_API_KEY,
        )
        assert result.success is False
        assert result.error_code == "VALIDATION_ERROR"
        svc.create_workspace.assert_not_called()

    def test_unknown_parameter_is_rejected(self):
        group, svc = self._group()
        result = group.execute_tool(
            tool_name="workspace.create",
            params={"name": "X", "bogus": 1},
            auth_context=EDITOR_CTX,
            api_key=VALID_API_KEY,
        )
        assert result.success is False
        assert result.error_code == "VALIDATION_ERROR"
        svc.create_workspace.assert_not_called()

    def test_missing_name_is_a_validation_error(self):
        group, svc = self._group()
        result = group.execute_tool(
            tool_name="workspace.create",
            params={},
            auth_context=EDITOR_CTX,
            api_key=VALID_API_KEY,
        )
        assert result.success is False
        assert result.error_code == "VALIDATION_ERROR"
        svc.create_workspace.assert_not_called()

    def test_permission_denied_from_service(self):
        group, svc = self._group()
        svc.create_workspace.side_effect = PermissionDeniedError(
            "write operation requires at least 'editor' role"
        )
        result = group.execute_tool(
            tool_name="workspace.create",
            params={"name": "X"},
            auth_context=VIEWER_CTX,
            api_key=VALID_API_KEY,
        )
        assert result.success is False
        assert result.error_code == "PERMISSION_DENIED"

    def test_service_validation_error_is_mapped(self):
        group, svc = self._group()
        svc.create_workspace.side_effect = ValidationError("Invalid preset 'x'")
        result = group.execute_tool(
            tool_name="workspace.create",
            params={"name": "X", "preset": "x"},
            auth_context=EDITOR_CTX,
            api_key=VALID_API_KEY,
        )
        assert result.success is False
        assert result.error_code == "VALIDATION_ERROR"


class TestWorkspaceCloneTool:
    """``workspace.clone`` — the MCP twin of ``POST /workspaces/{pk}/clone/``."""

    def _group(self, service=None):
        service = service or MagicMock()
        return AdminToolGroup(service=service, cross_cutting=MagicMock()), service

    @patch("mcp_server.tools.admin.write_mcp_audit")
    def test_calls_service_with_source_and_target_and_audits(self, mock_audit):
        group, svc = self._group()
        clone_id = UUID("00000000-0000-0000-0000-0000000000aa")
        svc.clone_workspace.return_value = _mock_created_workspace(
            id_val=clone_id,
            name="Sandbox",
            parent_workspace_id=WORKSPACE_UUID,
        )

        result = group.execute_tool(
            tool_name="workspace.clone",
            params={
                "workspace_id": str(WORKSPACE_UUID),
                "target_name": "  Sandbox  ",
            },
            auth_context=EDITOR_CTX,
            api_key=VALID_API_KEY,
        )

        assert result.success is True
        assert result.data["workspace"]["id"] == str(clone_id)
        assert result.data["workspace"]["parent_workspace_id"] == str(WORKSPACE_UUID)
        svc.clone_workspace.assert_called_once_with(
            ctx=EDITOR_CTX,
            source_id=WORKSPACE_UUID,
            target_name="Sandbox",
        )
        audit_kwargs = mock_audit.call_args.kwargs
        assert audit_kwargs["tool_name"] == "workspace.clone"
        assert audit_kwargs["operation"] == "workspace.clone"
        assert audit_kwargs["entity_id"] == clone_id
        assert audit_kwargs["details"] == {
            "source_id": str(WORKSPACE_UUID),
            "target_name": "Sandbox",
        }

    def test_missing_workspace_id_is_a_validation_error(self):
        group, svc = self._group()
        result = group.execute_tool(
            tool_name="workspace.clone",
            params={"target_name": "Sandbox"},
            auth_context=EDITOR_CTX,
            api_key=VALID_API_KEY,
        )
        assert result.success is False
        assert result.error_code == "VALIDATION_ERROR"
        svc.clone_workspace.assert_not_called()

    def test_missing_or_blank_target_name_is_a_validation_error(self):
        group, svc = self._group()
        for params in (
            {"workspace_id": str(WORKSPACE_UUID)},
            {"workspace_id": str(WORKSPACE_UUID), "target_name": "   "},
        ):
            result = group.execute_tool(
                tool_name="workspace.clone",
                params=params,
                auth_context=EDITOR_CTX,
                api_key=VALID_API_KEY,
            )
            assert result.success is False
            assert result.error_code == "VALIDATION_ERROR"
        svc.clone_workspace.assert_not_called()

    def test_unknown_parameter_is_rejected(self):
        group, svc = self._group()
        result = group.execute_tool(
            tool_name="workspace.clone",
            params={
                "workspace_id": str(WORKSPACE_UUID),
                "target_name": "Sandbox",
                "source_id": str(WORKSPACE_UUID),
            },
            auth_context=EDITOR_CTX,
            api_key=VALID_API_KEY,
        )
        assert result.success is False
        assert result.error_code == "VALIDATION_ERROR"
        svc.clone_workspace.assert_not_called()

    def test_not_found_and_permission_denied_are_mapped(self):
        group, svc = self._group()
        svc.clone_workspace.side_effect = NotFoundError("Workspace not found")
        result = group.execute_tool(
            tool_name="workspace.clone",
            params={"workspace_id": str(WORKSPACE_UUID), "target_name": "S"},
            auth_context=EDITOR_CTX,
            api_key=VALID_API_KEY,
        )
        assert result.error_code == "NOT_FOUND"

        svc.clone_workspace.side_effect = PermissionDeniedError("nope")
        result = group.execute_tool(
            tool_name="workspace.clone",
            params={"workspace_id": str(WORKSPACE_UUID), "target_name": "S"},
            auth_context=VIEWER_CTX,
            api_key=VALID_API_KEY,
        )
        assert result.error_code == "PERMISSION_DENIED"


# ---------------------------------------------------------------------------
# Constructor / wiring tests
# ---------------------------------------------------------------------------


class TestAdminToolGroupWiring:
    def test_default_constructor_uses_real_services(self):
        """Without args, the group instantiates real WorkspaceService and
        CrossCuttingToolGroup. We only assert the attributes are set —
        actual construction must not raise at import time."""
        group = AdminToolGroup()
        assert group._service is not None
        assert group._cross_cutting is not None

    def test_tool_map_covers_the_published_workspace_surface(self):
        """Guard against accidental additions or removals.

        #2214 wave 3 widened the group from the six lifecycle tools to the
        twelve the ``workspace`` prefix publishes: the six configuration
        writes join the five lifecycle tools and the read-only
        ``workspace.get_preferences`` (``workspace.get_context`` is *not* here —
        it stays in ``CrossCuttingToolGroup`` and is reached by prefix
        fallthrough).
        """
        assert set(AdminToolGroup._TOOL_MAP.keys()) == {
            "workspace.create",
            "workspace.clone",
            "workspace.close",
            "workspace.reactivate",
            "workspace.delete",
            "workspace.get_preferences",
            "workspace.update",
            "workspace.set_preset",
            "workspace.set_tiers",
            "workspace.set_review_policy",
            "workspace.context_graph_settings",
            "workspace.rebuild_context_graph",
        }
