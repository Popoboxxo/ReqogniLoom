"""memory.health.envelope - a capability lookup degrades instead of failing.

#2518 H-221: resolving the active backend (or reading ``capabilities`` off it)
used to run outside any guard, so a broken registry entry or a third-party
backend whose ``capabilities`` is not a dataclass turned a health read into a
500. The envelope must always answer, with the conservative defaults.
"""
from __future__ import annotations

from memory import health
from memory.backend_contract import MemoryCapabilities, MemoryHealth


def _stub_probes(monkeypatch) -> None:
    """Isolate the capability block from the four cached probes."""
    monkeypatch.setattr(
        health,
        "memory_health",
        lambda **_: MemoryHealth(ok=True, backend="pgvector", detail=""),
    )
    monkeypatch.setattr(health, "digest_available", lambda **_: True)
    monkeypatch.setattr(health, "ask_available", lambda **_: False)
    monkeypatch.setattr(health, "derivation_status", lambda **_: "unknown")


def test_envelope_degrades_when_the_backend_cannot_be_resolved(monkeypatch):
    _stub_probes(monkeypatch)

    def boom():
        raise RuntimeError("backend registry exploded")

    monkeypatch.setattr(health, "get_memory_backend", boom)

    envelope = health.envelope()

    assert envelope["backend"] == "pgvector"
    assert envelope["capabilities"]["scopes"] == list(MemoryCapabilities().scopes)


def test_envelope_degrades_when_capabilities_are_not_a_dataclass(monkeypatch):
    _stub_probes(monkeypatch)

    class ThirdPartyBackend:
        # asdict() raises TypeError on a non-dataclass - exactly the
        # "backend predates the declaration" case the code documents.
        capabilities = object()

    monkeypatch.setattr(health, "get_memory_backend", ThirdPartyBackend)

    envelope = health.envelope()

    assert envelope["capabilities"]["scopes"] == list(MemoryCapabilities().scopes)
