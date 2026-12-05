import pytest

from memory.backends import MemoryAnswer, PgvectorMemoryBackend, get_memory_backend
from memory.honcho_backend import HonchoMemoryBackend
from memory.models import MemoryEntry
from persistence.tests.factories import active_tenant, make_user, make_workspace


@pytest.mark.django_db
class TestPgvectorMemoryBackend:
    def test_upsert_and_query_workspace_scope(self, monkeypatch):
        monkeypatch.setenv("EMBEDDING_PROVIDER", "mock")
        monkeypatch.setenv("MEMORY_BACKEND", "pgvector")
        backend = get_memory_backend()
        with active_tenant() as tenant:
            ws = make_workspace(tenant)
            backend.upsert(tenant.id, "workspace", ws.id, "Team prefers REST over MCP.")
            results = backend.query(tenant.id, "workspace", ws.id, "What does the team prefer?", top_k=5)
            assert len(results) == 1
            assert results[0].content == "Team prefers REST over MCP."

    def test_query_reports_a_relevance_score(self, monkeypatch):
        """#2261: every hit carries a real score, not ``None``."""
        from memory.backends import PgvectorMemoryBackend
        from persistence.embedding_dimensions import EMBEDDING_VECTOR_DIMENSIONS

        dims = EMBEDDING_VECTOR_DIMENSIONS
        query_vector = [1.0, 0.0] + [0.0] * (dims - 2)
        orthogonal = [0.0, 1.0] + [0.0] * (dims - 2)
        monkeypatch.setattr("memory.backends.generate_embedding", lambda text: query_vector)

        with active_tenant() as tenant:
            ws = make_workspace(tenant)
            backend = PgvectorMemoryBackend()
            near = MemoryEntry.objects.create(
                tenant_id=tenant.id,
                scope="workspace",
                workspace_id=ws.id,
                content="near",
                embedding=query_vector,
            )
            far = MemoryEntry.objects.create(
                tenant_id=tenant.id,
                scope="workspace",
                workspace_id=ws.id,
                content="far",
                embedding=orthogonal,
            )

            refs = backend.query(tenant.id, "workspace", ws.id, "q", top_k=5)

        by_id = {ref.entry_id: ref for ref in refs}
        assert by_id[near.id].score == pytest.approx(1.0)
        assert by_id[far.id].score == pytest.approx(0.0, abs=1e-6)

    def test_query_is_scoped_to_workspace(self, monkeypatch):
        monkeypatch.setenv("EMBEDDING_PROVIDER", "mock")
        backend = get_memory_backend()
        with active_tenant() as tenant:
            ws_a = make_workspace(tenant)
            ws_b = make_workspace(tenant)
            backend.upsert(tenant.id, "workspace", ws_a.id, "Fact about workspace A.")
            backend.upsert(tenant.id, "workspace", ws_b.id, "Fact about workspace B.")
            results = backend.query(tenant.id, "workspace", ws_a.id, "fact", top_k=10)
            assert all("A" in r.content for r in results)

    def test_upsert_and_query_user_scope(self, monkeypatch):
        monkeypatch.setenv("EMBEDDING_PROVIDER", "mock")
        backend = get_memory_backend()
        with active_tenant() as tenant:
            user = make_user(tenant)
            backend.upsert(tenant.id, "user", user.id, "Prefers concise reviews.")
            results = backend.query(tenant.id, "user", user.id, "review style", top_k=5)
            assert len(results) == 1

    def test_digest_omits_raw_uuids(self, monkeypatch):
        """#2261: the pgvector digest obeys the same no-raw-UUID rule."""
        monkeypatch.setenv("EMBEDDING_PROVIDER", "mock")
        backend = get_memory_backend()
        with active_tenant() as tenant:
            ws = make_workspace(tenant, name="Systems Engineering")
            MemoryEntry.objects.create(
                tenant_id=tenant.id,
                scope="workspace",
                workspace_id=ws.id,
                content=f"Scope {ws.id} owns the traceability matrix.",
            )

            digest = backend.digest(tenant.id, "workspace", ws.id)

        assert str(ws.id) not in digest.text
        assert "Systems Engineering" in digest.text

    def test_forget_removes_entry(self, monkeypatch):
        monkeypatch.setenv("EMBEDDING_PROVIDER", "mock")
        backend = get_memory_backend()
        with active_tenant() as tenant:
            ws = make_workspace(tenant)
            ref = backend.upsert(tenant.id, "workspace", ws.id, "Temporary fact.")
            backend.forget(tenant.id, ref.entry_id)
            assert backend.query(tenant.id, "workspace", ws.id, "temporary", top_k=5) == []

    def test_list_recent_returns_chronological_without_similarity(self, monkeypatch):
        monkeypatch.setenv("EMBEDDING_PROVIDER", "mock")
        backend = get_memory_backend()
        with active_tenant() as tenant:
            ws = make_workspace(tenant)
            backend.upsert(tenant.id, "workspace", ws.id, "First fact.")
            backend.upsert(tenant.id, "workspace", ws.id, "Second fact.")
            results = backend.list_recent(tenant.id, "workspace", ws.id, limit=10)
            assert [r.content for r in results] == ["Second fact.", "First fact."]

    def test_ask_degrades_without_a_dialectic_engine(self, monkeypatch):
        """REQ-192: pgvector has no generative surface, so ``ask`` degrades
        (``degraded=True``) instead of pretending an empty answer is real."""
        monkeypatch.setenv("EMBEDDING_PROVIDER", "mock")
        backend = get_memory_backend()
        with active_tenant() as tenant:
            ws = make_workspace(tenant)
            backend.upsert(tenant.id, "workspace", ws.id, "Team prefers REST.")
            answer = backend.ask(tenant.id, "workspace", ws.id, "What does the team prefer?")

            assert isinstance(answer, MemoryAnswer)
            assert answer.backend == "pgvector"
            assert answer.degraded is True
            assert answer.text == ""


@pytest.mark.django_db
class TestPgvectorMemoryBackendHealthCheck:
    def test_health_check_ok_when_table_reachable(self):
        backend = PgvectorMemoryBackend()
        ok, detail = backend.health_check()
        assert ok is True
        assert "reachable" in detail.lower() or "ok" in detail.lower()


class TestGetMemoryBackendDbOverride:
    @pytest.mark.django_db
    def test_db_override_wins_over_env(self, monkeypatch):
        from memory.models import SystemMemorySettings

        monkeypatch.setenv("MEMORY_BACKEND", "pgvector")
        SystemMemorySettings.objects.create(memory_backend="honcho")
        assert isinstance(get_memory_backend(), HonchoMemoryBackend)
