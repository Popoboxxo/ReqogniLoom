"""
Tests for COMP-MC-010 AuditToolGroup (REQ-L1-046 admin observability).

leaf_id : COMP-MC-010
req_id  : REQ-L1-046 (admin DR / observability),
          REQ-L2-MC-009 (direct ApplicationService access),
          REQ-L2-MC-011 (structured error response),
          REQ-L2-MC-012 (MCP audit trail)

Covers:
- audit.query: filter validation, success, service error mapping (NOT_FOUND,
  PERMISSION_DENIED, VALIDATION_ERROR), pagination
- events.dlq_list: filter validation, success, error mapping
- events.dlq_replay: required event_id, success, NOT_FOUND, audit written
- Admin role enforcement: non-admin roles always get PERMISSION_DENIED
  BEFORE the service is called.
- Unknown tool returns UNKNOWN_TOOL
- ToolGroup is registered under the ``audit`` and ``events`` prefixes in
  the registry; events.dlq_replay is in _WRITE_TOOL_PREFIXES.
- E2E: JSON-RPC pipeline reaches the AuditToolGroup handlers.
"""
from __future__ import annotations

import json
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any
from unittest.mock import MagicMock, patch
from uuid import UUID, uuid4

import pytest

from application.audit_service import SuppressionView
from application.base import (
    NotFoundError,
    PermissionDeniedError,
    SuppressionExpiredError,
    ValidationError,
    WaiverFindingNotBlockingError,
    WaiverReasonPolicyViolation,
)
from application.dlq_service import _DlqSnapshot
from auth_tenancy.context import AuthContext, AuthMethod, IdentityClaims
from auth_tenancy.errors import AuthenticationFailed
from auth_tenancy.services import Operation
from baseline.models import BaselineGateWaiver
from mcp_server.protocol_handler import (
    _PROTOCOL_ERROR_CODES,
    ERROR_CODE_MAP,
    ERROR_CODES,
    ProtocolHandler,
)
from mcp_server.tool_registry import (
    _GOVERNANCE_TOOL_NAMES,
    _GOVERNANCE_TOOL_NAMESPACES,
    _READ_ONLY_TOOL_NAMES,
    _WRITE_TOOL_PREFIXES,
    ToolRegistry,
)
from mcp_server.tools.audit import AuditToolGroup
from mcp_server.tools.base import McpAuditWriteError, write_mcp_audit
from persistence.models import Tenant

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

VALID_API_KEY = "reqlo_admin_audit_key"
EVENT_UUID = UUID("00000000-0000-0000-0000-0000000000aa")
WORKSPACE_ID = UUID("00000000-0000-0000-0000-0000000000bb")
WORKSPACE_UUID = UUID("00000000-0000-0000-0000-0000000000bb")
ENTITY_UUID = UUID("00000000-0000-0000-0000-0000000000cc")


def _real_audit_report():
    """Build a real ``AuditReport`` (not a MagicMock) for shape assertions.

    #1382/FR-04: mocking ``to_dict()`` let the MCP tests pass while the real
    report shape drifted. This instance exercises ``AuditReport.to_dict()``
    itself, so the counts/page_counts/next_offset contract is checked end to
    end through the tool handler.
    """
    from application.audit_service import AuditFindingView, AuditReport
    from traceability.audit import Finding, Severity
    from traceability.audit.remediation import RemediationProposal

    view = AuditFindingView(
        index=0,
        finding=Finding("TRACE-P1", Severity.BLOCKER, "blocked", ()),
        remediation=RemediationProposal.manual("TRACE-P1", "fix by hand"),
        suppressed=True,
    )
    return AuditReport(
        tier="standard",
        scope="project",
        scope_artifact_id=None,
        findings=[view],
        truncated=True,
        total_findings_available=6,
        total_blockers_available=3,
        total_warnings_available=2,
        offset=0,
        total_suppressed_available=1,
        total_suppressed_blockers_available=1,
        suppressed_filtered=1,
        next_offset=1,
    )


def _mock_audit_entry(
    *,
    id_val: UUID = None,
    actor: str = "user-1",
    op: str = "create",
    entity_type: str = "Requirement",
    entity_id: UUID = None,
    timestamp: datetime = None,
    change_reason: str = "",
    source: str = "rest",
) -> MagicMock:
    """Build a MagicMock that mimics an AuditEntry ORM instance."""
    row = MagicMock()
    row.id = id_val or uuid4()
    row.actor = actor
    row.actor_type = "user"
    row.op = op
    row.entity_type = entity_type
    row.entity_id = entity_id or ENTITY_UUID
    row.entity_version = 1
    row.change_reason = change_reason
    row.source = source
    row.client_name = None
    row.timestamp = timestamp or datetime(2026, 1, 1, 12, 0, 0, tzinfo=UTC)
    return row


def _mock_dlq_row(
    *,
    event_id: UUID = None,
    event_type: str = "RequirementCreated",
    retry_count: int = 5,
    error_message: str = "max retries exceeded",
    moved_at: datetime = None,
) -> MagicMock:
    """Build a MagicMock that mimics a DomainEventDLQ ORM instance."""
    row = MagicMock()
    row.id = uuid4()
    row.event_id = event_id or EVENT_UUID
    row.event_type = event_type
    row.workspace_id = WORKSPACE_UUID
    row.entity_id = ENTITY_UUID
    row.payload = {"foo": "bar"}
    row.error_message = error_message
    row.retry_count = retry_count
    row.moved_at = moved_at or datetime(2026, 1, 1, 12, 0, 0, tzinfo=UTC)
    return row


def _mock_dlq_snapshot(
    *,
    event_id: UUID = None,
    event_type: str = "RequirementCreated",
    retry_count: int = 5,
) -> _DlqSnapshot:
    """Build an in-memory _DlqSnapshot (replay return value)."""
    return _DlqSnapshot(
        event_id=event_id or EVENT_UUID,
        event_type=event_type,
        workspace_id=WORKSPACE_UUID,
        entity_id=ENTITY_UUID,
        payload={"foo": "bar"},
        error_message="max retries exceeded",
        retry_count=retry_count,
    )


def _mock_paginated_result(*, entries=None, total=None, page=1, page_size=100):
    """Build a MagicMock that mimics a PaginatedAuditResult."""
    r = MagicMock()
    r.entries = entries or []
    r.total = total if total is not None else len(r.entries)
    r.page = page
    r.page_size = page_size
    return r


# ---------------------------------------------------------------------------
# AuditToolGroup unit tests
# ---------------------------------------------------------------------------


class TestAuditToolGroup:
    """Unit tests for the audit.query / events.dlq_list / events.dlq_replay tools."""

    def _group(self, dlq=None):
        """Build an AuditToolGroup with a mocked DlqService."""
        dlq = dlq or MagicMock()
        return AuditToolGroup(dlq_service=dlq), dlq

    # ------------------------------------------------------------------
    # Admin gate (all three handlers)
    # ------------------------------------------------------------------

    def test_audit_query_with_editor_role_returns_permission_denied(self):
        group, _ = self._group()
        with patch("mcp_server.tools.audit.audit_query") as mock_query:
            result = group.execute_tool(
                tool_name="audit.query",
                params={},
                auth_context=EDITOR_CTX,
                api_key=VALID_API_KEY,
            )
        assert result.success is False
        assert result.error_code == "PERMISSION_DENIED"
        mock_query.assert_not_called()

    def test_audit_query_with_viewer_role_returns_permission_denied(self):
        group, _ = self._group()
        with patch("mcp_server.tools.audit.audit_query") as mock_query:
            result = group.execute_tool(
                tool_name="audit.query",
                params={},
                auth_context=VIEWER_CTX,
                api_key=VALID_API_KEY,
            )
        assert result.success is False
        assert result.error_code == "PERMISSION_DENIED"
        mock_query.assert_not_called()

    def test_audit_query_author_tier_key_with_admin_role_is_denied(self):
        """#2034: the admin ROLE alone is not enough. audit.query is a READ
        tool at the key-scope gate, so an AUTHOR-tier key whose owner holds
        the admin role used to read the tenant-wide audit log. The governance
        tier check (mirroring audit.waivers) must deny it BEFORE the service.
        Would FAIL before the fix."""
        author_admin_ctx = replace(ADMIN_CTX, scope="author")
        group, _ = self._group()
        with patch("mcp_server.tools.audit.audit_query") as mock_query:
            result = group.execute_tool(
                tool_name="audit.query",
                params={},
                auth_context=author_admin_ctx,
                api_key=VALID_API_KEY,
            )
        assert result.success is False
        assert result.error_code == "PERMISSION_DENIED"
        mock_query.assert_not_called()

    @patch("mcp_server.tools.audit.TenantContext.set_tenant")
    @patch("mcp_server.tools.audit.audit_query")
    def test_audit_query_admin_tier_key_with_admin_role_succeeds(
        self, mock_query, mock_set_tenant
    ):
        """The ADMIN-tier key (default legacy 'write' scope) still passes
        BOTH gates — the role gate and the new governance-tier gate."""
        group, _ = self._group()
        mock_query.return_value = _mock_paginated_result(entries=[], total=0)
        result = group.execute_tool(
            tool_name="audit.query",
            params={},
            auth_context=ADMIN_CTX,
            api_key=VALID_API_KEY,
        )
        assert result.success is True
        mock_query.assert_called_once()

    def test_dlq_list_with_editor_role_returns_permission_denied(self):
        group, dlq = self._group()
        result = group.execute_tool(
            tool_name="events.dlq_list",
            params={},
            auth_context=EDITOR_CTX,
            api_key=VALID_API_KEY,
        )
        assert result.success is False
        assert result.error_code == "PERMISSION_DENIED"
        dlq.list_dlq.assert_not_called()

    def test_dlq_replay_with_editor_role_returns_permission_denied(self):
        group, dlq = self._group()
        result = group.execute_tool(
            tool_name="events.dlq_replay",
            params={"event_id": str(EVENT_UUID), "workspace_id": str(WORKSPACE_ID)},
            auth_context=EDITOR_CTX,
            api_key=VALID_API_KEY,
        )
        assert result.success is False
        assert result.error_code == "PERMISSION_DENIED"
        dlq.replay_dlq_event.assert_not_called()

    # ------------------------------------------------------------------
    # audit.query
    # ------------------------------------------------------------------

    @patch("mcp_server.tools.audit.TenantContext.set_tenant")
    @patch("mcp_server.tools.audit.audit_query")
    def test_audit_query_calls_service_and_returns_entries(self, mock_query, mock_set_tenant):
        group, _ = self._group()
        e1 = _mock_audit_entry(actor="user-42", op="create")
        e2 = _mock_audit_entry(
            id_val=UUID("00000000-0000-0000-0000-0000000000d1"),
            actor="user-42",
            op="update",
            change_reason="fix typo",
        )
        mock_query.return_value = _mock_paginated_result(entries=[e1, e2], total=2)

        result = group.execute_tool(
            tool_name="audit.query",
            params={"actor": "user-42", "limit": 50},
            auth_context=ADMIN_CTX,
            api_key=VALID_API_KEY,
        )

        assert result.success is True
        assert result.data["total"] == 2
        assert len(result.data["entries"]) == 2
        assert result.data["entries"][0]["operation"] == "create"
        assert result.data["entries"][1]["change_reason"] == "fix typo"

        mock_set_tenant.assert_called_once_with(ADMIN_CTX.tenant_id)
        mock_query.assert_called_once()
        call_kwargs = mock_query.call_args.kwargs
        assert call_kwargs["page"] == 1
        assert call_kwargs["page_size"] == 50
        filters = call_kwargs["filters"]
        assert filters.actor == "user-42"
        assert filters.operation is None

    @patch("mcp_server.tools.audit.TenantContext.set_tenant")
    @patch("mcp_server.tools.audit.audit_query")
    def test_audit_query_with_time_range_and_operation(self, mock_query, mock_set_tenant):
        group, _ = self._group()
        mock_query.return_value = _mock_paginated_result(entries=[], total=0)

        result = group.execute_tool(
            tool_name="audit.query",
            params={
                "operation": "delete",
                "start_time": "2026-01-01T00:00:00Z",
                "end_time": "2026-01-31T23:59:59+00:00",
                "limit": 10,
            },
            auth_context=ADMIN_CTX,
            api_key=VALID_API_KEY,
        )

        assert result.success is True
        call_kwargs = mock_query.call_args.kwargs
        filters = call_kwargs["filters"]
        assert filters.operation == "delete"
        assert filters.timestamp_from is not None
        assert filters.timestamp_to is not None
        # Both timestamps should be timezone-aware
        assert filters.timestamp_from.tzinfo is not None
        assert filters.timestamp_to.tzinfo is not None

    @patch("mcp_server.tools.audit.TenantContext.set_tenant")
    @patch("mcp_server.tools.audit.audit_query")
    def test_audit_query_invalid_operation_returns_validation_error(self, mock_query, mock_set_tenant):
        group, _ = self._group()
        result = group.execute_tool(
            tool_name="audit.query",
            params={"operation": "explode"},
            auth_context=ADMIN_CTX,
            api_key=VALID_API_KEY,
        )
        assert result.success is False
        assert result.error_code == "VALIDATION_ERROR"
        mock_query.assert_not_called()

    @patch("mcp_server.tools.audit.TenantContext.set_tenant")
    @patch("mcp_server.tools.audit.audit_query")
    def test_audit_query_invalid_iso8601_returns_validation_error(self, mock_query, mock_set_tenant):
        group, _ = self._group()
        result = group.execute_tool(
            tool_name="audit.query",
            params={"start_time": "not-a-date"},
            auth_context=ADMIN_CTX,
            api_key=VALID_API_KEY,
        )
        assert result.success is False
        assert result.error_code == "VALIDATION_ERROR"
        mock_query.assert_not_called()

    @patch("mcp_server.tools.audit.TenantContext.set_tenant")
    @patch("mcp_server.tools.audit.audit_query")
    def test_audit_query_start_after_end_returns_validation_error(self, mock_query, mock_set_tenant):
        group, _ = self._group()
        result = group.execute_tool(
            tool_name="audit.query",
            params={
                "start_time": "2026-12-31T00:00:00Z",
                "end_time": "2026-01-01T00:00:00Z",
            },
            auth_context=ADMIN_CTX,
            api_key=VALID_API_KEY,
        )
        assert result.success is False
        assert result.error_code == "VALIDATION_ERROR"
        mock_query.assert_not_called()

    @patch("mcp_server.tools.audit.TenantContext.set_tenant")
    @patch("mcp_server.tools.audit.audit_query")
    def test_audit_query_invalid_limit_returns_validation_error(self, mock_query, mock_set_tenant):
        group, _ = self._group()
        # Negative limit
        result = group.execute_tool(
            tool_name="audit.query",
            params={"limit": 0},
            auth_context=ADMIN_CTX,
            api_key=VALID_API_KEY,
        )
        assert result.success is False
        assert result.error_code == "VALIDATION_ERROR"
        # Non-integer limit
        result = group.execute_tool(
            tool_name="audit.query",
            params={"limit": "abc"},
            auth_context=ADMIN_CTX,
            api_key=VALID_API_KEY,
        )
        assert result.success is False
        assert result.error_code == "VALIDATION_ERROR"
        # Limit over max
        result = group.execute_tool(
            tool_name="audit.query",
            params={"limit": 9999},
            auth_context=ADMIN_CTX,
            api_key=VALID_API_KEY,
        )
        assert result.success is False
        assert result.error_code == "VALIDATION_ERROR"
        mock_query.assert_not_called()

    @patch("mcp_server.tools.audit.TenantContext.set_tenant")
    @patch("mcp_server.tools.audit.audit_query")
    def test_audit_query_service_validation_error(self, mock_query, mock_set_tenant):
        group, _ = self._group()
        mock_query.side_effect = ValueError("page_size > 200")
        result = group.execute_tool(
            tool_name="audit.query",
            params={},
            auth_context=ADMIN_CTX,
            api_key=VALID_API_KEY,
        )
        assert result.success is False
        assert result.error_code == "VALIDATION_ERROR"

    @patch("mcp_server.tools.audit.TenantContext.set_tenant")
    @patch("mcp_server.tools.audit.audit_query")
    def test_audit_query_service_not_found(self, mock_query, mock_set_tenant):
        group, _ = self._group()
        mock_query.side_effect = NotFoundError("no entries")
        result = group.execute_tool(
            tool_name="audit.query",
            params={},
            auth_context=ADMIN_CTX,
            api_key=VALID_API_KEY,
        )
        assert result.success is False
        assert result.error_code == "NOT_FOUND"

    @patch("mcp_server.tools.audit.TenantContext.set_tenant")
    @patch("mcp_server.tools.audit.audit_query")
    def test_audit_query_workspace_id_is_validated_but_not_applied(self, mock_query, mock_set_tenant):
        """workspace_id param is reserved/forward-compat â€” validate UUID but
        do not pass to the service (AuditEntry is tenant-scoped)."""
        group, _ = self._group()
        mock_query.return_value = _mock_paginated_result(entries=[], total=0)
        result = group.execute_tool(
            tool_name="audit.query",
            params={"workspace_id": str(WORKSPACE_UUID)},
            auth_context=ADMIN_CTX,
            api_key=VALID_API_KEY,
        )
        assert result.success is True
        # Bad UUID must be rejected
        result = group.execute_tool(
            tool_name="audit.query",
            params={"workspace_id": "not-a-uuid"},
            auth_context=ADMIN_CTX,
            api_key=VALID_API_KEY,
        )
        assert result.success is False
        assert result.error_code == "VALIDATION_ERROR"

    @patch("mcp_server.tools.audit.TenantContext.set_tenant")
    @patch("mcp_server.tools.audit.audit_query")
    def test_audit_query_does_not_write_audit(self, mock_query, mock_set_tenant):
        """audit.query is a read tool â€” must NOT call write_mcp_audit."""
        group, _ = self._group()
        mock_query.return_value = _mock_paginated_result(entries=[], total=0)
        with patch("mcp_server.tools.audit.write_mcp_audit") as mock_audit:
            result = group.execute_tool(
                tool_name="audit.query",
                params={},
                auth_context=ADMIN_CTX,
                api_key=VALID_API_KEY,
            )
        assert result.success is True
        mock_audit.assert_not_called()

    # ------------------------------------------------------------------
    # events.dlq_list
    # ------------------------------------------------------------------

    def test_dlq_list_calls_service_and_returns_events(self):
        group, dlq = self._group()
        r1 = _mock_dlq_row(event_id=UUID("00000000-0000-0000-0000-0000000000a1"))
        r2 = _mock_dlq_row(event_id=UUID("00000000-0000-0000-0000-0000000000a2"))
        dlq.list_dlq.return_value = [r1, r2]

        result = group.execute_tool(
            tool_name="events.dlq_list",
            params={"workspace_id": str(WORKSPACE_ID)},
            auth_context=ADMIN_CTX,
            api_key=VALID_API_KEY,
        )

        assert result.success is True
        assert result.data["count"] == 2
        assert len(result.data["events"]) == 2
        assert result.data["events"][0]["event_id"] == str(r1.event_id)
        dlq.list_dlq.assert_called_once_with(
            ADMIN_CTX, workspace_id=WORKSPACE_ID, event_type=None, limit=100
        )

    def test_dlq_list_with_event_type_filter(self):
        group, dlq = self._group()
        dlq.list_dlq.return_value = []

        result = group.execute_tool(
            tool_name="events.dlq_list",
            params={
                "workspace_id": str(WORKSPACE_ID),
                "event_type": "RequirementDeleted",
                "limit": 25,
            },
            auth_context=ADMIN_CTX,
            api_key=VALID_API_KEY,
        )

        assert result.success is True
        dlq.list_dlq.assert_called_once_with(
            ADMIN_CTX, workspace_id=WORKSPACE_ID, event_type="RequirementDeleted", limit=25
        )

    def test_dlq_list_missing_workspace_id_returns_validation_error(self):
        group, dlq = self._group()
        result = group.execute_tool(
            tool_name="events.dlq_list",
            params={},
            auth_context=ADMIN_CTX,
            api_key=VALID_API_KEY,
        )
        assert result.success is False
        assert result.error_code == "VALIDATION_ERROR"
        dlq.list_dlq.assert_not_called()

    def test_dlq_list_invalid_limit_returns_validation_error(self):
        group, dlq = self._group()
        result = group.execute_tool(
            tool_name="events.dlq_list",
            params={"workspace_id": str(WORKSPACE_ID), "limit": 5000},
            auth_context=ADMIN_CTX,
            api_key=VALID_API_KEY,
        )
        assert result.success is False
        assert result.error_code == "VALIDATION_ERROR"
        dlq.list_dlq.assert_not_called()

    def test_dlq_list_non_integer_limit_returns_validation_error(self):
        group, dlq = self._group()
        result = group.execute_tool(
            tool_name="events.dlq_list",
            params={"workspace_id": str(WORKSPACE_ID), "limit": "abc"},
            auth_context=ADMIN_CTX,
            api_key=VALID_API_KEY,
        )
        assert result.success is False
        assert result.error_code == "VALIDATION_ERROR"
        dlq.list_dlq.assert_not_called()

    def test_dlq_list_invalid_event_type_returns_validation_error(self):
        group, dlq = self._group()
        result = group.execute_tool(
            tool_name="events.dlq_list",
            params={"workspace_id": str(WORKSPACE_ID), "event_type": 42},
            auth_context=ADMIN_CTX,
            api_key=VALID_API_KEY,
        )
        assert result.success is False
        assert result.error_code == "VALIDATION_ERROR"
        dlq.list_dlq.assert_not_called()

    def test_dlq_list_permission_denied_from_service(self):
        group, dlq = self._group()
        dlq.list_dlq.side_effect = PermissionDeniedError("admin required")
        result = group.execute_tool(
            tool_name="events.dlq_list",
            params={"workspace_id": str(WORKSPACE_ID)},
            auth_context=ADMIN_CTX,
            api_key=VALID_API_KEY,
        )
        assert result.success is False
        assert result.error_code == "PERMISSION_DENIED"

    def test_dlq_list_does_not_write_audit(self):
        group, dlq = self._group()
        dlq.list_dlq.return_value = []
        with patch("mcp_server.tools.audit.write_mcp_audit") as mock_audit:
            result = group.execute_tool(
                tool_name="events.dlq_list",
                params={"workspace_id": str(WORKSPACE_ID)},
                auth_context=ADMIN_CTX,
                api_key=VALID_API_KEY,
            )
        assert result.success is True
        mock_audit.assert_not_called()

    # ------------------------------------------------------------------
    # events.dlq_replay
    # ------------------------------------------------------------------

    @patch("mcp_server.tools.audit.write_mcp_audit")
    def test_dlq_replay_calls_service_and_audits(self, mock_audit):
        group, dlq = self._group()
        dlq.replay_dlq_event.return_value = _mock_dlq_snapshot(retry_count=5)

        result = group.execute_tool(
            tool_name="events.dlq_replay",
            params={"event_id": str(EVENT_UUID), "workspace_id": str(WORKSPACE_ID)},
            auth_context=ADMIN_CTX,
            api_key=VALID_API_KEY,
        )

        assert result.success is True
        assert result.data["replayed"] is True
        assert result.data["event"]["event_id"] == str(EVENT_UUID)
        assert result.data["event"]["retry_count"] == 5
        dlq.replay_dlq_event.assert_called_once_with(
            ADMIN_CTX, event_id=EVENT_UUID, workspace_id=WORKSPACE_ID
        )
        mock_audit.assert_called_once()
        audit_kwargs = mock_audit.call_args.kwargs
        assert audit_kwargs["tool_name"] == "events.dlq_replay"
        # #626: "replay" was an undeclared op, silently swallowed by
        # write_mcp_audit -- now "events.replay", a real declared choice.
        assert audit_kwargs["operation"] == "events.replay"
        assert audit_kwargs["entity_type"] == "DomainEventDLQ"
        assert audit_kwargs["entity_id"] == EVENT_UUID
        assert audit_kwargs["details"]["previous_retry_count"] == 5
        assert audit_kwargs["details"]["event_type"] == "RequirementCreated"

    def test_dlq_replay_missing_event_id_returns_validation_error(self):
        group, dlq = self._group()
        result = group.execute_tool(
            tool_name="events.dlq_replay",
            params={},
            auth_context=ADMIN_CTX,
            api_key=VALID_API_KEY,
        )
        assert result.success is False
        assert result.error_code == "VALIDATION_ERROR"
        dlq.replay_dlq_event.assert_not_called()

    def test_dlq_replay_invalid_event_id_returns_validation_error(self):
        group, dlq = self._group()
        result = group.execute_tool(
            tool_name="events.dlq_replay",
            params={"event_id": "not-a-uuid"},
            auth_context=ADMIN_CTX,
            api_key=VALID_API_KEY,
        )
        assert result.success is False
        assert result.error_code == "VALIDATION_ERROR"
        dlq.replay_dlq_event.assert_not_called()

    def test_dlq_replay_not_found(self):
        group, dlq = self._group()
        dlq.replay_dlq_event.side_effect = NotFoundError(
            f"DLQ event {EVENT_UUID} not found"
        )
        result = group.execute_tool(
            tool_name="events.dlq_replay",
            params={"event_id": str(EVENT_UUID), "workspace_id": str(WORKSPACE_ID)},
            auth_context=ADMIN_CTX,
            api_key=VALID_API_KEY,
        )
        assert result.success is False
        assert result.error_code == "NOT_FOUND"

    def test_dlq_replay_permission_denied(self):
        group, dlq = self._group()
        dlq.replay_dlq_event.side_effect = PermissionDeniedError("admin required")
        result = group.execute_tool(
            tool_name="events.dlq_replay",
            params={"event_id": str(EVENT_UUID), "workspace_id": str(WORKSPACE_ID)},
            auth_context=ADMIN_CTX,
            api_key=VALID_API_KEY,
        )
        assert result.success is False
        assert result.error_code == "PERMISSION_DENIED"

    @patch("mcp_server.tools.audit.write_mcp_audit")
    def test_dlq_replay_does_not_audit_on_failure(self, mock_audit):
        group, dlq = self._group()
        dlq.replay_dlq_event.side_effect = NotFoundError("not found")
        result = group.execute_tool(
            tool_name="events.dlq_replay",
            params={"event_id": str(EVENT_UUID), "workspace_id": str(WORKSPACE_ID)},
            auth_context=ADMIN_CTX,
            api_key=VALID_API_KEY,
        )
        assert result.success is False
        mock_audit.assert_not_called()

    # ------------------------------------------------------------------
    # Unknown tool
    # ------------------------------------------------------------------

    def test_unknown_audit_tool_returns_unknown_tool(self):
        group, _ = self._group()
        result = group.execute_tool(
            tool_name="audit.does_not_exist",
            params={},
            auth_context=ADMIN_CTX,
            api_key=VALID_API_KEY,
        )
        assert result.success is False
        assert result.error_code == "UNKNOWN_TOOL"

    def test_unknown_events_tool_returns_unknown_tool(self):
        group, _ = self._group()
        result = group.execute_tool(
            tool_name="events.does_not_exist",
            params={},
            auth_context=ADMIN_CTX,
            api_key=VALID_API_KEY,
        )
        assert result.success is False
        assert result.error_code == "UNKNOWN_TOOL"


# ---------------------------------------------------------------------------
# Tool map / constructor wiring
# ---------------------------------------------------------------------------


class TestSeAuditTool:
    """issue #410: audit.se_audit wraps AuditService.run_audit (raw findings)."""

    def _stub_report(self) -> MagicMock:
        report = MagicMock()
        report.to_dict.return_value = {
            "tier": "standard",
            "counts": {"total": 0, "blockers": 0, "warnings": 0},
            "findings": [],
        }
        return report

    def test_returns_the_audit_report(self):
        report = self._stub_report()
        with patch(
            "application.audit_service.AuditService.run_audit", return_value=report
        ) as run:
            result = AuditToolGroup().execute_tool(
                "audit.se_audit",
                params={"workspace_id": str(uuid4())},
                auth_context=ADMIN_CTX,
                api_key="k",
            )
        assert result.success is True
        assert result.data["tier"] == "standard"
        # tier default is None -> resolved inside AuditService from the preset.
        assert run.call_args.kwargs["tier"] is None

    def test_passes_tier_limit_and_offset(self):
        report = self._stub_report()
        with patch(
            "application.audit_service.AuditService.run_audit", return_value=report
        ) as run:
            AuditToolGroup().execute_tool(
                "audit.se_audit",
                params={
                    "workspace_id": str(uuid4()),
                    "tier": "extended",
                    "limit": "10",
                    "offset": "5",
                },
                auth_context=ADMIN_CTX,
                api_key="k",
            )
        assert run.call_args.kwargs["tier"] == "extended"
        assert run.call_args.kwargs["limit"] == 10
        assert run.call_args.kwargs["offset"] == 5
        # #1382: no filter named -> no predicate, previous behaviour intact.
        assert run.call_args.kwargs["finding_filter"] is None

    @pytest.mark.parametrize(
        "params",
        [
            {"limit": 0},
            {"limit": -1},
            {"offset": -1},
            # A positive offset without a window has no meaning (REST parity).
            {"offset": 5},
            {"limit": "abc"},
            {"offset": "abc"},
            {"limit": 1.5},
            # bool is an int subclass in Python — must be rejected, not coerced.
            {"limit": True},
            {"offset": False},
        ],
    )
    def test_rejects_invalid_pagination(self, params):
        result = AuditToolGroup().execute_tool(
            "audit.se_audit",
            params={"workspace_id": str(uuid4()), **params},
            auth_context=ADMIN_CTX,
            api_key="k",
        )
        assert result.success is False
        assert result.error_code == "VALIDATION_ERROR"

    def test_limit_one_pages_and_surfaces_the_next_offset(self):
        """#1382/FR-01: a page size of 1 is valid and the cursor advances."""
        report = _real_audit_report()
        with patch(
            "application.audit_service.AuditService.run_audit", return_value=report
        ) as run:
            result = AuditToolGroup().execute_tool(
                "audit.se_audit",
                params={"workspace_id": str(uuid4()), "limit": 1, "offset": 0},
                auth_context=ADMIN_CTX,
                api_key="k",
            )

        assert run.call_args.kwargs["limit"] == 1
        assert result.success is True
        assert result.data["next_offset"] == 1 > result.data["offset"]

    def test_does_not_reject_a_page_size_above_500(self):
        """Values above the cap are capped by the service, not rejected (REST parity)."""
        report = self._stub_report()
        with patch(
            "application.audit_service.AuditService.run_audit", return_value=report
        ) as run:
            result = AuditToolGroup().execute_tool(
                "audit.se_audit",
                params={"workspace_id": str(uuid4()), "limit": 5000},
                auth_context=ADMIN_CTX,
                api_key="k",
            )
        assert result.success is True
        assert run.call_args.kwargs["limit"] == 5000

    def test_rejects_an_unknown_tier(self):
        result = AuditToolGroup().execute_tool(
            "audit.se_audit",
            params={"workspace_id": str(uuid4()), "tier": "nope"},
            auth_context=ADMIN_CTX,
            api_key="k",
        )
        assert result.success is False
        assert result.error_code == "VALIDATION_ERROR"

    def test_requires_workspace_id(self):
        result = AuditToolGroup().execute_tool(
            "audit.se_audit", params={}, auth_context=ADMIN_CTX, api_key="k"
        )
        assert result.success is False
        assert result.error_code == "VALIDATION_ERROR"

    def test_maps_a_missing_workspace_to_not_found(self):
        with patch(
            "application.audit_service.AuditService.run_audit",
            side_effect=NotFoundError("workspace not found"),
        ):
            result = AuditToolGroup().execute_tool(
                "audit.se_audit",
                params={"workspace_id": str(uuid4())},
                auth_context=ADMIN_CTX,
                api_key="k",
            )
        assert result.success is False
        assert result.error_code == "NOT_FOUND"


class TestSeAuditReportShape:
    """#1382/FR-04 — the real ``AuditReport.to_dict()`` shape over MCP.

    Uses an actual ``AuditReport`` (see :func:`_real_audit_report`) instead of
    a MagicMock pass-through, so the two count blocks and the cursor are
    asserted against the production serialiser.
    """

    def _call(self) -> dict:
        with patch(
            "application.audit_service.AuditService.run_audit",
            return_value=_real_audit_report(),
        ):
            result = AuditToolGroup().execute_tool(
                "audit.se_audit",
                params={"workspace_id": str(uuid4())},
                auth_context=ADMIN_CTX,
                api_key="k",
            )
        assert result.success is True
        return result.data

    def test_counts_is_the_ground_truth_block(self):
        counts = self._call()["counts"]

        assert counts == {
            "total": 6,
            "blockers": 3,
            "warnings": 2,
            "suppressed": 1,
            "suppressed_blockers": 1,
        }
        # Waiver-aware composition (#1382): blockers excludes the waived one,
        # so it is not `blockers + warnings == total`.
        assert (
            counts["blockers"] + counts["warnings"] + counts["suppressed_blockers"]
            == counts["total"]
        )

    def test_page_counts_is_the_raw_window_block(self):
        data = self._call()
        page_counts = data["page_counts"]

        assert page_counts == {
            "total": 1,
            "blockers": 1,
            "warnings": 0,
            "suppressed": 1,
            "suppressed_blockers": 1,
        }
        # Raw block: the suppressed blocker is still counted as a blocker.
        assert (
            page_counts["blockers"] + page_counts["warnings"]
            == page_counts["total"]
        )
        assert page_counts["total"] == len(data["findings"])

    def test_next_offset_and_window_metadata_are_exposed(self):
        data = self._call()

        assert data["next_offset"] == 1
        assert data["offset"] == 0
        assert data["truncated"] is True
        assert data["suppressed_filtered"] == 1
        assert data["findings"][0]["suppressed"] is True


class TestSeAuditFindingFilterWiring:
    """#1382/F-01 — the handler hands the service a predicate, not a post-filter.

    The pre-#1382 path ran the audit unfiltered and narrowed the *capped*
    report afterwards via ``apply_report_filters``. These tests drive the real
    handler through the real ``AuditService.run_audit`` (only the RuleEngine
    result, the tier lookup and the suppression lookup are stubbed), so
    reverting to the run-then-filter path turns them red: the predicate would
    be ``None`` and the excluded finding would still be in the report.
    """

    def _findings(self) -> list:
        from traceability.audit import Finding, Severity

        return [
            Finding(
                rule_id="TEST-BLOCKER",
                severity=Severity.BLOCKER,
                message="kept by the filter",
                artifact_ids=("art-1",),
            ),
            Finding(
                rule_id="TEST-WARNING",
                severity=Severity.WARNING,
                message="dropped by rule/severity filters",
                artifact_ids=("art-2",),
            ),
        ]

    def _run(self, params: dict) -> tuple[dict, dict]:
        """Run ``audit.se_audit`` end to end; return (result data, captured call)."""
        from application.audit_service import AuditService
        from persistence.tenancy import TenantContext
        from traceability.audit import AuditResult

        captured: dict = {}
        real_run_audit = AuditService.run_audit

        def spy(service, *args, **kwargs):
            captured["finding_filter"] = kwargs.get("finding_filter")
            return real_run_audit(service, *args, **kwargs)

        try:
            with patch.object(AuditService, "run_audit", spy), patch(
                "application.audit_service.RuleEngine.run",
                return_value=AuditResult(tier="standard", findings=self._findings()),
            ), patch.object(
                AuditService, "resolve_tier", return_value="standard"
            ), patch(
                "application.audit_service.load_suppressions", return_value=[]
            ):
                result = AuditToolGroup().execute_tool(
                    "audit.se_audit",
                    params={"workspace_id": str(WORKSPACE_UUID), **params},
                    auth_context=ADMIN_CTX,
                    api_key=VALID_API_KEY,
                )
        finally:
            TenantContext.clear_tenant()

        assert result.success is True, result
        return result.data, captured

    def test_rule_id_reaches_the_service_as_a_predicate(self):
        from traceability.audit import Finding, Severity

        data, captured = self._run({"rule_id": "TEST-BLOCKER"})

        predicate = captured["finding_filter"]
        assert predicate is not None
        # The predicate is the real filter, bound to the parsed rule set.
        assert predicate(
            Finding("TEST-BLOCKER", Severity.BLOCKER, "kept", ("art-1",))
        ) is True
        assert predicate(
            Finding("TEST-WARNING", Severity.WARNING, "dropped", ("art-2",))
        ) is False

        # ... and the service actually applied it: counts describe the filtered
        # ground truth, and the excluded finding is gone from the report.
        assert [f["rule_id"] for f in data["findings"]] == ["TEST-BLOCKER"]
        assert data["counts"]["total"] == 1
        assert data["counts"]["blockers"] == 1

    def test_severity_reaches_the_service_as_a_predicate(self):
        from traceability.audit import Finding, Severity

        data, captured = self._run({"severity": "warning"})

        predicate = captured["finding_filter"]
        assert predicate is not None
        assert predicate(
            Finding("TEST-WARNING", Severity.WARNING, "kept", ("art-2",))
        ) is True
        assert predicate(
            Finding("TEST-BLOCKER", Severity.BLOCKER, "dropped", ("art-1",))
        ) is False

        assert [f["rule_id"] for f in data["findings"]] == ["TEST-WARNING"]
        assert data["counts"]["warnings"] == 1
        assert data["counts"]["blockers"] == 0

    def test_artifact_type_resolves_ids_and_matches_only_findings_with_them(self):
        from traceability.audit import Finding, Severity

        with patch(
            "mcp_server.tools.audit.resolve_artifact_ids_for_type",
            return_value=frozenset({"art-1"}),
        ) as resolve:
            data, captured = self._run({"artifact_type": "Requirement"})

        resolve.assert_called_once_with(
            artifact_type="Requirement",
            tenant_id=ADMIN_CTX.tenant_id,
            workspace_id=WORKSPACE_UUID,
        )

        predicate = captured["finding_filter"]
        assert predicate is not None
        assert predicate(
            Finding("TEST-BLOCKER", Severity.BLOCKER, "on the type", ("art-1",))
        ) is True
        assert predicate(
            Finding("TEST-WARNING", Severity.WARNING, "other type", ("art-2",))
        ) is False
        # A finding without any artifact id cannot match a type filter.
        assert predicate(
            Finding("TEST-BLOCKER", Severity.BLOCKER, "graph-level", ())
        ) is False

        assert [f["rule_id"] for f in data["findings"]] == ["TEST-BLOCKER"]
        assert data["counts"]["total"] == 1


class TestAuditToolGroupWiring:
    def test_default_constructor_uses_real_dlq_service(self):
        group = AuditToolGroup()
        assert group._dlq_service is not None

    def test_tool_map_has_the_expected_entries(self):
        # SysEng 2.0 N8 (audit.ai_review, Phase 4b) added the 4th entry;
        # issue #410 (audit.se_audit) added the 5th; #569 added
        # audit.waive_finding (6th) and audit.waivers (7th); the #2233
        # follow-up added audit.remediate (8th).
        assert set(AuditToolGroup._TOOL_MAP.keys()) == {
            "audit.query",
            "audit.ai_review",
            "audit.remediate",
            "audit.se_audit",
            "audit.waive_finding",
            "audit.waivers",
            "events.dlq_list",
            "events.dlq_replay",
        }


# ---------------------------------------------------------------------------
# Registry wiring
# ---------------------------------------------------------------------------


class TestToolRegistryWiring:
    """The ToolRegistry must register AuditToolGroup under both the
    ``audit`` and ``events`` prefixes."""

    def test_audit_prefix_is_registered(self):
        registry = ToolRegistry()
        registry._ensure_groups()
        assert "audit" in registry._groups
        assert isinstance(registry._groups["audit"], AuditToolGroup)

    def test_events_prefix_is_registered(self):
        registry = ToolRegistry()
        registry._ensure_groups()
        assert "events" in registry._groups
        # Both prefixes point to the SAME AuditToolGroup instance (router
        # uses startswith, and the group owns both namespaces).
        assert registry._groups["events"] is registry._groups["audit"]

    def test_events_dlq_replay_is_registered_as_write_tool(self):
        from mcp_server.tool_registry import _WRITE_TOOL_PREFIXES

        assert "events.dlq_replay" in _WRITE_TOOL_PREFIXES
        # Read tools must NOT be in the write set.
        assert "audit.query" not in _WRITE_TOOL_PREFIXES
        assert "events.dlq_list" not in _WRITE_TOOL_PREFIXES

    def test_router_routes_audit_and_events_prefixes(self):
        registry = ToolRegistry()
        registry._ensure_groups()
        router = registry._router
        assert router is not None
        for tool_name in (
            "audit.query",
            "events.dlq_list",
            "events.dlq_replay",
        ):
            group, err = router.route(tool_name)
            assert err is None, f"{tool_name} did not route: {err}"
            assert group is registry._groups["audit"]


# ---------------------------------------------------------------------------
# E2E â€” JSON-RPC pipeline
# ---------------------------------------------------------------------------


TENANT_ID = UUID("00000000-0000-0000-0000-000000000002")
USER_ID = UUID("00000000-0000-0000-0000-000000000001")
API_KEY_ID = UUID("00000000-0000-0000-0000-000000000003")


def _claims(roles=("admin",)):
    return IdentityClaims(
        user_id=USER_ID,
        tenant_id=TENANT_ID,
        roles=roles,
        auth_method=AuthMethod.API_KEY,
        api_key_id=API_KEY_ID,
    )


def _build_registry(*, roles=("admin",), dlq: MagicMock = None):
    """Build a ToolRegistry with mocked auth services and the real
    AuditToolGroup registered (with optionally mocked DlqService)."""
    auth_svc = MagicMock()
    auth_svc.validate_api_key.return_value = _claims(roles=roles)

    authz_svc = MagicMock()
    authz_svc.active_roles_for.return_value = roles
    authz_svc.decide_access.return_value = MagicMock(allow=("viewer" not in roles))

    registry = ToolRegistry(
        auth_service=auth_svc,
        authz_service=authz_svc,
        workspace_exists=lambda workspace_id: True,
    )
    registry._ensure_groups()

    if dlq is not None:
        audit_group = registry._groups["audit"]
        audit_group._dlq_service = dlq
    return registry, auth_svc, authz_svc


def _post(handler: ProtocolHandler, method: str, params: dict, request_id: int = 1, *, api_key: str = VALID_API_KEY):
    """Build a JSON-RPC body and run it through ProtocolHandler.

    The key is supplied via the ``Authorization`` header, not the JSON-RPC
    body: the HTTP transport no longer honours ``params.api_key`` (D-1 /
    REQ-018 â€” see TestApiKeyTransportRestriction in test_protocol_handler.py).
    """
    body = json.dumps({
        "jsonrpc": "2.0",
        "method": method,
        "id": request_id,
        "params": params,
    }).encode()
    headers = {"HTTP_AUTHORIZATION": f"Bearer {api_key}"}
    return handler.handle_http_request(body=body, headers=headers)


def _handler(registry: ToolRegistry) -> ProtocolHandler:
    return ProtocolHandler(tool_registry=registry)


# ``django_db``: these E2E classes drive the real
# ``ToolRegistry.dispatch_request``, which arms the PostgreSQL RLS session
# variable via ``persistence.middleware.set_request_tenant`` (``SET
# app.current_tenant``, COMP-PL-006 / fix #110) and resets it in the
# ``finally``. That is a real DB round-trip on the production path, so the
# tests need DB access even though every collaborator below is mocked.
@pytest.mark.django_db
class TestE2EAuditQuery:
    @patch("mcp_server.tools.audit.TenantContext.set_tenant")
    @patch("mcp_server.tools.audit.audit_query")
    def test_successful_query_returns_jsonrpc_result_envelope(self, mock_query, mock_set_tenant):
        e1 = _mock_audit_entry(actor="user-1", op="create")
        e2 = _mock_audit_entry(
            id_val=UUID("00000000-0000-0000-0000-0000000000d2"),
            actor="user-1",
            op="update",
        )
        mock_query.return_value = _mock_paginated_result(entries=[e1, e2], total=2)
        registry, _, _ = _build_registry()
        handler = _handler(registry)

        response = _post(
            handler,
            "audit.query",
            {"actor": "user-1", "limit": 50, "workspace_id": str(WORKSPACE_UUID)},
        )

        assert response["jsonrpc"] == "2.0"
        assert "result" in response
        assert "error" not in response
        assert response["result"]["total"] == 2
        assert len(response["result"]["entries"]) == 2

    @patch("mcp_server.tools.audit.TenantContext.set_tenant")
    @patch("mcp_server.tools.audit.audit_query")
    def test_query_with_editor_role_returns_permission_denied(self, mock_query, mock_set_tenant):
        # Use editor role to reach the handler: viewer would be blocked by RBAC
        # before the admin gate. The AuditToolGroup enforces admin at the
        # handler level (defence in depth), so editor still gets denied.
        registry, _, _ = _build_registry(roles=("editor",))
        handler = _handler(registry)

        response = _post(
            handler,
            "audit.query",
            {"workspace_id": str(WORKSPACE_UUID)},
        )

        assert "error" in response
        assert response["error"]["code"] == ERROR_CODE_MAP["PERMISSION_DENIED"]
        mock_query.assert_not_called()

    def test_query_with_invalid_api_key_returns_auth_failed(self):
        registry, auth_svc, _ = _build_registry()
        auth_svc.validate_api_key.side_effect = AuthenticationFailed("invalid_api_key")
        handler = _handler(registry)

        response = _post(
            handler,
            "audit.query",
            {"workspace_id": str(WORKSPACE_UUID)},
            api_key="reqlo_bad_key",
        )

        assert "error" in response
        assert response["error"]["code"] == ERROR_CODE_MAP["AUTH_FAILED"]


@pytest.mark.django_db
class TestE2EDlqReplay:
    @patch("mcp_server.tools.audit.write_mcp_audit")
    def test_successful_replay_returns_jsonrpc_result_envelope(self, mock_audit):
        dlq = MagicMock()
        dlq.replay_dlq_event.return_value = _mock_dlq_snapshot(retry_count=5)
        registry, _, _ = _build_registry(dlq=dlq)
        handler = _handler(registry)

        response = _post(
            handler,
            "events.dlq_replay",
            {"event_id": str(EVENT_UUID), "workspace_id": str(WORKSPACE_UUID)},
        )

        assert "result" in response
        assert "error" not in response
        assert response["result"]["replayed"] is True
        assert response["result"]["event"]["event_id"] == str(EVENT_UUID)
        mock_audit.assert_called_once()

    def test_replay_with_viewer_role_returns_permission_denied(self):
        dlq = MagicMock()
        registry, _, authz_svc = _build_registry(roles=("viewer",), dlq=dlq)
        # RBAC must deny writes for viewers
        authz_svc.decide_access.return_value = MagicMock(allow=False)
        handler = _handler(registry)

        response = _post(
            handler,
            "events.dlq_replay",
            {"event_id": str(EVENT_UUID), "workspace_id": str(WORKSPACE_UUID)},
        )

        assert "error" in response
        assert response["error"]["code"] == ERROR_CODE_MAP["PERMISSION_DENIED"]
        dlq.replay_dlq_event.assert_not_called()


# ---------------------------------------------------------------------------
# #569 â€” suppression surface (audit.waive_finding / audit.waivers)
# ---------------------------------------------------------------------------

_VALID_REASON = "Accepted deviation for the reviewed finding."


def _suppression_view(
    *,
    state: str = "active",
    waiver_id: UUID = None,
    rule_id: str = "TRACE-P1",
    expires_at: datetime = None,
) -> SuppressionView:
    """Build a real SuppressionView (the facade's DTO)."""
    return SuppressionView(
        waiver_id=waiver_id or uuid4(),
        finding_key="TRACE-P1\x1f",
        identity_key="TRACE-P1\x1f\x1fproject",
        rule_id=rule_id,
        artifact_ids=(),
        scope="project",
        scope_artifact_id="",
        reason=_VALID_REASON,
        granted_by=str(USER_ID),
        created_at=datetime(2026, 1, 1, tzinfo=UTC),
        expires_at=expires_at,
        state=state,
    )


def _post_tools_call(
    handler: ProtocolHandler,
    name: str,
    arguments: dict,
    request_id: int = 1,
    *,
    api_key: str = VALID_API_KEY,
):
    """Build a ``tools/call`` JSON-RPC body and run it through ProtocolHandler.

    The ``tools/call`` path is what the reviewer note (Â§5) pins: an
    ``isError`` result carries only ``content`` + ``isError`` â€” no numeric
    JSON-RPC code.
    """
    body = json.dumps(
        {
            "jsonrpc": "2.0",
            "method": "tools/call",
            "id": request_id,
            "params": {"name": name, "arguments": arguments},
        }
    ).encode()
    headers = {"HTTP_AUTHORIZATION": f"Bearer {api_key}"}
    return handler.handle_http_request(body=body, headers=headers)


class TestAuditWaiverRegistryGating:
    """AC-569-06 / AC-569-07 / AC-569-18 â€” registry classification."""

    def test_waive_finding_is_write_and_governance_gated(self):
        assert "audit.waive_finding" in _WRITE_TOOL_PREFIXES
        assert "audit.waive_finding" in _GOVERNANCE_TOOL_NAMES
        assert "audit" not in _GOVERNANCE_TOOL_NAMESPACES
        assert "audit.waive_finding" not in _READ_ONLY_TOOL_NAMES

    def test_waivers_is_read_only(self):
        assert "audit.waivers" in _READ_ONLY_TOOL_NAMES
        assert "audit.waivers" not in _WRITE_TOOL_PREFIXES

    def test_audit_namespace_is_not_bulk_reclassified(self):
        registry = ToolRegistry()
        # M1: audit.se_audit is READ (it persists nothing -- see
        # AuditService.run_audit); the point of this assertion is that it is NOT
        # lifted to ADMIN by adding "audit" to the namespace set. #2214 fixed
        # the opposite error: the fail-closed default had classified it WRITE,
        # so a read-tier API key could not call a documented read tool.
        assert registry._required_scope_operation("audit.se_audit") is Operation.READ
        assert registry._required_scope_operation("audit.query") is Operation.READ
        assert registry._required_scope_operation("audit.ai_review") is Operation.READ
        # The suppression grant is the one ADMIN-tier tool in this namespace.
        assert (
            registry._required_scope_operation("audit.waive_finding")
            is Operation.WORKSPACE_CONFIG
        )
        assert "audit" not in _GOVERNANCE_TOOL_NAMESPACES

    def test_waivers_is_read_tier_at_the_scope_gate(self):
        # The scope gate itself stays READ (the handler adds the authority
        # check â€” see TestAuditWaiversAuthority).
        assert ToolRegistry()._required_scope_operation("audit.waivers") is Operation.READ

    def test_a_read_only_key_passes_both_gates_for_se_audit(self):
        """#2214: the two gates that made a documented read tool unreachable.

        ``audit.se_audit`` persists nothing, but until #2214 the fail-closed
        default classified it write, so (a) the write-RBAC gate ran on a pure
        read and (b) a ``read_only``-scoped API key was refused by the scope
        gate. Both gates are pinned here, not just the classification, because
        either one alone would have kept the tool unreachable.
        """
        from auth_tenancy.services.authorization import scope_denial_reason

        registry = ToolRegistry()
        operation = registry._required_scope_operation("audit.se_audit")
        assert operation is Operation.READ
        assert registry._is_write_tool("audit.se_audit") is False
        assert scope_denial_reason("read_only", operation) is None


@pytest.mark.django_db
class TestAuditWaiveFinding:
    # BR-569-02: the handler opens the waiver transaction around the service
    # call, so this class needs a live DB. The service and the MCP audit write
    # stay mocked, so no real row is persisted in these tests.
    """AC-569-06 / AC-569-02 / AC-569-17 â€” the grant tool over the facade."""

    def _params(self, **overrides):
        params = {
            "workspace_id": str(WORKSPACE_ID),
            "rule_id": "TRACE-P1",
            "reason": _VALID_REASON,
        }
        params.update(overrides)
        return params

    @patch("mcp_server.tools.audit.write_mcp_audit")
    def test_waive_finding_goes_through_the_audit_service_facade(self, mock_audit):
        """The tool must persist via AuditService.suppress_finding (ADR-01)."""
        view = _suppression_view()
        with patch(
            "application.audit_service.AuditService.suppress_finding",
            return_value=(view, True),
        ) as suppress:
            result = AuditToolGroup().execute_tool(
                "audit.waive_finding",
                params=self._params(artifact_ids=["a1", "a2"]),
                auth_context=ADMIN_CTX,
                api_key=VALID_API_KEY,
            )

        assert result.success is True
        assert result.data["waiver_id"] == str(view.waiver_id)
        assert result.data["created"] is True
        # Delegation, not a second ORM path: the facade method was called with
        # the caller's context and the shaped params.
        assert suppress.call_args.args[0] == WORKSPACE_ID
        assert suppress.call_args.args[1] is ADMIN_CTX
        kwargs = suppress.call_args.kwargs
        assert kwargs["rule_id"] == "TRACE-P1"
        assert kwargs["artifact_ids"] == ["a1", "a2"]
        assert kwargs["reason"] == _VALID_REASON
        assert kwargs["expires_at"] is None

    @patch("mcp_server.tools.audit.write_mcp_audit")
    def test_new_waiver_writes_one_mcp_audit_entry(self, mock_audit):
        view = _suppression_view()
        with patch(
            "application.audit_service.AuditService.suppress_finding",
            return_value=(view, True),
        ):
            AuditToolGroup().execute_tool(
                "audit.waive_finding",
                params=self._params(),
                auth_context=ADMIN_CTX,
                api_key=VALID_API_KEY,
            )
        mock_audit.assert_called_once()
        kwargs = mock_audit.call_args.kwargs
        assert kwargs["operation"] == "baseline.waiver_create"
        assert kwargs["entity_type"] == "BaselineGateWaiver"
        assert kwargs["entity_id"] == view.waiver_id
        assert kwargs["tool_name"] == "audit.waive_finding"
        assert kwargs["details"]["granted_by"] == str(USER_ID)

    @patch("mcp_server.tools.audit.write_mcp_audit")
    def test_idempotent_replay_writes_no_second_audit_entry(self, mock_audit):
        view = _suppression_view()
        with patch(
            "application.audit_service.AuditService.suppress_finding",
            return_value=(view, False),
        ):
            result = AuditToolGroup().execute_tool(
                "audit.waive_finding",
                params=self._params(),
                auth_context=ADMIN_CTX,
                api_key=VALID_API_KEY,
            )
        assert result.success is True
        assert result.data["created"] is False
        mock_audit.assert_not_called()

    @pytest.mark.parametrize(
        ("exc", "code"),
        [
            (WaiverReasonPolicyViolation("rejected"), "WAIVER_REASON_REJECTED"),
            (WaiverFindingNotBlockingError("not blocking"), "WAIVER_FINDING_NOT_BLOCKING"),
            (SuppressionExpiredError("expired"), "SUPPRESSION_EXPIRED"),
            (PermissionDeniedError("denied"), "PERMISSION_DENIED"),
            (NotFoundError("missing"), "NOT_FOUND"),
            (ValidationError("bad shape"), "VALIDATION_ERROR"),
        ],
    )
    def test_error_mapping(self, exc, code):
        with patch(
            "application.audit_service.AuditService.suppress_finding",
            side_effect=exc,
        ):
            result = AuditToolGroup().execute_tool(
                "audit.waive_finding",
                params=self._params(),
                auth_context=ADMIN_CTX,
                api_key=VALID_API_KEY,
            )
        assert result.success is False
        assert result.error_code == code

    def test_waive_document_scope_requires_artifact_id(self):
        """AC-569-17/V21: document scope without a root is 400 VALIDATION_ERROR."""
        with patch(
            "application.audit_service.AuditService.suppress_finding",
            side_effect=ValidationError(
                "scope_artifact_id is required when scope is 'document'."
            ),
        ) as suppress:
            result = AuditToolGroup().execute_tool(
                "audit.waive_finding",
                params=self._params(rule_id="TRACE-P7", scope="document"),
                auth_context=ADMIN_CTX,
                api_key=VALID_API_KEY,
            )
        assert result.success is False
        assert result.error_code == "VALIDATION_ERROR"
        assert suppress.call_args.kwargs["scope"] == "document"
        assert suppress.call_args.kwargs["scope_artifact_id"] is None

    def test_invalid_scope_is_rejected_before_the_facade(self):
        with patch(
            "application.audit_service.AuditService.suppress_finding"
        ) as suppress:
            result = AuditToolGroup().execute_tool(
                "audit.waive_finding",
                params=self._params(scope="banana"),
                auth_context=ADMIN_CTX,
                api_key=VALID_API_KEY,
            )
        assert result.success is False
        assert result.error_code == "VALIDATION_ERROR"
        suppress.assert_not_called()

    def test_missing_rule_id_is_a_validation_error(self):
        result = AuditToolGroup().execute_tool(
            "audit.waive_finding",
            params={"workspace_id": str(WORKSPACE_ID), "reason": _VALID_REASON},
            auth_context=ADMIN_CTX,
            api_key=VALID_API_KEY,
        )
        assert result.success is False
        assert result.error_code == "VALIDATION_ERROR"

    def test_naive_expires_at_is_rejected_by_the_service(self):
        """A naive timestamp must not be silently reinterpreted (E3/D2)."""
        with patch(
            "application.audit_service.AuditService.suppress_finding",
            side_effect=ValidationError("expiry must be timezone-aware"),
        ) as suppress:
            result = AuditToolGroup().execute_tool(
                "audit.waive_finding",
                params=self._params(expires_at="2026-12-31T00:00:00"),
                auth_context=ADMIN_CTX,
                api_key=VALID_API_KEY,
            )
        assert result.success is False
        assert result.error_code == "VALIDATION_ERROR"
        forwarded = suppress.call_args.kwargs["expires_at"]
        assert forwarded is not None and forwarded.tzinfo is None

    def test_malformed_expires_at_is_a_validation_error(self):
        result = AuditToolGroup().execute_tool(
            "audit.waive_finding",
            params=self._params(expires_at="not-a-date"),
            auth_context=ADMIN_CTX,
            api_key=VALID_API_KEY,
        )
        assert result.success is False
        assert result.error_code == "VALIDATION_ERROR"

    def test_non_string_reason_is_a_validation_error(self):
        """BR-569-03: an untyped ``reason`` is a shape error, not a policy one."""
        with patch(
            "application.audit_service.AuditService.suppress_finding"
        ) as suppress:
            result = AuditToolGroup().execute_tool(
                "audit.waive_finding",
                params=self._params(reason=123),
                auth_context=ADMIN_CTX,
                api_key=VALID_API_KEY,
            )
        assert result.success is False
        assert result.error_code == "VALIDATION_ERROR"
        suppress.assert_not_called()


@pytest.mark.django_db
class TestAuditWaiveFindingFailClosed:
    """BR-569-02 — a failed governance audit must roll back and error out."""

    def test_a_failed_audit_write_rolls_back_the_waiver(self):
        """With the audit writer forced to raise, the row must NOT persist.

        The service is stubbed to *insert a real row* (mirroring what
        ``suppress_finding`` does inside the handler's transaction) and the
        audit writer is forced to fail. Because both run in one atomic block,
        the row is rolled back and the caller receives an error — never ``ok``
        without an ``AuditEntry``.
        """
        tenant = Tenant.objects.create(
            name="mcp-failclosed", slug="mcp-failclosed"
        )
        workspace_id = uuid4()
        inserted_ids: list[UUID] = []

        def _create_then_report(*args, **kwargs):
            row = BaselineGateWaiver.unscoped.create(
                workspace_id=workspace_id,
                tenant_id=tenant.id,
                finding_key="TRACE-P1\x1fa1",
                rule_id="TRACE-P1",
                artifact_ids=["a1"],
                scope="project",
                scope_artifact_id=None,
                reason=_VALID_REASON,
                granted_by=str(USER_ID),
            )
            inserted_ids.append(row.id)
            return _suppression_view(waiver_id=row.id), True

        with patch(
            "application.audit_service.AuditService.suppress_finding",
            side_effect=_create_then_report,
        ), patch(
            "audit.services.log_write",
            side_effect=RuntimeError("audit backend down"),
        ):
            result = AuditToolGroup().execute_tool(
                "audit.waive_finding",
                params={
                    "workspace_id": str(workspace_id),
                    "rule_id": "TRACE-P1",
                    "reason": _VALID_REASON,
                },
                auth_context=ADMIN_CTX,
                api_key=VALID_API_KEY,
            )

        assert inserted_ids, "the simulated service insert never ran"
        # (b) the caller receives an error, not a success …
        assert result.success is False
        assert result.error_code == "INTERNAL_ERROR"
        # (a) … and the waiver row was rolled back with the failed audit write.
        assert not BaselineGateWaiver.unscoped.filter(
            workspace_id=workspace_id
        ).exists()


@pytest.mark.django_db
class TestAuditWaiverTenantParity:
    """BR-569-03 — a foreign workspace is NOT_FOUND on MCP, like REST."""

    def test_foreign_workspace_grant_maps_to_not_found(self):
        """Not ``WAIVER_FINDING_NOT_BLOCKING`` (spec E7/E13)."""
        result = AuditToolGroup().execute_tool(
            "audit.waive_finding",
            params={
                "workspace_id": str(uuid4()),
                "rule_id": "TRACE-P1",
                "reason": _VALID_REASON,
            },
            auth_context=ADMIN_CTX,
            api_key=VALID_API_KEY,
        )
        assert result.success is False
        assert result.error_code == "NOT_FOUND"

    def test_foreign_workspace_list_maps_to_not_found(self):
        result = AuditToolGroup().execute_tool(
            "audit.waivers",
            params={"workspace_id": str(uuid4())},
            auth_context=ADMIN_CTX,
            api_key=VALID_API_KEY,
        )
        assert result.success is False
        assert result.error_code == "NOT_FOUND"


class TestWriteMcpAuditFailClosed:
    """BR-569-02 — ``write_mcp_audit`` keeps best-effort by default."""

    def test_default_swallows_a_write_fault(self):
        with patch(
            "audit.services.log_write",
            side_effect=RuntimeError("audit backend down"),
        ):
            write_mcp_audit(
                ctx=ADMIN_CTX,
                operation="baseline.waiver_create",
                entity_type="BaselineGateWaiver",
                entity_id=uuid4(),
                tool_name="audit.waive_finding",
                api_key=VALID_API_KEY,
            )

    def test_fail_closed_reraises(self):
        with patch(
            "audit.services.log_write",
            side_effect=RuntimeError("audit backend down"),
        ):
            with pytest.raises(McpAuditWriteError):
                write_mcp_audit(
                    ctx=ADMIN_CTX,
                    operation="baseline.waiver_create",
                    entity_type="BaselineGateWaiver",
                    entity_id=uuid4(),
                    tool_name="audit.waive_finding",
                    api_key=VALID_API_KEY,
                    fail_closed=True,
                )


class TestAuditWaivers:
    """AC-569-07 â€” the read-only suppression list."""

    @patch("mcp_server.tools.audit.assert_gate_waiver_authority")
    def test_waivers_lists_suppressions_with_counts(self, mock_authority):
        active = _suppression_view(state="active")
        expired = _suppression_view(state="expired")
        with patch(
            "application.audit_service.AuditService.list_suppressions",
            return_value=[active, expired],
        ) as list_supp:
            result = AuditToolGroup().execute_tool(
                "audit.waivers",
                params={"workspace_id": str(WORKSPACE_ID)},
                auth_context=ADMIN_CTX,
                api_key=VALID_API_KEY,
            )
        assert result.success is True
        assert result.data["counts"] == {"active": 1, "expired": 1}
        # Default state=active filters the returned list, counts stay whole.
        assert len(result.data["waivers"]) == 1
        assert result.data["waivers"][0]["waiver_id"] == str(active.waiver_id)
        list_supp.assert_called_once_with(WORKSPACE_ID, ADMIN_CTX, state="all")
        mock_authority.assert_called_once_with(ADMIN_CTX, action="list")

    def test_waivers_denial_message_describes_a_read(self):
        """#2033: the read path still denies without approval authority, but
        the message must not claim the caller tried to override/waive a gate."""
        result = AuditToolGroup().execute_tool(
            "audit.waivers",
            params={"workspace_id": str(WORKSPACE_ID)},
            auth_context=EDITOR_CTX,
            api_key=VALID_API_KEY,
        )
        assert result.success is False
        assert result.error_code == "PERMISSION_DENIED"
        assert "listing SE-Auditor waiver records" in result.message
        assert "waiving" not in result.message

    @patch("mcp_server.tools.audit.assert_gate_waiver_authority")
    def test_waivers_state_all_returns_both(self, mock_authority):
        active = _suppression_view(state="active")
        expired = _suppression_view(state="expired")
        with patch(
            "application.audit_service.AuditService.list_suppressions",
            return_value=[active, expired],
        ):
            result = AuditToolGroup().execute_tool(
                "audit.waivers",
                params={"workspace_id": str(WORKSPACE_ID), "state": "all"},
                auth_context=ADMIN_CTX,
                api_key=VALID_API_KEY,
            )
        assert result.success is True
        assert len(result.data["waivers"]) == 2

    def test_waivers_rejects_an_unknown_state(self):
        result = AuditToolGroup().execute_tool(
            "audit.waivers",
            params={"workspace_id": str(WORKSPACE_ID), "state": "banana"},
            auth_context=ADMIN_CTX,
            api_key=VALID_API_KEY,
        )
        assert result.success is False
        assert result.error_code == "VALIDATION_ERROR"

    def test_waivers_requires_workspace_id(self):
        result = AuditToolGroup().execute_tool(
            "audit.waivers", params={}, auth_context=ADMIN_CTX, api_key=VALID_API_KEY
        )
        assert result.success is False
        assert result.error_code == "VALIDATION_ERROR"


class TestAuditWaiversAuthority:
    """Requirement 4 â€” the deliberate, stricter-than-spec authority ruling.

    ``audit.waivers`` is a READ tool at the scope gate, but its handler
    evaluates the same approval-authority choke point as the REST twin
    ``GET .../audit/waivers/`` (spec E12). Reading governance metadata through
    a weaker door on MCP than on REST would be a transport asymmetry.
    """

    def test_editor_is_denied_without_approval_authority(self):
        with patch(
            "application.audit_service.AuditService.list_suppressions"
        ) as list_supp:
            result = AuditToolGroup().execute_tool(
                "audit.waivers",
                params={"workspace_id": str(WORKSPACE_ID)},
                auth_context=EDITOR_CTX,
                api_key=VALID_API_KEY,
            )
        assert result.success is False
        assert result.error_code == "PERMISSION_DENIED"
        list_supp.assert_not_called()

    def test_viewer_is_denied_without_approval_authority(self):
        result = AuditToolGroup().execute_tool(
            "audit.waivers",
            params={"workspace_id": str(WORKSPACE_ID)},
            auth_context=VIEWER_CTX,
            api_key=VALID_API_KEY,
        )
        assert result.success is False
        assert result.error_code == "PERMISSION_DENIED"


class TestSeAuditSuppressionVisibility:
    """AC-569-07 â€” audit.se_audit surfaces suppressed findings + counts."""

    def test_se_audit_marks_suppressed_findings(self):
        report = MagicMock()
        report.to_dict.return_value = {
            "tier": "standard",
            "counts": {
                "total": 1,
                "blockers": 1,
                "warnings": 0,
                "suppressed": 1,
                "suppressed_blockers": 1,
            },
            "findings": [
                {
                    "index": 0,
                    "rule_id": "TRACE-P1",
                    "severity": "blocker",
                    "suppressed": True,
                    "suppression_reason": _VALID_REASON,
                }
            ],
        }
        with patch(
            "application.audit_service.AuditService.run_audit", return_value=report
        ):
            result = AuditToolGroup().execute_tool(
                "audit.se_audit",
                params={"workspace_id": str(uuid4())},
                auth_context=ADMIN_CTX,
                api_key=VALID_API_KEY,
            )
        assert result.success is True
        assert result.data["findings"][0]["suppressed"] is True
        assert result.data["findings"][0]["suppression_reason"] == _VALID_REASON
        assert result.data["counts"]["suppressed"] >= 1

    def test_se_audit_forwards_include_suppressed(self):
        report = MagicMock()
        report.to_dict.return_value = {"tier": "standard", "counts": {}, "findings": []}
        with patch(
            "application.audit_service.AuditService.run_audit", return_value=report
        ) as run:
            AuditToolGroup().execute_tool(
                "audit.se_audit",
                params={"workspace_id": str(uuid4()), "include_suppressed": "false"},
                auth_context=ADMIN_CTX,
                api_key=VALID_API_KEY,
            )
        assert run.call_args.kwargs["include_suppressed"] is False

    def test_se_audit_rejects_a_non_boolean_include_suppressed(self):
        result = AuditToolGroup().execute_tool(
            "audit.se_audit",
            params={"workspace_id": str(uuid4()), "include_suppressed": "banana"},
            auth_context=ADMIN_CTX,
            api_key=VALID_API_KEY,
        )
        assert result.success is False
        assert result.error_code == "VALIDATION_ERROR"


class TestWaiverErrorCodeRegistry:
    """AC-569-32 â€” the three dedicated codes are registered (MCP side)."""

    def test_new_waiver_error_codes_are_registered(self):
        assert ERROR_CODE_MAP["WAIVER_REASON_REJECTED"] == -32008
        assert ERROR_CODE_MAP["WAIVER_FINDING_NOT_BLOCKING"] == -32009
        assert ERROR_CODE_MAP["SUPPRESSION_EXPIRED"] == -32010
        for code in (
            "WAIVER_REASON_REJECTED",
            "WAIVER_FINDING_NOT_BLOCKING",
            "SUPPRESSION_EXPIRED",
        ):
            assert code in ERROR_CODES
            assert ERROR_CODES[code].strip()
        # Not protocol errors: they must surface as isError on tools/call
        # (R3-02) â€” never as a numeric JSON-RPC error code.
        assert not (
            {
                "WAIVER_REASON_REJECTED",
                "WAIVER_FINDING_NOT_BLOCKING",
                "SUPPRESSION_EXPIRED",
            }
            & _PROTOCOL_ERROR_CODES
        )


@pytest.mark.django_db
class TestE2EWaiveFinding:
    """AC-569-02 â€” the tools/call wire shape (reviewer note Â§5)."""

    def test_placeholder_reason_returns_waiver_reason_rejected(self):
        registry, _, _ = _build_registry()
        handler = _handler(registry)
        params = {
            "workspace_id": str(WORKSPACE_UUID),
            "rule_id": "TRACE-P1",
            "reason": "ok",
        }

        with patch(
            "application.audit_service.AuditService.suppress_finding",
            side_effect=WaiverReasonPolicyViolation(
                "the suppression justification must contain at least 15 characters"
            ),
        ):
            # 1) The handler's ToolResult carries the stable string code (the
            #    existing convention — reviewer note §5).
            handler_result = registry._groups["audit"].execute_tool(
                "audit.waive_finding",
                params=dict(params),
                auth_context=ADMIN_CTX,
                api_key=VALID_API_KEY,
            )
            # 2) The raw tools/call frame carries only content + isError — no
            #    numeric JSON-RPC code (spec §3.5/R3-02).
            response = _post_tools_call(handler, "audit.waive_finding", params)

        assert handler_result.success is False
        assert handler_result.error_code == "WAIVER_REASON_REJECTED"
        assert "error" not in response
        assert response["result"]["isError"] is True
        # No numeric JSON-RPC code on this tools/call path.
        assert "code" not in response["result"]
        assert "Error:" in response["result"]["content"][0]["text"]

    def test_tools_call_success_returns_the_suppression(self):
        registry, _, _ = _build_registry()
        handler = _handler(registry)
        view = _suppression_view()

        with patch(
            "application.audit_service.AuditService.suppress_finding",
            return_value=(view, True),
        ), patch("mcp_server.tools.audit.write_mcp_audit"):
            response = _post_tools_call(
                handler,
                "audit.waive_finding",
                {
                    "workspace_id": str(WORKSPACE_UUID),
                    "rule_id": "TRACE-P1",
                    "reason": _VALID_REASON,
                },
            )

        assert "error" not in response
        assert "isError" not in response["result"]
        payload = json.loads(response["result"]["content"][0]["text"])
        assert payload["waiver_id"] == str(view.waiver_id)


# ---------------------------------------------------------------------------
# audit.remediate (#2233 follow-up) — the Adopt path
# ---------------------------------------------------------------------------


def _remediation_result(*, applied: bool = True, resolved: bool = True):
    """A stub ``RemediationResult`` with the documented ``to_dict`` shape."""
    result = MagicMock()
    result.applied = applied
    result.finding_resolved = resolved
    result.created_link_id = str(uuid4())
    result.to_dict.return_value = {
        "applied": applied,
        "finding_resolved": resolved,
        "created_link_id": result.created_link_id,
        "proposal": {"action_kind": "create_trace_link", "automatic": True},
    }
    return result


class TestAuditRemediateTool:
    """``audit.remediate`` is a plain WRITE tool (Editor+), not governance.

    REST documents the twin ``POST .../audit/remediate/`` as 403 "Editor+ in
    the workspace required", and ``AuditService.remediate`` enforces exactly
    that via ``_assert_write_permission``. The classifier half of that claim is
    pinned here; the runtime half is pinned by
    ``test_mcp_rbac_role_matrix.py`` (the anti-drift allowlist).
    """

    def _call(self, params: dict[str, Any], ctx: AuthContext = EDITOR_CTX):
        return AuditToolGroup().execute_tool(
            tool_name="audit.remediate",
            params=params,
            auth_context=ctx,
            api_key=VALID_API_KEY,
        )

    def test_is_a_write_tool_but_not_governance(self) -> None:
        from mcp_server.tool_registry import _WRITE_TOOL_PREFIXES

        assert "audit.remediate" in _WRITE_TOOL_PREFIXES
        assert "audit.remediate" not in _GOVERNANCE_TOOL_NAMES
        assert "audit" not in _GOVERNANCE_TOOL_NAMESPACES
        assert "audit.remediate" not in _READ_ONLY_TOOL_NAMES

    @patch("mcp_server.tools.audit.write_mcp_audit")
    @patch("application.audit_service.AuditService.remediate")
    def test_success_returns_the_result_and_audits(
        self, mock_remediate, mock_audit
    ):
        mock_remediate.return_value = _remediation_result()

        result = self._call(
            {
                "workspace_id": str(WORKSPACE_UUID),
                "rule_id": "TRACE-P1",
                "artifact_ids": [str(ENTITY_UUID)],
            }
        )

        assert result.success is True
        assert result.data["applied"] is True
        assert result.data["finding_resolved"] is True
        kwargs = mock_remediate.call_args.kwargs
        assert mock_remediate.call_args.args == (WORKSPACE_UUID, EDITOR_CTX)
        assert kwargs["rule_id"] == "TRACE-P1"
        assert kwargs["artifact_ids"] == [str(ENTITY_UUID)]
        assert kwargs["scope"] is None
        assert kwargs["scope_artifact_id"] is None

        audit_kwargs = mock_audit.call_args.kwargs
        assert audit_kwargs["tool_name"] == "audit.remediate"
        assert audit_kwargs["operation"] == "audit.remediate"
        assert audit_kwargs["entity_type"] == "AuditFinding"
        assert audit_kwargs["entity_id"] == WORKSPACE_UUID

    @patch("application.audit_service.AuditService.remediate")
    def test_forwards_scope_and_document_root(self, mock_remediate):
        mock_remediate.return_value = _remediation_result()

        with patch("mcp_server.tools.audit.write_mcp_audit"):
            result = self._call(
                {
                    "workspace_id": str(WORKSPACE_UUID),
                    "rule_id": "TRACE-P1",
                    "artifact_ids": [str(ENTITY_UUID)],
                    "scope": "document",
                    "scope_artifact_id": str(ENTITY_UUID),
                }
            )

        assert result.success is True
        kwargs = mock_remediate.call_args.kwargs
        assert kwargs["scope"] == "document"
        assert kwargs["scope_artifact_id"] == str(ENTITY_UUID)

    @pytest.mark.parametrize(
        "params",
        [
            {"workspace_id": str(WORKSPACE_UUID), "rule_id": "TRACE-P1"},
            {
                "workspace_id": str(WORKSPACE_UUID),
                "rule_id": "TRACE-P1",
                "artifact_ids": [],
            },
        ],
    )
    @patch("application.audit_service.AuditService.remediate")
    def test_artifact_ids_must_be_a_non_empty_array(self, mock_remediate, params):
        """REST's serializer declares the list required and ``allow_empty=False``."""
        result = self._call(params)
        assert result.success is False
        assert result.error_code == "VALIDATION_ERROR"
        mock_remediate.assert_not_called()

    @pytest.mark.parametrize(
        "params",
        [
            {"workspace_id": str(WORKSPACE_UUID), "artifact_ids": [str(ENTITY_UUID)]},
            {"rule_id": "TRACE-P1", "artifact_ids": [str(ENTITY_UUID)]},
            {
                "workspace_id": str(WORKSPACE_UUID),
                "rule_id": "TRACE-P1",
                "artifact_ids": [str(ENTITY_UUID)],
                "scope": "galaxy",
            },
            {
                "workspace_id": str(WORKSPACE_UUID),
                "rule_id": "TRACE-P1",
                "artifact_ids": [str(ENTITY_UUID)],
                "unexpected": 1,
            },
        ],
    )
    @patch("application.audit_service.AuditService.remediate")
    def test_shape_defects_are_validation_errors(self, mock_remediate, params):
        result = self._call(params)
        assert result.success is False
        assert result.error_code == "VALIDATION_ERROR"
        mock_remediate.assert_not_called()

    @pytest.mark.parametrize(
        ("exc", "expected"),
        [
            (PermissionDeniedError("editor required"), "PERMISSION_DENIED"),
            (NotFoundError("artifact gone"), "NOT_FOUND"),
            (ValidationError("no automatic fix"), "VALIDATION_ERROR"),
        ],
    )
    @patch("application.audit_service.AuditService.remediate")
    def test_service_errors_map_to_mcp_codes(self, mock_remediate, exc, expected):
        mock_remediate.side_effect = exc
        result = self._call(
            {
                "workspace_id": str(WORKSPACE_UUID),
                "rule_id": "TRACE-P1",
                "artifact_ids": [str(ENTITY_UUID)],
            }
        )
        assert result.success is False
        assert result.error_code == expected


@pytest.mark.django_db
class TestAuditRemediateWorkspaceScope:
    """A workspace outside the caller's reach must never be remediated.

    ``workspace_id`` is required, so the dispatcher narrows the caller's roles
    to it (same-tenant, no role -> PERMISSION_DENIED) and its tenant-scoped
    existence probe answers NOT_FOUND for a foreign tenant *before* the handler
    runs. Both are proven against the real ``ToolRegistry``.
    """

    @staticmethod
    def _make_workspace(tenant: Tenant, name: str):
        from persistence.middleware import clear_request_tenant, set_request_tenant
        from persistence.models import Workspace

        set_request_tenant(tenant.id)
        try:
            return Workspace.objects.create(tenant=tenant, name=name, is_active=True)
        finally:
            clear_request_tenant()

    def test_foreign_tenant_workspace_is_not_found(
        self, e2e_userrole_member, e2e_api_key_member
    ) -> None:
        other = Tenant.objects.create(
            name=f"Remediate foreign tenant {uuid4().hex[:8]}",
            slug=f"remediate-foreign-{uuid4().hex[:8]}",
            is_active=True,
        )
        foreign = self._make_workspace(other, "Other tenant workspace")

        with patch(
            "application.audit_service.AuditService.remediate"
        ) as mock_remediate:
            result = ToolRegistry().dispatch_request(
                tool_name="audit.remediate",
                params={
                    "workspace_id": str(foreign.id),
                    "rule_id": "TRACE-P1",
                    "artifact_ids": [str(ENTITY_UUID)],
                },
                api_key=e2e_api_key_member,
            )

        assert result.success is False
        assert result.error_code == "NOT_FOUND"
        mock_remediate.assert_not_called()

    def test_same_tenant_workspace_without_role_is_denied(
        self, e2e_tenant, e2e_userrole_member, e2e_api_key_member
    ) -> None:
        foreign = self._make_workspace(e2e_tenant, "Same tenant, no role")

        with patch(
            "application.audit_service.AuditService.remediate"
        ) as mock_remediate:
            result = ToolRegistry().dispatch_request(
                tool_name="audit.remediate",
                params={
                    "workspace_id": str(foreign.id),
                    "rule_id": "TRACE-P1",
                    "artifact_ids": [str(ENTITY_UUID)],
                },
                api_key=e2e_api_key_member,
            )

        assert result.success is False
        assert result.error_code == "PERMISSION_DENIED"
        mock_remediate.assert_not_called()
