"""MCP parity for the three prompt-validation stages (issue #2264)."""
from __future__ import annotations

import pytest

from application.prompt_validation_service import PROMPT_UNKNOWN_VAR
from auth_tenancy.context import AuthContext
from mcp_server.tools.prompt_template import PromptTemplateToolGroup
from persistence.models import Tenant, User
from persistence.tenancy import TenantContext


@pytest.fixture
def mcp_ctx(db):
    tenant = Tenant.objects.create(name="PVM T", slug="pvm-t")
    user = User.objects.create(username="pvm-user", email="pvm@t.test", tenant=tenant)
    TenantContext.set_tenant(tenant.id)
    try:
        yield AuthContext(
            user_id=user.id,
            tenant_id=tenant.id,
            active_roles=("admin",),
            auth_method="test",
            api_key_id=None,
        )
    finally:
        TenantContext.clear_tenant()


def test_validate_tool_reports_static_findings(mcp_ctx):
    result = PromptTemplateToolGroup().execute_tool(
        "prompt_template.validate",
        {
            "slot": "need_to_sysreq",
            "content": "You are an assistant. Your task: {typo_var}.",
        },
        mcp_ctx,
        "reqlo_test_key",
    )

    assert result.success is True
    assert result.data["valid"] is False
    assert PROMPT_UNKNOWN_VAR in [f["code"] for f in result.data["findings"]]
    assert result.data["unknown_placeholders"] == ["typo_var"]


def test_render_preview_tool_renders_with_explicit_values(mcp_ctx):
    result = PromptTemplateToolGroup().execute_tool(
        "prompt_template.render_preview",
        {
            "slot": "need_to_sysreq",
            "fixtures": "none",
            "variables": {
                "need_title": "MCP Title",
                "need_description": "MCP description",
            },
        },
        mcp_ctx,
        "reqlo_test_key",
    )

    assert result.success is True
    assert "MCP Title" in result.data["rendered"]
    assert result.data["resolved_variables"]["need_title"] == "MCP Title"


def test_review_tool_degrades_without_a_real_provider(mcp_ctx, monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "mock")
    result = PromptTemplateToolGroup().execute_tool(
        "prompt_template.review",
        {"slot": "need_to_sysreq", "content": "You are an assistant."},
        mcp_ctx,
        "reqlo_test_key",
    )

    assert result.success is True
    assert result.data["status"] == "unavailable"
    assert result.data["reason"] == "mock_provider"


def test_render_preview_tool_rejects_a_non_object_variables_param(mcp_ctx):
    result = PromptTemplateToolGroup().execute_tool(
        "prompt_template.render_preview",
        {"slot": "need_to_sysreq", "variables": ["not", "an", "object"]},
        mcp_ctx,
        "reqlo_test_key",
    )

    assert result.success is False
    assert result.error_code == "VALIDATION_ERROR"
