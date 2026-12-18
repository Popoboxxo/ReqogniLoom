"""FilterService read-permission gate (H-08, issue #2518).

``compile_expression_q`` is a read path and applies the same positive RBAC
check as ``capabilities``/``validate`` instead of relying on the calling
view's permission class alone.
"""
from __future__ import annotations

import uuid

import pytest

from application.filter_ast import FilterError
from application.filter_service import FilterService
from application.table_query_service import TableQueryService
from auth_tenancy.context import AuthContext, AuthMethod
from persistence.errors import PermissionDeniedError


def _ctx(*roles: str) -> AuthContext:
    return AuthContext(
        user_id=uuid.uuid4(),
        tenant_id=uuid.uuid4(),
        active_roles=roles,
        auth_method=AuthMethod.BEARER_TOKEN,
    )


def test_compile_expression_q_denies_without_a_read_capable_role():
    """An empty role set fails closed before any parsing/compilation happens."""
    with pytest.raises(PermissionDeniedError):
        FilterService().compile_expression_q(
            _ctx(), uuid.uuid4(), "Requirement", "status == 'draft'"
        )


def test_compile_expression_q_passes_the_gate_for_a_viewer(monkeypatch):
    """A read-capable role gets past the gate: the empty capability list then
    makes the parser reject the field with a FilterError (not a permission
    error)."""
    monkeypatch.setattr(
        TableQueryService,
        "attributes",
        lambda self, ctx, workspace_id, item_type: [],
    )
    with pytest.raises(FilterError):
        FilterService().compile_expression_q(
            _ctx("viewer"), uuid.uuid4(), "Requirement", "status == 'draft'"
        )
