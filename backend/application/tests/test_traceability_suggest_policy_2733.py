"""Issue #2733 — explicit link-suggestion execution policy.

The policy is the single capability check shared by REST, MCP and the async
worker. These tests cover the pure role/principal decision without running the
auditor or an LLM provider.
"""

from __future__ import annotations

from uuid import uuid4

import pytest

from application.base import (
    PermissionDeniedError,
    ProducerContextRequiredError,
)
from application.traceability_suggest_service import (
    PRINCIPAL_KIND_AGENT_API_KEY,
    PRINCIPAL_KIND_HUMAN,
    authorize_suggest_links_execution,
    evaluate_suggest_links_policy,
)
from auth_tenancy.context import AuthContext, AuthMethod


def _context(
    *,
    roles: tuple[str, ...] = ("editor",),
    auth_method: AuthMethod = AuthMethod.BEARER_TOKEN,
    api_key_id=None,
    actor_type: str = "user",
    agent_label: str = "",
) -> AuthContext:
    return AuthContext(
        user_id=uuid4(),
        tenant_id=uuid4(),
        active_roles=roles,
        auth_method=auth_method,
        api_key_id=api_key_id,
        actor_type=actor_type,
        agent_label=agent_label,
    )


def test_human_editor_and_admin_are_allowed() -> None:
    for role in ("editor", "admin"):
        decision = evaluate_suggest_links_policy(_context(roles=(role,)))

        assert decision.allowed is True
        assert decision.principal_kind == PRINCIPAL_KIND_HUMAN

        execution = authorize_suggest_links_execution(_context(roles=(role,)))
        assert execution.principal_kind == PRINCIPAL_KIND_HUMAN
        assert execution.producer == "traceability.suggest_links"


def test_human_viewer_is_denied_as_permission_error() -> None:
    ctx = _context(roles=("viewer",))
    decision = evaluate_suggest_links_policy(ctx)

    assert decision.allowed is False
    assert decision.principal_kind == PRINCIPAL_KIND_HUMAN
    assert "write" in decision.reason.lower()

    with pytest.raises(PermissionDeniedError):
        authorize_suggest_links_execution(ctx)


def test_valid_agent_api_key_context_is_allowed(monkeypatch: pytest.MonkeyPatch) -> None:
    import application.traceability_suggest_service as module

    monkeypatch.setattr(module, "is_producer_context", lambda ctx: True)
    ctx = _context(
        auth_method=AuthMethod.API_KEY,
        api_key_id=uuid4(),
        actor_type="agent",
        agent_label="Trace Agent",
    )

    decision = evaluate_suggest_links_policy(ctx)

    assert decision.allowed is True
    assert decision.principal_kind == PRINCIPAL_KIND_AGENT_API_KEY
    execution = authorize_suggest_links_execution(ctx)
    assert execution.producer == "Trace Agent"


def test_invalid_api_key_context_is_denied_as_producer_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import application.traceability_suggest_service as module

    monkeypatch.setattr(module, "is_producer_context", lambda ctx: False)
    ctx = _context(
        roles=(),
        auth_method=AuthMethod.API_KEY,
        api_key_id=uuid4(),
        actor_type="user",
    )

    decision = evaluate_suggest_links_policy(ctx)

    assert decision.allowed is False
    assert decision.principal_kind == PRINCIPAL_KIND_AGENT_API_KEY
    with pytest.raises(ProducerContextRequiredError):
        authorize_suggest_links_execution(ctx)


def test_system_context_and_none_are_denied() -> None:
    system_ctx = AuthContext.system(tenant_id=uuid4())

    for ctx in (None, system_ctx):
        decision = evaluate_suggest_links_policy(ctx)  # type: ignore[arg-type]
        assert decision.allowed is False
        with pytest.raises(ProducerContextRequiredError):
            authorize_suggest_links_execution(ctx)  # type: ignore[arg-type]
