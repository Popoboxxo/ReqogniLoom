"""Contract-normalization tests for issue #2731.

The MCP memory/context contracts used one exact parameter spelling per tool
(``query`` vs. ``question``, ``session_id`` vs. ``session``, ``artifact_id``
vs. ``entity_id``, ...), so a natural-language caller failed with ``-32602``
for a synonym the handler could resolve without ambiguity.

This module pins the normalized contract at both layers:

* every published ``inputSchema`` advertises the accepted aliases (properties
  plus ``anyOf``/``allOf`` requiredness) and carries ``examples``;
* every handler actually accepts those aliases and forwards the canonical
  value to the Layer-2 service.

No database access is needed: the handler tests patch the Layer-2 service
seams (and the health envelope) so the alias wiring is observable
deterministically.
"""
from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest

from application.memory_admin_service import MemoryAdminService
from application.memory_entry_service import MemoryEntryService
from auth_tenancy.context import AuthContext, AuthMethod
from mcp_server.tools.admin import AdminToolGroup
from mcp_server.tools.base import ParameterError, alias_param, require_alias_param
from mcp_server.tools.cross_cutting import CrossCuttingToolGroup
from mcp_server.tools.cross_cutting_schemas import _TOOL_SCHEMAS as CROSS_SCHEMAS
from mcp_server.tools.memory import (
    MEMORY_CONTEXT_TOOL_CONTRACTS,
    MemoryToolGroup,
)


def _ctx() -> AuthContext:
    return AuthContext(
        user_id=uuid4(),
        tenant_id=uuid4(),
        active_roles=("editor",),
        auth_method=AuthMethod.API_KEY,
        scope="write",
    )


def _memory_schemas() -> dict[str, dict]:
    return {tool["name"]: tool for tool in MemoryToolGroup().get_tool_schemas()}


def _cross_schemas() -> dict[str, dict]:
    return {schema["name"]: schema for schema in CROSS_SCHEMAS}


# ---------------------------------------------------------------------------
# 1. Alias helper semantics (base.py)
# ---------------------------------------------------------------------------


class TestAliasHelpers:
    def test_canonical_wins_and_blank_falls_through(self):
        both = {"query": "canonical", "question": "alias"}
        assert alias_param(both, "query", "question") == "canonical"
        blank = {"query": "  ", "question": "alias"}
        assert alias_param(blank, "query", "question") == "alias"
        assert alias_param({"query": None, "question": None}, "query", "question") is None
        assert alias_param({}, "query", "question") is None

    def test_require_alias_names_every_accepted_spelling(self):
        with pytest.raises(ParameterError) as exc:
            require_alias_param({}, "query", "question")
        message = str(exc.value)
        assert "'query'" in message and "'question'" in message

        assert require_alias_param({"question": "q"}, "query", "question") == "q"


# ---------------------------------------------------------------------------
# 2. Schema-level contract (aliases documented and optional-canonical)
# ---------------------------------------------------------------------------


class TestSchemas:
    def test_memory_ask_schema_allows_query_or_question(self):
        schema = _memory_schemas()["memory.ask"]["inputSchema"]
        assert {"query", "question"} <= set(schema["properties"])
        assert schema["required"] == ["workspace_id"]
        assert {"required": ["query"]} in schema["anyOf"]
        assert {"required": ["question"]} in schema["anyOf"]
        assert schema["examples"]
        assert "question" in _memory_schemas()["memory.ask"]["description"]

    def test_memory_query_schema_allows_question_alias(self):
        tool = _memory_schemas()["memory.query"]
        schema = tool["inputSchema"]
        assert {"query", "question"} <= set(schema["properties"])
        assert "query" not in schema.get("required", [])
        assert {"required": ["query"]} in schema["anyOf"]
        assert {"required": ["question"]} in schema["anyOf"]
        assert schema["examples"]
        assert "question" in tool["description"]

    def test_memory_session_summaries_schema_allows_session_alias(self):
        tool = _memory_schemas()["memory.session_summaries"]
        schema = tool["inputSchema"]
        assert {"session_id", "session"} <= set(schema["properties"])
        assert schema["required"] == ["workspace_id"]
        assert {"required": ["session_id"]} in schema["anyOf"]
        assert {"required": ["session"]} in schema["anyOf"]
        assert schema["examples"]
        assert "session" in tool["description"]

    def test_memory_projection_schema_accepts_scope_or_workspace_id(self):
        tool = _memory_schemas()["memory.projection"]
        schema = tool["inputSchema"]
        assert schema.get("required") == []
        assert {"required": ["scope"]} in schema["anyOf"]
        assert {"required": ["workspace_id"]} in schema["anyOf"]
        assert schema["examples"]

    def test_memory_overview_description_documents_tool_contracts(self):
        assert "tool_contracts" in _memory_schemas()["memory.overview"]["description"]

    def test_traceability_query_schema_advertises_id_aliases(self):
        tool = _cross_schemas()["traceability.query"]
        schema = tool["inputSchema"]
        assert {"artifact_id", "entity_id", "source_id"} <= set(schema["properties"])
        assert schema.get("required") == []
        for key in ("artifact_id", "entity_id", "source_id"):
            assert {"required": [key]} in schema["anyOf"]
        assert schema["examples"]

    def test_change_impact_schema_advertises_id_and_type_aliases(self):
        tool = _cross_schemas()["context.change_impact"]
        schema = tool["inputSchema"]
        assert {
            "entity_id",
            "artifact_id",
            "entity_type",
            "artifact_type",
            "type",
        } <= set(schema["properties"])
        assert schema.get("required") == []
        id_group, type_group = schema["allOf"]
        assert {"required": ["entity_id"]} in id_group["anyOf"]
        assert {"required": ["artifact_id"]} in id_group["anyOf"]
        assert {"required": ["entity_type"]} in type_group["anyOf"]
        assert {"required": ["artifact_type"]} in type_group["anyOf"]
        assert {"required": ["type"]} in type_group["anyOf"]
        assert schema["examples"]

    def test_context_graph_settings_documents_strict_boolean_enabled(self):
        schema = next(
            s
            for s in AdminToolGroup._TOOL_SCHEMAS
            if s["name"] == "workspace.context_graph_settings"
        )
        enabled = schema["inputSchema"]["properties"]["enabled"]
        assert enabled["type"] == "boolean"
        assert "boolean" in schema["description"].lower()
        assert schema["inputSchema"]["examples"]


# ---------------------------------------------------------------------------
# 3. Handler-level alias acceptance (Layer-2 seams patched)
# ---------------------------------------------------------------------------


class TestMemoryHandlerAliases:
    def test_memory_ask_accepts_question_alias(self, monkeypatch):
        seen: dict[str, object] = {}

        def fake_ask(
            self, ctx, *, query, workspace_id, artifact_id=None, reasoning_level=None
        ):
            seen["query"] = query
            return SimpleNamespace(
                text="answer",
                generated_at=datetime.now(timezone.utc),
                backend="pgvector",
                degraded=False,
                detail="",
            )

        monkeypatch.setattr(MemoryEntryService, "ask", fake_ask)
        workspace_id = str(uuid4())
        result = MemoryToolGroup()._handle_ask(
            params={"question": "why do we prefer REST?", "workspace_id": workspace_id},
            auth_context=_ctx(),
            api_key=None,
        )
        assert result.success
        assert seen["query"] == "why do we prefer REST?"
        assert result.data["answer"] == "answer"

    def test_memory_ask_missing_both_aliases_names_both(self):
        result = MemoryToolGroup().execute_tool(
            "memory.ask",
            {"workspace_id": str(uuid4())},
            _ctx(),
            None,
        )
        assert not result.success
        assert result.error_code == "VALIDATION_ERROR"
        assert "'query'" in result.message and "'question'" in result.message

    def test_memory_query_accepts_question_alias(self, monkeypatch):
        seen: dict[str, object] = {}

        def fake_search(
            self,
            ctx,
            *,
            query,
            scopes=None,
            workspace_id=None,
            artifact_id=None,
            top_k=5,
            source="facts",
            min_score=None,
        ):
            seen["query"] = query
            return {
                "items": [],
                "count": 0,
                "backend": "pgvector",
                "degraded": False,
            }

        monkeypatch.setattr(MemoryEntryService, "search", fake_search)
        result = MemoryToolGroup()._handle_query(
            params={
                "question": "deployment constraints",
                "scope": "user",
            },
            auth_context=_ctx(),
            api_key=None,
        )
        assert result.success
        assert seen["query"] == "deployment constraints"

    def test_memory_query_missing_both_aliases_names_both(self):
        result = MemoryToolGroup().execute_tool(
            "memory.query",
            {"scope": "user"},
            _ctx(),
            None,
        )
        assert not result.success
        assert result.error_code == "VALIDATION_ERROR"
        assert "'query'" in result.message and "'question'" in result.message

    def test_session_summaries_accepts_session_alias(self, monkeypatch):
        seen: dict[str, object] = {}

        def fake_summaries(self, ctx, *, workspace_id, session_id):
            seen["workspace_id"] = workspace_id
            seen["session_id"] = session_id
            return {
                "summaries": [],
                "backend": "pgvector",
                "degraded": False,
                "detail": "",
            }

        monkeypatch.setattr(MemoryEntryService, "session_summaries", fake_summaries)
        workspace_id = str(uuid4())
        result = MemoryToolGroup()._handle_session_summaries(
            params={"workspace_id": workspace_id, "session": "s_alias_session"},
            auth_context=_ctx(),
            api_key=None,
        )
        assert result.success
        assert seen["workspace_id"] == UUID(workspace_id)
        assert seen["session_id"] == "s_alias_session"

    def test_projection_infers_workspace_scope_from_workspace_id(self, monkeypatch):
        seen: dict[str, object] = {}

        def fake_projection(self, ctx, scope, workspace_id=None):
            seen["scope"] = scope
            seen["workspace_id"] = workspace_id
            return {}

        monkeypatch.setattr(MemoryAdminService, "get_projection", fake_projection)
        monkeypatch.setattr(
            "mcp_server.tools.memory.lite_envelope",
            lambda: {"backend": "pgvector", "degraded": False},
        )
        workspace_id = str(uuid4())
        result = MemoryToolGroup()._handle_projection(
            params={"workspace_id": workspace_id},
            auth_context=_ctx(),
            api_key=None,
        )
        assert result.success
        assert seen["scope"] == "workspace"
        assert seen["workspace_id"] == UUID(workspace_id)

    def test_projection_without_scope_or_workspace_id_is_validation_error(self):
        result = MemoryToolGroup().execute_tool(
            "memory.projection",
            {},
            _ctx(),
            None,
        )
        assert not result.success
        assert result.error_code == "VALIDATION_ERROR"
        assert "scope" in result.message and "workspace_id" in result.message

    def test_overview_exposes_tool_contracts_additively(self, monkeypatch):
        monkeypatch.setattr(
            MemoryAdminService,
            "list_workspace_overview",
            lambda self, ctx: [],
        )
        monkeypatch.setattr(
            "mcp_server.tools.memory.envelope",
            lambda: {
                "backend": "pgvector",
                "ok": True,
                "detail": "",
                "degraded": False,
                "digest_available": True,
                "ask_available": False,
                "derivation_status": "unsupported",
                "capabilities": {},
            },
        )
        result = MemoryToolGroup()._handle_overview(
            params={},
            auth_context=_ctx(),
            api_key=None,
        )
        assert result.success
        assert result.data["tool_contracts"] == MEMORY_CONTEXT_TOOL_CONTRACTS
        # Existing keys keep their names and shapes.
        assert result.data["results"] == []
        assert "capabilities" in result.data
        assert result.data["backend"] == "pgvector"


# ---------------------------------------------------------------------------
# 4. Cross-cutting alias acceptance (change_impact, traceability.query)
# ---------------------------------------------------------------------------


class _FakeChangeImpact:
    def __init__(self) -> None:
        self.entity_calls: list[dict] = []
        self.artifact_calls: list[dict] = []

    def get_anchor(self, entity_type, entity_id, *, tenant_id):
        self.entity_calls.append(
            {"entity_type": entity_type, "entity_id": entity_id, "tenant_id": tenant_id}
        )
        return None

    def get_anchor_by_artifact(self, entity_type, artifact_id, *, tenant_id):
        self.artifact_calls.append(
            {
                "entity_type": entity_type,
                "artifact_id": artifact_id,
                "tenant_id": tenant_id,
            }
        )
        return None


class TestChangeImpactAliases:
    def _group(self, monkeypatch) -> tuple[CrossCuttingToolGroup, _FakeChangeImpact]:
        monkeypatch.setattr(
            "mcp_server.tools.cross_cutting.service_backed_queries_enabled",
            lambda: True,
        )
        group = CrossCuttingToolGroup()
        fake = _FakeChangeImpact()
        group._change_impact = fake
        return group, fake

    def test_type_alias_and_entity_id(self, monkeypatch):
        group, fake = self._group(monkeypatch)
        entity_id = uuid4()
        result = group.execute_tool(
            "context.change_impact",
            {"entity_id": str(entity_id), "type": "Requirement"},
            _ctx(),
            "",
        )
        assert not result.success
        assert result.error_code == "NOT_FOUND"
        assert len(fake.entity_calls) == 1
        call = fake.entity_calls[0]
        assert call["entity_type"] == "Requirement"
        assert call["entity_id"] == entity_id
        assert fake.artifact_calls == []

    def test_artifact_id_alias_resolves_by_artifact(self, monkeypatch):
        group, fake = self._group(monkeypatch)
        artifact_id = uuid4()
        result = group.execute_tool(
            "context.change_impact",
            {"artifact_id": str(artifact_id), "artifact_type": "Requirement"},
            _ctx(),
            "",
        )
        assert not result.success
        assert result.error_code == "NOT_FOUND"
        assert "artifact_id" in result.message
        assert fake.entity_calls == []
        assert len(fake.artifact_calls) == 1
        assert fake.artifact_calls[0]["entity_type"] == "Requirement"
        assert fake.artifact_calls[0]["artifact_id"] == artifact_id

    def test_lowercase_entity_type_still_rejected(self, monkeypatch):
        group, _ = self._group(monkeypatch)
        result = group.execute_tool(
            "context.change_impact",
            {"entity_id": str(uuid4()), "artifact_type": "requirement"},
            _ctx(),
            "",
        )
        assert not result.success
        assert result.error_code == "VALIDATION_ERROR"
        assert "entity_type" in result.message

    def test_missing_id_or_type_error_names_aliases(self, monkeypatch):
        group, _ = self._group(monkeypatch)
        result = group.execute_tool(
            "context.change_impact",
            {},
            _ctx(),
            "",
        )
        assert not result.success
        assert result.error_code == "VALIDATION_ERROR"
        assert "entity_id" in result.message
        assert "artifact_id" in result.message
        assert "entity_type" in result.message


class _FakeTraceService:
    def __init__(self, artifact_id: UUID) -> None:
        self.artifact_id = artifact_id
        self.resolved: list[UUID] = []

    def resolve_entity_to_artifact_id(self, artifact_id, *, ctx):
        self.resolved.append(artifact_id)
        return self.artifact_id

    def list_links_for_entity(self, *, entity_id, direction, ctx):
        return []


class TestTraceabilityQueryAliases:
    def _run(self, monkeypatch, params: dict):
        artifact_id = uuid4()
        group = CrossCuttingToolGroup()
        fake = _FakeTraceService(artifact_id)
        group._trace_service = fake
        result = group.execute_tool("traceability.query", params, _ctx(), "")
        return result, fake, artifact_id

    def test_entity_id_alias_is_accepted(self, monkeypatch):
        entity_id = uuid4()
        result, fake, artifact_id = self._run(
            monkeypatch, {"entity_id": str(entity_id), "direction": "both"}
        )
        assert result.success
        assert fake.resolved == [entity_id]
        assert result.data["artifact_id"] == str(entity_id)
        assert result.data["resolved_artifact_id"] == str(artifact_id)

    def test_source_id_alias_is_accepted(self, monkeypatch):
        source_id = uuid4()
        result, fake, _ = self._run(
            monkeypatch, {"source_id": str(source_id), "direction": "upstream"}
        )
        assert result.success
        assert fake.resolved == [source_id]
        assert result.data["count"] == 0


# ---------------------------------------------------------------------------
# 5. Strict boolean stays strict (workspace.context_graph_settings)
# ---------------------------------------------------------------------------


class TestContextGraphSettingsBoolean:
    def test_string_boolean_is_rejected_clearly(self):
        result = AdminToolGroup().execute_tool(
            "workspace.context_graph_settings",
            {"workspace_id": str(uuid4()), "enabled": "true"},
            _ctx(),
            "",
        )
        assert not result.success
        assert result.error_code == "VALIDATION_ERROR"
        assert "JSON boolean" in result.message

    def test_missing_enabled_is_rejected_clearly(self):
        result = AdminToolGroup().execute_tool(
            "workspace.context_graph_settings",
            {"workspace_id": str(uuid4())},
            _ctx(),
            "",
        )
        assert not result.success
        assert result.error_code == "VALIDATION_ERROR"
        assert "enabled" in result.message


# ---------------------------------------------------------------------------
# 6. Discovery block covers the normalized tools
# ---------------------------------------------------------------------------


def test_tool_contracts_covers_the_normalized_tools():
    expected = {
        "memory.ask",
        "memory.query",
        "memory.session_summaries",
        "memory.projection",
        "memory.overview",
        "traceability.query",
        "context.change_impact",
        "workspace.context_graph_settings",
    }
    assert expected <= set(MEMORY_CONTEXT_TOOL_CONTRACTS)
    assert MEMORY_CONTEXT_TOOL_CONTRACTS["memory.ask"]["aliases"] == {
        "query": ["question"]
    }
    assert MEMORY_CONTEXT_TOOL_CONTRACTS["memory.session_summaries"]["aliases"] == {
        "session_id": ["session"]
    }
    assert MEMORY_CONTEXT_TOOL_CONTRACTS["traceability.query"]["aliases"] == {
        "artifact_id": ["entity_id", "source_id"]
    }
