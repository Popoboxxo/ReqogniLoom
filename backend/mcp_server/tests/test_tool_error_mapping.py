"""Central MCP tool error mapping (#1663, #1661, N2-N4).

A domain validation, not-found, permission, optimistic-lock, integrity or
workflow-state failure must reach the client as its own error code instead of
the masked ``INTERNAL_ERROR``. These tests pin both the mapping table and the
fact that the generic group no longer swallows those exceptions itself.
"""
from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import patch
from uuid import UUID

import pytest
from django.db import IntegrityError

from application.base import OptimisticLockError
from auth_tenancy.context import AuthContext, AuthMethod
from mcp_server.tools.base import map_tool_exception
from memory.backends import MemoryBackendUnavailableError
from mcp_server.tools.generic import GenericCrudToolGroup
from persistence.errors import NotFoundError, PermissionDeniedError, ValidationError
from workflow.lifecycle_manager import WorkflowConflictError, WorkflowStateError
from workflow.services import WorkflowItemNotFoundError

CTX = AuthContext(
    user_id=UUID("00000000-0000-0000-0000-000000000001"),
    tenant_id=UUID("00000000-0000-0000-0000-000000000002"),
    active_roles=("admin",),
    auth_method=AuthMethod.API_KEY,
    api_key_id=UUID("00000000-0000-0000-0000-000000000003"),
)
WORKSPACE_ID = UUID("00000000-0000-0000-0000-000000000010")
ENTITY_ID = UUID("00000000-0000-0000-0000-000000000020")


@pytest.mark.parametrize(
    ("exc", "code"),
    [
        (ValidationError("bad input"), "VALIDATION_ERROR"),
        (NotFoundError("gone"), "NOT_FOUND"),
        (PermissionDeniedError("nope"), "PERMISSION_DENIED"),
        (OptimisticLockError("stale"), "CONFLICT"),
        (IntegrityError("uq_tracelink_edge"), "CONFLICT"),
        (WorkflowConflictError("stale"), "CONFLICT"),
        # Issue #1823: an unreachable memory engine is a retryable upstream
        # state, answered with the same code REST uses.
        (MemoryBackendUnavailableError("ServerError: 500"), "SERVICE_UNAVAILABLE"),
        (WorkflowItemNotFoundError("gone"), "NOT_FOUND"),
        (WorkflowStateError("wrong state"), "INVALID_STATE"),
    ],
)
def test_known_domain_exceptions_are_mapped(exc, code):
    mapped = map_tool_exception(exc)
    assert mapped is not None
    assert mapped[0] == code


def test_unknown_exception_stays_masked():
    assert map_tool_exception(KeyError("boom")) is None


def test_cycle_detected_error_is_a_validation_error():
    """#1986: CycleDetectedError is a plain Exception, not a domain ValidationError."""
    from traceability.exceptions import CycleDetectedError

    mapped = map_tool_exception(CycleDetectedError("decomposes"))
    assert mapped is not None
    assert mapped[0] == "VALIDATION_ERROR"
    assert "cycle" in mapped[1].lower()


def test_invalid_state_code_is_registered_on_both_dispatch_paths():
    """#573 used INVALID_STATE long before it was registered (#1082 class)."""
    from mcp_server.protocol_handler import ERROR_CODE_MAP, ERROR_CODES

    assert "INVALID_STATE" in ERROR_CODES
    assert "INVALID_STATE" in ERROR_CODE_MAP


def test_service_unavailable_is_registered_on_both_dispatch_paths():
    """Issue #1823: the direct-dispatch path must not collapse it to -32603."""
    from mcp_server.protocol_handler import (
        _PROTOCOL_ERROR_CODES,
        ERROR_CODE_MAP,
        ERROR_CODES,
    )

    assert ERROR_CODES["SERVICE_UNAVAILABLE"].strip()
    assert ERROR_CODE_MAP["SERVICE_UNAVAILABLE"] == -32020
    # A tool-execution error, never a protocol error: tools/call answers
    # ``result.isError == true`` with the string code.
    assert "SERVICE_UNAVAILABLE" not in _PROTOCOL_ERROR_CODES


class _UpdateRaisesService:
    """Minimal generic-group service whose update raises a domain error."""

    def __init__(self, exc: Exception) -> None:
        self._exc = exc

    def create(self, ctx, workspace_id, term, definition=None):
        return SimpleNamespace(id=ENTITY_ID, workspace_id=WORKSPACE_ID)

    def update(self, ctx, term_id, definition=None):
        raise self._exc

    def delete(self, ctx, term_id):
        return None

    def get(self, ctx, term_id):
        return SimpleNamespace(id=term_id, workspace_id=WORKSPACE_ID)

    def list_by_workspace(self, workspace_id, ctx, include_deleted=False):
        return []


def _run_update(exc: Exception):
    group = GenericCrudToolGroup("glossary", lambda: _UpdateRaisesService(exc))
    with patch("mcp_server.tools.generic.validate_artifact_write", return_value=None):
        return group.execute_tool(
            "glossary.update",
            {"id": str(ENTITY_ID), "definition": "x"},
            CTX,
            "reqlo_test_key",
        )


@pytest.mark.django_db  # the handler opens a transaction
def test_generic_update_maps_validation_error():
    result = _run_update(ValidationError("duplicate term"))
    assert result.error_code == "VALIDATION_ERROR"
    assert result.message == "duplicate term"


@pytest.mark.django_db  # the handler opens a transaction
def test_generic_update_maps_integrity_error_to_conflict():
    result = _run_update(IntegrityError("uq_glossary_workspace_term"))
    assert result.error_code == "CONFLICT"
    # The driver message must not leak constraint/table names.
    assert "uq_glossary" not in result.message


def test_missing_required_parameter_is_a_protocol_error():
    """#2334: an argument-contract violation is -32602, not a 200 isError.

    ``execute_tool`` marks it on the ToolResult (``protocol_error``), which is
    what makes ``tools/call`` answer a JSON-RPC error frame. The string code
    stays ``VALIDATION_ERROR`` for existing consumers.
    """
    group = GenericCrudToolGroup("glossary", lambda: _UpdateRaisesService(KeyError("unused")))
    result = group.execute_tool("glossary.update", {}, CTX, "reqlo_test_key")

    assert result.success is False
    assert result.error_code == "VALIDATION_ERROR"
    assert result.protocol_error is True
    assert "id" in result.message
