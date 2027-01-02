"""Context-graph port/generator registry conformance (#2753).

Executable contract for the pluggable context-graph surface: the default adapter
must satisfy the port, the registry must expose deterministic metadata and reject
unknown generators, and alternate/fake ports must be injectable without
backend-specific leakage.
"""
from __future__ import annotations

import inspect

import pytest

from context_graph.generators.registry import (
    DEFAULT_GENERATOR_KEY,
    GeneratorRegistry,
    UnknownGeneratorError,
    get_generator_registry,
    validate_generator_names,
)
from context_graph.port import (
    ContextGraphPort,
    get_context_graph_port,
    override_context_graph_port,
    reset_context_graph_port,
)
from context_graph.postgres_adapter import PostgresContextGraphAdapter


class _FakePort(ContextGraphPort):
    def list_soft_edges(self, artifact_id, tenant_id, *, edge_kinds=None, min_confidence=0.0, limit=50):
        return []

    def apply_generator_projection(self, *, artifact_id, origin, candidates, tenant_id):
        return None

    def get_settings(self, workspace_id):
        return None

    def load_projection_snapshot(self, workspace_id):
        return None

    def save_settings(self, *, workspace_id, tenant_id, enabled, enabled_generators):
        raise NotImplementedError

    def ensure_settings_for_rebuild(self, *, workspace_id, tenant_id):
        raise NotImplementedError

    def mark_projection_success(self, settings_pk, event_id):
        return None

    def mark_projection_error(self, settings_pk, message):
        return None

    def resolve_workspace_tenant_id(self, workspace_id):
        return None

    def rebuild_workspace(self, workspace_id):
        raise NotImplementedError


class TestContextGraphPortConformance:
    def test_default_adapter_satisfies_port_contract(self):
        reset_context_graph_port()
        try:
            port = get_context_graph_port()
            assert isinstance(port, PostgresContextGraphAdapter)
            assert isinstance(port, ContextGraphPort)
            # All abstract methods must be concretely implemented.
            abstract = {
                name
                for name, member in inspect.getmembers(ContextGraphPort)
                if getattr(member, "__isabstractmethod__", False)
            }
            missing = [name for name in abstract if getattr(type(port), name) is getattr(ContextGraphPort, name)]
            assert missing == []
        finally:
            reset_context_graph_port()

    def test_override_injects_complete_fake_port(self):
        fake = _FakePort()
        reset_context_graph_port()
        try:
            with override_context_graph_port(fake) as active:
                assert active is fake
                assert get_context_graph_port() is fake
            assert get_context_graph_port() is not fake
        finally:
            reset_context_graph_port()


class TestGeneratorRegistryConformance:
    def test_default_registry_exposes_glossary_metadata(self):
        registry = get_generator_registry()
        assert DEFAULT_GENERATOR_KEY == "glossary"
        assert "glossary" in registry.names()
        spec = registry.describe("glossary")
        assert spec.origin == "derived-glossary"
        assert isinstance(spec.metadata, dict)
        assert spec.metadata.get("deterministic") is True

    def test_unknown_generator_rejected_with_sorted_names(self):
        registry = GeneratorRegistry()
        registry.register("known", lambda: [], origin="derived-known")
        with pytest.raises(UnknownGeneratorError) as exc:
            registry.validate_names(["zeta", "known", "alpha", "zeta"])
        msg = str(exc.value)
        assert "alpha" in msg and "zeta" in msg
        assert msg.index("alpha") < msg.index("zeta")

    def test_default_validation_rejects_unknown(self):
        validate_generator_names(["glossary"])
        with pytest.raises(UnknownGeneratorError):
            validate_generator_names(["definitely-not-a-real-generator"])

    def test_resolve_unknown_returns_none_not_exception(self):
        assert get_generator_registry().resolve("definitely-not-a-real-generator") is None
