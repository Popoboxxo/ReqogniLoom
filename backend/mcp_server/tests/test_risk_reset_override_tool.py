"""Wiring tests for the ``risk.reset_override`` MCP action (#2632 / AC-5).

The REST twin (``POST /api/v1/risks/{id}/reset-override/``) and the service
(``RiskService.reset_manual_override``) are covered by
``rest_api/tests/test_risk_reset_override.py``. These tests pin the thin MCP
wrapper: tool-name dispatch, parameter shaping, service delegation and the
typed error mapping. The service itself is a MagicMock, so no database or
reaction engine runs here.
"""

from __future__ import annotations

from unittest.mock import MagicMock
from uuid import uuid4

from application.base import NotFoundError, PermissionDeniedError
from mcp_server.tools.generic import GenericCrudToolGroup
from mcp_server.tools.risk import RiskActionToolGroup


def _group(service_error: Exception | None = None):
    svc = MagicMock()
    risk_obj = MagicMock()
    risk_obj.id = uuid4()
    if service_error is not None:
        svc.reset_manual_override.side_effect = service_error
    else:
        svc.reset_manual_override.return_value = risk_obj

    inner = MagicMock(spec=GenericCrudToolGroup)
    inner._service = svc
    inner._to_dict.return_value = {"id": str(risk_obj.id), "severity": "high"}
    # The extra action never falls through to the wrapped CRUD group, but the
    # spec'd attribute keeps the double honest if dispatch ever changes.
    inner.execute_tool = MagicMock()

    group = RiskActionToolGroup(inner)
    return group, svc, inner


def _ctx() -> MagicMock:
    return MagicMock()


def test_reset_override_delegates_to_service_and_serializes() -> None:
    group, svc, inner = _group()
    risk_id = uuid4()
    ctx = _ctx()

    result = group.execute_tool(
        "risk.reset_override",
        {
            "id": str(risk_id),
            "attribute": "severity",
            "change_reason": "reaction rule corrected the value",
        },
        ctx,
        "test-key",
    )

    svc.reset_manual_override.assert_called_once()
    _, kwargs = svc.reset_manual_override.call_args
    assert kwargs["risk_id"] == risk_id
    assert kwargs["attribute"] == "severity"
    assert kwargs["change_reason"] == "reaction rule corrected the value"
    assert kwargs["ctx"] is ctx
    inner._to_dict.assert_called_once()
    # A ToolResult is returned (no exception); the wrapped CRUD half is not used.
    assert result is not None
    inner.execute_tool.assert_not_called()


def test_reset_override_requires_a_non_blank_attribute() -> None:
    group, svc, _ = _group()

    result = group.execute_tool(
        "risk.reset_override",
        {"id": str(uuid4())},
        _ctx(),
        "test-key",
    )

    svc.reset_manual_override.assert_not_called()
    assert result is not None


def test_reset_override_blank_attribute_is_rejected() -> None:
    group, svc, _ = _group()

    group.execute_tool(
        "risk.reset_override",
        {"id": str(uuid4()), "attribute": "   "},
        _ctx(),
        "test-key",
    )

    svc.reset_manual_override.assert_not_called()


def test_reset_override_permission_denied_is_mapped_not_raised() -> None:
    group, svc, _ = _group(PermissionDeniedError("no write authority"))

    result = group.execute_tool(
        "risk.reset_override",
        {"id": str(uuid4()), "attribute": "severity"},
        _ctx(),
        "test-key",
    )

    # The service gate ran and raised; the handler converts it to an error
    # ToolResult instead of leaking an exception to the dispatcher.
    svc.reset_manual_override.assert_called_once()
    assert result is not None


def test_reset_override_not_found_is_mapped_not_raised() -> None:
    group, svc, _ = _group(NotFoundError("Risk not found"))

    result = group.execute_tool(
        "risk.reset_override",
        {"id": str(uuid4()), "attribute": "severity"},
        _ctx(),
        "test-key",
    )

    svc.reset_manual_override.assert_called_once()
    assert result is not None
