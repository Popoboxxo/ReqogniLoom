"""Reusable backend capability conformance suite (#2753).

Complements ``test_backend_contract.py`` by pinning the *capability contract*:
every registered backend must declare capabilities that match behavior, and each
surface must answer honestly (explicit unsupported/unknown/degraded/empty) rather
than fabricating zeros or silent fallbacks. The suite is parameterized over the
real registered backends (pgvector, honcho, qdrant) using offline fakes for the
external ones so it stays deterministic and DB-light where possible.

This is an executable contract: a new backend registered without satisfying it
must fail here.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone as dt_timezone
from types import SimpleNamespace
from unittest import mock
from uuid import UUID, uuid4

import pytest

from memory.backend_contract import (
    DEFAULT_SLO_QUEUE_DEPTH_THRESHOLD,
    DEFAULT_SLO_QUEUE_ERROR_RATE_THRESHOLD,
    VALID_CONSOLIDATION_STATUSES,
    VALID_DERIVATION_STATUSES,
    VALID_MEMORY_SCOPES,
    VALID_QUERY_SOURCES,
    VALID_QUEUE_SLO_STATUSES,
    VALID_STATS_SOURCES,
    ConsolidationResult,
    MemoryAnswer,
    MemoryCapabilities,
    MemoryDerivationSLO,
    MemoryDigest,
    MemoryEntryRef,
    MemoryHealth,
    MemoryScopeStats,
    _score_from_distance,
)
from memory.backends import MEMORY_BACKEND_REGISTRY, _tenant_context, get_memory_backend
from memory.honcho_backend import HonchoMemoryBackend
from memory.qdrant_backend import QdrantMemoryBackend
from memory.tests.qdrant_fakes import FakeQdrantClient, FakeQdrantModels
from persistence.models import Artifact
from persistence.tests.factories import active_tenant, make_user, make_workspace

_SCOPES = ("user", "workspace", "artifact")


# ---------------------------------------------------------------------------
# Offline fakes (minimal, deterministic)
# ---------------------------------------------------------------------------


class _FakeConclusionScope:
    def __init__(self, store: list) -> None:
        self._store = store

    def create(self, payload: list[dict]) -> list:
        created = []
        for item in payload:
            c = SimpleNamespace(id=f"nano{uuid4().hex[:12]}", content=item["content"])
            self._store.append(c)
            created.append(c)
        return created

    def query(self, text: str, top_k: int = 5) -> list:
        return list(self._store)[:top_k]

    def list(self, size: int = 20, filters=None):
        items = list(self._store)[:size]
        return SimpleNamespace(items=items)

    def delete(self, conclusion_id: str) -> None:
        self._store[:] = [c for c in self._store if c.id != conclusion_id]


class _FakeSession:
    def __init__(self, session_id: str) -> None:
        self.id = session_id
        self.messages: list = []
        self.configuration = None
        self.summaries_result = SimpleNamespace(short_summary=None, long_summary=None)

    def add_messages(self, messages: list) -> list:
        self.messages.extend(messages)
        return list(messages)

    def summaries(self):
        return self.summaries_result

    def get_configuration(self):
        return None

    def set_configuration(self, configuration) -> None:
        self.configuration = configuration


class _FakePeer:
    def __init__(self, store: list) -> None:
        self.conclusions = _FakeConclusionScope(store)
        self.messages: list = []
        self.representation_text = ""
        self.card: list | None = None
        self.chat_answer: object = ""
        self.chat_calls: list = []
        self.search_results: list | None = None
        self.search_calls: list = []

    def message(self, content: str, **kwargs):
        return SimpleNamespace(content=content, metadata=kwargs.get("metadata"), peer_id=kwargs.get("peer_id"))

    def context(self, **kwargs):
        return SimpleNamespace(representation=self.representation_text, peer_card=self.card)

    def search(self, query, filters=None, limit=10):
        self.search_calls.append({"query": query, "filters": filters, "limit": limit})
        return self.search_results or []

    def chat(self, query, **kwargs):
        self.chat_calls.append((query, kwargs))
        if isinstance(self.chat_answer, Exception):
            raise self.chat_answer
        return self.chat_answer


class _FakeHonchoClient:
    def __init__(self) -> None:
        self._peers: dict[str, _FakePeer] = {}
        self._sessions: dict[str, _FakeSession] = {}
        self.configuration = None
        self.dream_calls: list[dict] = []
        self.dream_error: object = None
        self._http = mock.MagicMock()

    def peer(self, peer_id: str) -> _FakePeer:
        return self._peers.setdefault(peer_id, _FakePeer([]))

    def session(self, session_id: str, **kwargs) -> _FakeSession:
        return self._sessions.setdefault(session_id, _FakeSession(session_id))

    def schedule_dream(self, observer: str, session=None, observed: str | None = None) -> None:
        self.dream_calls.append({"observer": observer, "observed": observed, "session": session})
        if isinstance(self.dream_error, Exception):
            raise self.dream_error

    def get_configuration(self):
        return None

    def set_configuration(self, configuration) -> None:
        self.configuration = configuration

    def _ensure_workspace(self) -> None:
        return None


def _scope_id(tenant, scope: str) -> UUID:
    if scope == "user":
        return make_user(tenant).id
    if scope == "workspace":
        return make_workspace(tenant).id
    artifact = Artifact.objects.create(
        tenant=tenant, workspace=make_workspace(tenant), artifact_type="Requirement"
    )
    return artifact.id


BACKEND_FIXTURES = {
    "pgvector": "pgvector",
    "honcho": "honcho",
    "qdrant": "qdrant",
}


def _missing_backend_fixtures() -> list[str]:
    return sorted(set(MEMORY_BACKEND_REGISTRY) - set(BACKEND_FIXTURES))


def test_every_registered_backend_has_capability_conformance_fixture():
    # Future backend must be added here (or to a shared conformance builder).
    assert _missing_backend_fixtures() == []


@pytest.fixture(params=sorted(BACKEND_FIXTURES))
def backend(request, monkeypatch):
    name = request.param
    monkeypatch.setenv("EMBEDDING_PROVIDER", "mock")
    if name == "honcho":
        monkeypatch.setenv("MEMORY_BACKEND", "honcho")
        monkeypatch.setenv("HONCHO_BASE_URL", "http://honcho.invalid")
        monkeypatch.setenv("HONCHO_EMBEDDING_BASE_URL", "http://embed.invalid/v1")
        monkeypatch.setenv("HONCHO_EMBEDDING_MODEL", "nomic-embed-text")
        head = SimpleNamespace(status_code=200)
        post = SimpleNamespace(status_code=200, json=lambda: {"data": [{"embedding": [0.1, 0.2]}]})
        monkeypatch.setattr("requests.head", lambda *args, **kwargs: head)
        monkeypatch.setattr("requests.post", lambda *args, **kwargs: post)
        instance = HonchoMemoryBackend()
        instance._client = _FakeHonchoClient()
        return instance
    if name == "qdrant":
        monkeypatch.setenv("MEMORY_BACKEND", "qdrant")
        monkeypatch.setenv("QDRANT_BASE_URL", "http://qdrant.invalid")
        instance = QdrantMemoryBackend()
        instance._client = FakeQdrantClient()
        instance._models_module = FakeQdrantModels
        return instance
    if name == "pgvector":
        monkeypatch.setenv("MEMORY_BACKEND", "pgvector")
        return get_memory_backend()
    raise AssertionError(f"no conformance fixture for registered backend {name!r}")


# ---------------------------------------------------------------------------
# Capability declaration <-> behavior conformance
# ---------------------------------------------------------------------------


@pytest.mark.django_db
class TestCapabilityDeclarationConformance:
    def test_capabilities_are_typed_and_scopes_valid(self, backend):
        caps = backend.capabilities
        assert isinstance(caps, MemoryCapabilities)
        assert set(caps.scopes) <= set(VALID_MEMORY_SCOPES)
        assert set(caps.scopes) == set(VALID_MEMORY_SCOPES)
        assert caps.max_query_chars > 0
        assert caps.max_ask_query_chars > 0
        assert backend.ask_available is caps.dialectic

    def test_registered_backend_name_matches_instance(self, backend):
        assert type(backend).__name__ in {cls.__name__ for cls in MEMORY_BACKEND_REGISTRY.values()}
        health = backend.health()
        assert health.backend in MEMORY_BACKEND_REGISTRY

    def test_query_source_supported_matches_capability(self, backend):
        assert backend.query_source_supported("facts") is True
        for source in ("derived", "all"):
            assert backend.query_source_supported(source) is bool(backend.capabilities.search_derived)
        # Unknown/non-declared source must not be treated as supported.
        assert backend.query_source_supported("bogus") is False

    def test_unsupported_query_source_returns_empty_not_facts(self, backend):
        if backend.capabilities.search_derived:
            pytest.skip("backend declares derived search; leak isolation is covered elsewhere")
        with active_tenant() as tenant:
            scope_id = _scope_id(tenant, "user")
            backend.write(tenant.id, "user", scope_id, "the answer is 42")
            for source in ("derived", "all"):
                assert backend.query(tenant.id, "user", scope_id, "answer", top_k=5, source=source) == []

    def test_dialectic_capability_matches_ask_behavior(self, backend):
        with active_tenant() as tenant:
            scope_id = _scope_id(tenant, "user")
            answer = backend.ask(tenant.id, "user", scope_id, "what is it?")
            assert isinstance(answer, MemoryAnswer)
            if backend.capabilities.dialectic:
                # Fake honcho returns a configured answer (empty string by default) and is not degraded.
                assert answer.degraded is False
                assert answer.backend == "honcho"
            else:
                assert answer.degraded is True
                assert answer.text == ""
                assert answer.detail  # explicit reason, not silent empty success

    def test_consolidation_capability_matches_behavior(self, backend):
        with active_tenant() as tenant:
            scope_id = _scope_id(tenant, "user")
            result = backend.consolidate(tenant.id, "user", scope_id)
            assert isinstance(result, ConsolidationResult)
            assert result.status in VALID_CONSOLIDATION_STATUSES
            if backend.capabilities.consolidation:
                assert result.status == "scheduled"
                assert isinstance(getattr(backend, "_client"), _FakeHonchoClient)
                assert backend._client.dream_calls  # real call attempted
                peer_id = backend._scope_peer_id(tenant.id, "user", scope_id)
                assert backend._client.dream_calls[-1]["observer"] == peer_id
                assert backend._client.dream_calls[-1]["observed"] == peer_id
            else:
                assert result.status == "unsupported"
                assert result.detail

    def test_consolidation_never_raises_on_unknown_scope(self, backend):
        with active_tenant() as tenant:
            result = backend.consolidate(tenant.id, "not-a-scope", uuid4())
            assert isinstance(result, ConsolidationResult)
            assert result.status in VALID_CONSOLIDATION_STATUSES
            if backend.capabilities.consolidation:
                assert result.status == "failed"
                assert result.detail and "unknown_scope" in result.detail
            else:
                assert result.status == "unsupported"

    def test_session_summaries_capability_matches_behavior(self, backend):
        if not backend.capabilities.summaries:
            assert backend.session_summaries(uuid4(), "s_probe") == []
            return
        # Honcho supports summaries: fake returns empty slots => clean empty list.
        if isinstance(backend, HonchoMemoryBackend):
            out = backend.session_summaries(uuid4(), "s_probe")
            assert isinstance(out, list)
            assert out == []

    def test_webhook_capability_matches_route(self, backend):
        route = backend.webhook_route()
        if backend.capabilities.webhooks:
            assert isinstance(route, str) and route
            # verify_webhook contract exists and is callable
            assert callable(backend.verify_webhook)
        else:
            assert route is None
            assert backend.verify_webhook(SimpleNamespace(headers={}, body=b"", META={})) is None

    def test_reconcile_external_default_contract(self, backend):
        # Every backend must return (orphans, scan_findings) tuple.
        orphans, findings = backend.reconcile_external([], None)
        assert isinstance(orphans, list)
        assert isinstance(findings, list)
        if not backend.capabilities.external_store:
            assert orphans == []
            assert findings == []


# ---------------------------------------------------------------------------
# Derivation / SLO / admin stats conformance
# ---------------------------------------------------------------------------


@pytest.mark.django_db
class TestDerivationSloConformance:
    def test_derivation_slo_shape_and_vocab(self, backend):
        slo = backend.derivation_slo(tenant_id=None)
        assert isinstance(slo, MemoryDerivationSLO)
        assert slo.derivation_status in VALID_DERIVATION_STATUSES
        assert slo.queue_status in VALID_QUEUE_SLO_STATUSES
        assert isinstance(slo.supported, bool)
        assert slo.supported is bool(backend.capabilities.derivation_slo)
        assert isinstance(slo.thresholds, dict)
        assert "queue_error_rate" in slo.thresholds
        assert "queue_depth" in slo.thresholds
        assert slo.thresholds["queue_error_rate"] == DEFAULT_SLO_QUEUE_ERROR_RATE_THRESHOLD
        assert slo.thresholds["queue_depth"] == DEFAULT_SLO_QUEUE_DEPTH_THRESHOLD
        assert isinstance(slo.breaches, dict)
        assert set(slo.breaches) == {"derivation_failed", "queue_error_rate", "queue_depth"}
        assert all(v is None or isinstance(v, bool) for v in slo.breaches.values())

    def test_unsupported_derivation_slo_is_explicit_not_fabricated(self, backend):
        if backend.capabilities.derivation_slo:
            pytest.skip("backend declares derivation SLO support")
        slo = backend.derivation_slo(tenant_id=None)
        assert slo.supported is False
        assert slo.source in ("unsupported", "capability")
        assert slo.queue_status == "unsupported"
        # No fabricated queue counters for an unsupported surface.
        for name in ("queue_error_rate", "queue_depth", "queue_processed", "queue_errored", "queue_pending", "queue_in_progress", "queue_total", "queue_completed"):
            assert getattr(slo, name) is None

    def test_honcho_scope_less_slo_is_capability_snapshot(self, backend):
        if not isinstance(backend, HonchoMemoryBackend):
            pytest.skip("honcho-specific capability snapshot")
        slo = backend.derivation_slo(tenant_id=None)
        assert slo.supported is True
        assert slo.source == "capability"
        assert slo.queue_status == "unknown"
        assert slo.detail


@pytest.mark.django_db
class TestAdminStatsConformance:
    def test_scope_stats_contract(self, backend):
        with active_tenant() as tenant:
            scope_id = _scope_id(tenant, "user")
            backend.write(tenant.id, "user", scope_id, "stats fact")
            stats = backend.scope_stats(tenant.id, "user", scope_id)
            if not backend.capabilities.admin_stats:
                assert stats is None
                return
            assert isinstance(stats, MemoryScopeStats)
            assert stats.scope == "user"
            assert stats.scope_id == scope_id
            assert stats.source in VALID_STATS_SOURCES
            # count must match the canonical count() contract.
            assert stats.count == backend.count(tenant.id, "user", scope_id) == 1
            assert isinstance(stats.degraded, bool)

    def test_scope_stats_empty_scope_is_not_fabricated(self, backend):
        if not backend.capabilities.admin_stats:
            pytest.skip("backend has no admin stats surface")
        with active_tenant() as tenant:
            scope_id = _scope_id(tenant, "user")
            stats = backend.scope_stats(tenant.id, "user", scope_id)
            assert isinstance(stats, MemoryScopeStats)
            assert stats.count == 0
            assert stats.count == backend.count(tenant.id, "user", scope_id)

    def test_list_scope_owners_includes_written_owner(self, backend):
        with active_tenant() as tenant:
            scope_id = _scope_id(tenant, "user")
            backend.write(tenant.id, "user", scope_id, "owner fact")
            owners = backend.list_scope_owners(tenant.id, "user")
            if not backend.capabilities.admin_stats:
                assert owners == []
                return
            assert isinstance(owners, list)
            assert scope_id in owners
            assert len(owners) == len(set(owners))

    def test_admin_read_source_vocab(self, backend):
        assert backend.admin_read_source in ("store", "mirror")


# ---------------------------------------------------------------------------
# Score / distance / relevance contract (unit-level, no DB)
# ---------------------------------------------------------------------------


class TestScoreContract:
    def test_score_from_distance_maps_to_unit_interval(self):
        assert _score_from_distance(0.0) == 1.0
        assert _score_from_distance(1.0) == 0.0
        assert _score_from_distance(0.25) == pytest.approx(0.75)

    def test_score_from_distance_clamps_outliers(self):
        assert _score_from_distance(-0.2) == 1.0
        assert _score_from_distance(1.7) == 0.0

    def test_score_from_distance_none_stays_none(self):
        assert _score_from_distance(None) is None

    def test_score_from_distance_invalid_returns_none(self):
        assert _score_from_distance("bad") is None  # type: ignore[arg-type]

    def test_memory_entry_ref_score_field_defaults_none(self):
        ref = MemoryEntryRef(entry_id=uuid4(), content="x")
        assert ref.score is None
        assert ref.distance is None

    def test_query_results_have_bounded_score_when_present(self):
        # Pure contract: any score surfaced by a backend must be in [0,1] or None.
        ref = MemoryEntryRef(entry_id=uuid4(), content="x", distance=0.1, score=_score_from_distance(0.1))
        assert ref.score is not None
        assert 0.0 <= ref.score <= 1.0
        assert ref.score == pytest.approx(0.9)
