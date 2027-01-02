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


def test_envelope_contains_derivation_slo_and_capabilities(monkeypatch):
    """#2732: / memory envelope surfaces capability-gated SLO + capabilities."""
    _stub_probes(monkeypatch)

    class _Backend:
        capabilities = MemoryCapabilities(dialectic=False, admin_stats=True, derivation_slo=False)
        derivation_status = "unsupported"

        def derivation_slo(self, tenant_id=None):
            from memory.backend_contract import unsupported_derivation_slo

            return unsupported_derivation_slo(derivation_status="unsupported", backend="pgvector")

    monkeypatch.setattr(health, "get_memory_backend", lambda: _Backend())
    monkeypatch.setattr(health, "derivation_slo_snapshot", lambda **_: {
        "supported": False,
        "source": "unsupported",
        "derivation_status": "unsupported",
        "queue_status": "unsupported",
        "queue_error_rate": None,
        "queue_depth": None,
        "thresholds": {"queue_error_rate": 0.1, "queue_depth": 1000},
        "breaches": {"derivation_failed": None, "queue_error_rate": None, "queue_depth": None},
    })

    envelope = health.envelope()

    assert "capabilities" in envelope
    assert envelope["capabilities"]["admin_stats"] is True
    assert "derivation_slo" in envelope
    assert envelope["derivation_slo"]["supported"] is False
    assert envelope["derivation_slo"]["queue_status"] == "unsupported"
    assert "thresholds" in envelope["derivation_slo"]
    assert "breaches" in envelope["derivation_slo"]


def test_derivation_slo_snapshot_scope_less_unknown_on_probe_error(monkeypatch):
    """#2732: scope-less SLO degrades to explicit unknown, never raises."""

    class _Broken:
        def derivation_slo(self, tenant_id=None):
            raise RuntimeError("boom")

    monkeypatch.setattr(health, "get_memory_backend", lambda: _Broken())
    monkeypatch.setattr(health, "memory_health", lambda **_: MemoryHealth(ok=False, backend="honcho", detail="x"))

    snap = health.derivation_slo_snapshot(use_cache=False)

    assert snap["supported"] is False
    assert snap["derivation_status"] == "unknown"
    assert snap["queue_status"] in {"unknown", "unsupported"}
