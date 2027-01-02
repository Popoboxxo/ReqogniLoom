"""Unit tests for the pluggable generator registry (Issue #2729).

These tests intentionally do NOT touch the database: the registry and its
contracts are framework-free. The glossary loader stays lazy, so importing
this module never imports the ORM-backed glossary generator.
"""
from __future__ import annotations

import pytest

from context_graph.generators.registry import (
    DEFAULT_GENERATOR_KEY,
    GeneratorAlreadyRegisteredError,
    GeneratorRegistry,
    UnknownGeneratorError,
    available_generator_names,
    get_generator_registry,
    register_generator,
    resolve_generator,
    unregister_generator,
    validate_generator_names,
)


def _candidate_stub():
    return []


class TestDefaultRegistry:
    def test_glossary_is_registered_by_default_with_origin_metadata(self):
        registry = get_generator_registry()
        assert DEFAULT_GENERATOR_KEY == "glossary"
        assert "glossary" in registry.names()
        spec = registry.describe("glossary")
        assert spec.origin == "derived-glossary"
        assert spec.metadata.get("deterministic") is True

    def test_validate_accepts_known_and_rejects_unknown_names(self):
        validate_generator_names(["glossary"])  # no raise
        registry = GeneratorRegistry()
        registry.register(
            "g", _candidate_stub, origin="derived-x"
        )
        registry.validate_names(["g"])

        with pytest.raises(UnknownGeneratorError) as exc:
            registry.validate_names(["nope", "g", "also-nope"])
        message = str(exc.value)
        # Sorted, de-duplicated style contract used by the service's 400 path.
        assert "also-nope" in message
        assert "nope" in message

    def test_unknown_names_are_sorted_and_deduped(self):
        registry = GeneratorRegistry()
        assert registry.unknown_names(None) == []
        assert registry.unknown_names(["b", "a", "b"]) == ["a", "b"]

    def test_default_module_validation_rejects_unknown(self):
        with pytest.raises(UnknownGeneratorError):
            validate_generator_names(["does-not-exist"])

    def test_default_names_expose_glossary(self):
        assert "glossary" in available_generator_names()

    def test_resolve_unknown_returns_none(self):
        assert resolve_generator("missing") is None


class TestRegistrationApi:
    def test_direct_callable_registration_resolves(self):
        registry = GeneratorRegistry()
        registry.register(
            "vec",
            _candidate_stub,
            origin="derived-embedding",
            description="vector neighbours",
            version="v1",
            default_confidence=0.8,
            metadata={"kind": "vector"},
        )
        resolved = registry.resolve("vec")
        assert resolved is not None
        fn, origin = resolved
        assert fn is _candidate_stub
        assert origin == "derived-embedding"

        spec = registry.describe("vec")
        assert spec.default_confidence == 0.8
        assert spec.metadata == {"kind": "vector"}

    def test_duplicate_registration_rejected_unless_replace(self):
        registry = GeneratorRegistry()
        registry.register("g", _candidate_stub, origin="o")
        with pytest.raises(GeneratorAlreadyRegisteredError):
            registry.register("g", _candidate_stub, origin="o2")

        registry.register("g", _candidate_stub, origin="o3", replace=True)
        assert registry.describe("g").origin == "o3"

    def test_unregister_removes_generator(self):
        registry = GeneratorRegistry()
        registry.register("g", _candidate_stub, origin="o")
        assert registry.unregister("g") is True
        assert registry.names() == []
        assert registry.unregister("g") is False

    def test_registration_requires_callable_or_loader_and_origin(self):
        registry = GeneratorRegistry()
        with pytest.raises(ValueError):
            registry.register("g", origin="o")  # neither callable nor loader
        with pytest.raises(ValueError):
            registry.register(
                "g", _candidate_stub, loader=lambda: (_candidate_stub, "o"), origin="o"
            )  # both forms
        with pytest.raises(ValueError):
            registry.register("g", _candidate_stub, origin=" ")  # blank origin
        with pytest.raises(ValueError):
            registry.register(" ", _candidate_stub, origin="o")  # blank key

    def test_loader_is_re_invoked_on_every_resolve_late_binding(self):
        """The projector's monkeypatch seam depends on module attributes being
        read at resolve time, not captured at registration time."""
        registry = GeneratorRegistry()
        state = {"fn": _candidate_stub}

        def loader():
            return state["fn"], "dynamic-origin"

        registry.register("lazy", loader=loader, origin="dynamic-origin")
        first = registry.resolve("lazy")
        assert first is not None and first[0] is _candidate_stub

        def replacement(_artifact_id):
            return []

        state["fn"] = replacement
        second = registry.resolve("lazy")
        assert second is not None and second[0] is replacement
        assert second[1] == "dynamic-origin"

    def test_module_level_registration_api_roundtrip(self):
        """register_generator/unregister_generator operate on the default
        registry — the public extension point for future generators."""
        name = "test-future-memory-generator"
        try:
            spec = register_generator(
                name,
                _candidate_stub,
                origin="llm-suggested",
                metadata={"future": True},
            )
            assert spec.key == name
            assert name in available_generator_names()
            assert resolve_generator(name) is not None
        finally:
            assert unregister_generator(name) is True
        assert name not in available_generator_names()
