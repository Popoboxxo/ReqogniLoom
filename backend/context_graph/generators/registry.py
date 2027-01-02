"""Named generator registry for derived context-graph edges (Issue #2729).

Before this module the projector carried a private, hardcoded
``_generator_registry()`` that knew exactly one generator (``glossary``).
Adding a vector/embedding, co-change or memory-derived generator would have
meant editing the projector itself. This registry is the single
registration/discovery/validation point:

- built-in generators register themselves here (``glossary`` via a lazy
  loader so importing the registry never forces every generator's ORM
  dependencies to import);
- future generators call :func:`register_generator` with an ``origin`` and
  optional confidence/version/metadata — no projector/service rewrite;
- the settings write path validates workspace-selected names with
  :func:`validate_generator_names`, so an unknown name is rejected at the
  boundary instead of being silently skipped during projection.

The module is framework-free on purpose: it must be importable (and its
pure registry logic unit-testable) without Django configured. Generator
*implementations* remain free to use the ORM when their loader runs.
"""
from __future__ import annotations

import logging
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID

from context_graph.types import ContextEdgeCandidate

logger = logging.getLogger(__name__)

__all__ = [
    "DEFAULT_GENERATOR_KEY",
    "GeneratorRegistry",
    "GeneratorSpec",
    "UnknownGeneratorError",
    "available_generator_names",
    "get_generator_registry",
    "register_generator",
    "resolve_generator",
    "unregister_generator",
    "validate_generator_names",
]

#: Registry key of the shipped deterministic glossary generator. The stored
#: candidate.generator label is ``glossary-v1`` (versioned independently) and
#: must not be confused with this selection key.
DEFAULT_GENERATOR_KEY = "glossary"

#: A generator produces candidates for one artifact.
GenerateFn = Callable[[UUID], list[ContextEdgeCandidate]]
#: A loader returns the live callable plus its edge-origin label. Loaders
#: exist so module attributes are read at *resolve* time (preserving patch
#: seams such as ``patch("...glossary.generate_for_artifact")``) rather than
#: capturing a function object at registry import time.
GeneratorLoader = Callable[[], tuple[GenerateFn, str]]


class UnknownGeneratorError(ValueError):
    """Raised when a workspace selects generator names the registry does not know."""


class GeneratorAlreadyRegisteredError(ValueError):
    """Raised on a duplicate registration unless ``replace=True``."""


@dataclass(frozen=True)
class GeneratorSpec:
    """Declarative metadata for one registered generator."""

    key: str
    origin: str
    description: str = ""
    version: str = ""
    default_confidence: float | None = None
    metadata: Mapping[str, Any] = field(default_factory=dict)


class GeneratorRegistry:
    """In-memory named-generator catalog.

    The registry itself stores no generator state beyond metadata and a
    loader/callable, so a process-wide singleton is safe. Tests that need an
    isolated catalog can instantiate this class directly.
    """

    def __init__(self) -> None:
        self._specs: dict[str, GeneratorSpec] = {}
        # Each entry is either a direct callable or a zero-arg loader. Both
        # are normalised through ``_resolve_entry``.
        self._direct: dict[str, GenerateFn] = {}
        self._loaders: dict[str, GeneratorLoader] = {}

    # -- registration ------------------------------------------------------

    def register(
        self,
        key: str,
        generate: GenerateFn | None = None,
        *,
        origin: str,
        loader: GeneratorLoader | None = None,
        description: str = "",
        version: str = "",
        default_confidence: float | None = None,
        metadata: Mapping[str, Any] | None = None,
        replace: bool = False,
    ) -> GeneratorSpec:
        """Register (or replace) one generator under ``key``.

        Exactly one of ``generate`` (direct callable) or ``loader`` (lazy
        ``(generate_fn, origin)`` factory) must be supplied. ``origin`` is
        required metadata regardless of the loading strategy.
        """
        if not isinstance(key, str) or not key.strip():
            raise ValueError("generator key must be a non-empty string")
        if generate is None and loader is None:
            raise ValueError(f"Generator '{key}' needs either 'generate' or 'loader'")
        if generate is not None and loader is not None:
            raise ValueError(f"Generator '{key}' accepts only one of 'generate'/'loader'")
        if not isinstance(origin, str) or not origin.strip():
            raise ValueError(f"Generator '{key}' requires a non-empty 'origin'")
        if key in self._specs and not replace:
            raise GeneratorAlreadyRegisteredError(
                f"Generator '{key}' is already registered (pass replace=True to override)"
            )

        spec = GeneratorSpec(
            key=key,
            origin=origin,
            description=description,
            version=version,
            default_confidence=default_confidence,
            metadata=dict(metadata or {}),
        )
        self._specs[key] = spec
        if generate is not None:
            self._direct[key] = generate
            self._loaders.pop(key, None)
        else:
            assert loader is not None
            self._loaders[key] = loader
            self._direct.pop(key, None)
        return spec

    def unregister(self, key: str) -> bool:
        """Remove a generator. Returns True when it was registered."""
        existed = key in self._specs
        self._specs.pop(key, None)
        self._direct.pop(key, None)
        self._loaders.pop(key, None)
        return existed

    # -- discovery / validation -------------------------------------------

    def names(self) -> list[str]:
        """Registered selection keys in registration order."""
        return list(self._specs.keys())

    def specs(self) -> dict[str, GeneratorSpec]:
        """Return a key→spec snapshot of all registered generators."""
        return dict(self._specs)

    def describe(self, key: str) -> GeneratorSpec:
        return self._specs[key]

    def is_registered(self, key: str) -> bool:
        return key in self._specs

    def unknown_names(self, names: Iterable[str] | None) -> list[str]:
        """Return the sorted unknown names among ``names`` (deduped)."""
        if not names:
            return []
        known = self._specs.keys()
        return sorted({str(name) for name in names if name not in known})

    def validate_names(self, names: Iterable[str] | None) -> None:
        """Raise :class:`UnknownGeneratorError` when any name is unknown."""
        unknown = self.unknown_names(names)
        if unknown:
            raise UnknownGeneratorError(f"Unknown generator(s): {unknown}")

    # -- resolution --------------------------------------------------------

    def resolve(self, key: str) -> tuple[GenerateFn, str] | None:
        """Return ``(generate_for_artifact, origin)`` or ``None`` if unknown.

        Loader-backed generators re-run the loader on every resolve so the
        returned function is always the current module attribute (important
        for monkeypatch seams and for modules reloaded in tests).
        """
        spec = self._specs.get(key)
        if spec is None:
            return None
        if key in self._direct:
            return self._direct[key], spec.origin
        loader = self._loaders.get(key)
        if loader is None:  # defensive: registry state invariant broken
            return None
        generate_fn, loader_origin = loader()
        # The loader's origin stays authoritative for the actual edge label;
        # the registration origin is metadata/validation and should agree.
        return generate_fn, loader_origin or spec.origin


# ---------------------------------------------------------------------------
# Built-in registration + process-wide default registry
# ---------------------------------------------------------------------------


def _load_glossary_generator() -> tuple[GenerateFn, str]:
    # Lazy import: importing the registry must not import the ORM-backed
    # glossary generator (and transitively Django) at module import time.
    from context_graph.generators import glossary

    return glossary.generate_for_artifact, glossary.ORIGIN


def _build_default_registry() -> GeneratorRegistry:
    registry = GeneratorRegistry()
    registry.register(
        DEFAULT_GENERATOR_KEY,
        loader=_load_glossary_generator,
        origin="derived-glossary",
        description=(
            "Deterministic glossary co-occurrence generator: artifacts whose "
            "titles mention the same glossary term receive a 'shares-term' edge."
        ),
        version="v1",
        default_confidence=1.0,
        metadata={"edge_kind": "shares-term", "deterministic": True},
    )
    return registry


_default_registry: GeneratorRegistry = _build_default_registry()


def get_generator_registry() -> GeneratorRegistry:
    """Return the process-wide generator registry."""
    return _default_registry


def register_generator(
    key: str,
    generate: GenerateFn | None = None,
    *,
    origin: str,
    loader: GeneratorLoader | None = None,
    description: str = "",
    version: str = "",
    default_confidence: float | None = None,
    metadata: Mapping[str, Any] | None = None,
    replace: bool = False,
) -> GeneratorSpec:
    """Register a generator on the process-wide default registry.

    Future vector/memory/co-change generators use this without touching the
    projector or the application service.
    """
    return _default_registry.register(
        key,
        generate,
        origin=origin,
        loader=loader,
        description=description,
        version=version,
        default_confidence=default_confidence,
        metadata=metadata,
        replace=replace,
    )


def unregister_generator(key: str) -> bool:
    """Remove a generator from the process-wide default registry."""
    return _default_registry.unregister(key)


def available_generator_names() -> list[str]:
    """Convenience: names of every generator in the default registry."""
    return _default_registry.names()


def validate_generator_names(names: Iterable[str] | None) -> None:
    """Validate ``names`` against the default registry."""
    _default_registry.validate_names(names)


def resolve_generator(key: str) -> tuple[GenerateFn, str] | None:
    """Resolve one generator from the default registry."""
    return _default_registry.resolve(key)
