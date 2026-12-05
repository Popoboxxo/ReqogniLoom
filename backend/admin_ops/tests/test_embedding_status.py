"""Health aggregation for embedding dimensions (GitHub #2210).

Covers the two halves of the fix:

* ``admin_ops.embedding_status.collect_embedding_status`` — provider width vs.
  configured width vs. the *actual* pgvector column widths, plus the
  NULL-embedding backlog.
* the ``memory_embedding`` row: a healthy provider whose output the storage
  cannot hold must read ``down``, not ``ok`` (the QS deployment's exact bug).
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from admin_ops import embedding_status
from admin_ops.embedding_status import (
    STATE_CONFIG_MISMATCH,
    STATE_DIMENSION_MISMATCH,
    STATE_PROVIDER_UNAVAILABLE,
    collect_embedding_status,
)
from admin_ops.health_rest import (
    STATUS_DEGRADED,
    STATUS_DOWN,
    STATUS_OK,
    _check_embedding_state,
    _check_memory_embedding,
)
from persistence.embedding_dimensions import EMBEDDING_VECTOR_DIMENSIONS
from persistence.models import Requirement
from persistence.tests.factories import (
    active_tenant,
    make_requirement,
    make_workspace,
)

_ALL_COLUMNS = {
    "Requirement.embedding",
    "TraceLink.embedding",
    "Icd.embedding",
    "MemoryEntry.embedding",
}


def _provider(name: str, dimensions: int, model: str = "m") -> dict:
    return {
        "name": name,
        "model": model,
        "dimensions": dimensions,
        "available": None,
    }


@pytest.mark.django_db
class TestEmbeddingStatusAggregation:
    def test_provider_wider_than_configuration_is_not_ok(self, monkeypatch):
        """The #2210 root cause: a healthy 768-dim provider next to vector(384).

        The columns match the *configured* 384, so the configuration — not the
        migration — is what is out of date; aligning to 384 would be wrong.
        Either way the state must not read as healthy.
        """
        monkeypatch.setattr(
            embedding_status,
            "resolve_provider",
            lambda: _provider("ollama", 768, "nomic-embed-text"),
        )

        with active_tenant():
            status = collect_embedding_status(scoped_counts=True)

        assert status["status"] == "down"
        assert status["state"] == STATE_CONFIG_MISMATCH
        assert status["provider_dimensions"] == 768
        assert status["configured_dimensions"] == EMBEDDING_VECTOR_DIMENSIONS
        assert "768" in status["detail"] and "384" in status["detail"]
        for column in status["columns"]:
            assert column["db_dimensions"] == EMBEDDING_VECTOR_DIMENSIONS
            assert column["matches_configured"] is True
            assert column["matches_provider"] is False

    def test_column_drift_is_reported_per_column(self, monkeypatch):
        """Provider and configuration agree, but the physical column does not:
        this is the "align the columns" case."""
        monkeypatch.setattr(
            embedding_status,
            "resolve_provider",
            lambda: _provider("mock", EMBEDDING_VECTOR_DIMENSIONS),
        )
        fake_physical = [
            {
                "label": label,
                "table": "t",
                "column": "embedding",
                "db_type": "vector(768)",
                "db_dimensions": 768,
                "declared_dimensions": EMBEDDING_VECTOR_DIMENSIONS,
            }
            for label in sorted(_ALL_COLUMNS)
        ]
        monkeypatch.setattr(
            embedding_status, "db_column_dimensions", lambda: fake_physical
        )
        monkeypatch.setattr(
            embedding_status,
            "embedding_columns",
            lambda: [SimpleNamespace(label=entry["label"]) for entry in fake_physical],
        )
        monkeypatch.setattr(
            embedding_status,
            "_column_rows",
            lambda column, scoped: {
                "rows_total": 0,
                "rows_embedded": 0,
                "rows_null": 0,
            },
        )

        with active_tenant():
            status = collect_embedding_status(scoped_counts=True)

        assert status["status"] == "down"
        assert status["state"] == STATE_DIMENSION_MISMATCH
        assert set(status["mismatched_columns"]) == _ALL_COLUMNS

    def test_matching_provider_is_ok(self, monkeypatch):
        monkeypatch.setattr(
            embedding_status,
            "resolve_provider",
            lambda: _provider("mock", EMBEDDING_VECTOR_DIMENSIONS),
        )

        with active_tenant():
            status = collect_embedding_status(scoped_counts=True)

        assert status["status"] == "ok"
        assert status["state"] == "ok"
        assert status["mismatched_columns"] == []

    def test_unavailable_provider_is_degraded_not_green(self, monkeypatch):
        monkeypatch.setattr(
            embedding_status,
            "resolve_provider",
            lambda: _provider("ollama", EMBEDDING_VECTOR_DIMENSIONS),
        )

        with active_tenant():
            status = collect_embedding_status(
                scoped_counts=True,
                provider_probe=(False, None, "connection refused"),
            )

        assert status["status"] == "degraded"
        assert status["state"] == STATE_PROVIDER_UNAVAILABLE
        assert "connection refused" in status["detail"]

    def test_counts_null_embedding_rows(self, monkeypatch):
        """The backlog is what the re-embed action fills; it must be counted."""
        monkeypatch.setattr(
            embedding_status,
            "resolve_provider",
            lambda: _provider("mock", EMBEDDING_VECTOR_DIMENSIONS),
        )
        with active_tenant() as tenant:
            workspace = make_workspace(tenant)
            embedded = make_requirement(workspace, title="embedded")
            make_requirement(workspace, title="missing")
            make_requirement(workspace, title="missing too")
            embedded.embedding = [0.1] * EMBEDDING_VECTOR_DIMENSIONS
            embedded.save(update_fields=["embedding"])

            status = collect_embedding_status(scoped_counts=True)
            total = Requirement.objects.count()

        requirement_column = next(
            c for c in status["columns"] if c["label"] == "Requirement.embedding"
        )
        assert total == 3
        assert requirement_column["rows_total"] == 3
        assert requirement_column["rows_embedded"] == 1
        assert requirement_column["rows_null"] == 2
        assert status["rows_total"] >= 3
        assert status["rows_null"] >= 2

    def test_never_raises_when_counts_are_unavailable(self, monkeypatch):
        monkeypatch.setattr(
            embedding_status,
            "resolve_provider",
            lambda: _provider("mock", EMBEDDING_VECTOR_DIMENSIONS),
        )
        monkeypatch.setattr(
            embedding_status,
            "_column_rows",
            lambda column, scoped: {
                "rows_total": None,
                "rows_embedded": None,
                "rows_null": None,
            },
        )

        # No tenant context: the manager would raise; counts must degrade.
        status = collect_embedding_status(scoped_counts=True)

        assert status["rows_total"] is None
        assert status["status"] == "ok"


@pytest.mark.django_db
class TestMemoryEmbeddingDriftRow:
    def test_provider_ok_but_columns_too_narrow_reads_down(self, monkeypatch):
        """Regression for #2210: this row used to stay ``ok`` during drift."""
        from llm_adapter.embedding_service import MockEmbeddingProvider

        monkeypatch.setenv("EMBEDDING_PROVIDER", "mock")
        # The provider now emits 768-dim vectors while the migrated columns
        # are still vector(384) — the QS deployment's state.
        monkeypatch.setattr(
            MockEmbeddingProvider, "dimensions", EMBEDDING_VECTOR_DIMENSIONS * 2
        )

        with active_tenant():
            result = _check_memory_embedding()

        assert result["status"] == STATUS_DOWN
        assert "have a different width" in result["detail"]
        assert "Requirement.embedding" in result["drift"]
        assert result["provider_dimensions"] == EMBEDDING_VECTOR_DIMENSIONS * 2

    def test_matching_provider_reads_ok(self, monkeypatch):
        monkeypatch.setenv("EMBEDDING_PROVIDER", "mock")
        from llm_adapter.embedding_service import MockEmbeddingProvider

        monkeypatch.setattr(
            MockEmbeddingProvider, "dimensions", EMBEDDING_VECTOR_DIMENSIONS
        )

        with active_tenant():
            result = _check_memory_embedding()

        assert result["status"] == STATUS_OK
        assert "matches every embedding column" in result["detail"]


@pytest.mark.django_db
class TestEmbeddingStateHealthRow:
    def test_component_shape_and_mismatch_state(self, monkeypatch):
        monkeypatch.setattr(
            embedding_status,
            "resolve_provider",
            lambda: _provider("ollama", 768, "nomic-embed-text"),
        )

        with active_tenant():
            component = _check_embedding_state()

        assert component["name"] == "embedding_state"
        assert component["status"] == STATUS_DOWN
        assert component["state"] == STATE_CONFIG_MISMATCH
        assert component["provider"]["name"] == "ollama"
        assert component["provider_dimensions"] == 768
        assert component["configured_dimensions"] == EMBEDDING_VECTOR_DIMENSIONS
        assert component["mismatched_columns"] == []
        assert all(
            column["matches_provider"] is False for column in component["columns"]
        )
        assert component["counts_scope"] == "tenant"
        for column in component["columns"]:
            assert {
                "label",
                "db_type",
                "db_dimensions",
                "rows_total",
                "rows_embedded",
                "rows_null",
            } <= set(column)

    def test_component_degrades_when_provider_unresolvable(self, monkeypatch):
        monkeypatch.setattr(
            embedding_status,
            "resolve_provider",
            lambda: {
                "name": None,
                "model": None,
                "dimensions": None,
                "available": False,
                "error": "unknown provider",
            },
        )
        with active_tenant():
            component = _check_embedding_state()
        assert component["status"] == STATUS_DEGRADED
        assert component["state"] == STATE_PROVIDER_UNAVAILABLE

    def test_component_reuses_the_sibling_provider_probe(self, monkeypatch):
        """An unreachable provider must degrade this row too, without a second
        network call — the health view feeds it ``_check_memory_embedding``'s
        result."""
        monkeypatch.setattr(
            embedding_status,
            "resolve_provider",
            lambda: _provider("ollama", EMBEDDING_VECTOR_DIMENSIONS),
        )
        with active_tenant():
            component = _check_embedding_state(
                {
                    "provider_available": False,
                    "provider_dimensions": None,
                    "detail": "connection refused",
                }
            )
        assert component["status"] == STATUS_DEGRADED
        assert component["state"] == STATE_PROVIDER_UNAVAILABLE
        assert "connection refused" in component["detail"]

    def test_never_raises(self, monkeypatch):
        def _boom(**kwargs):  # noqa: ANN001
            raise RuntimeError("catalog gone")

        monkeypatch.setattr(embedding_status, "collect_embedding_status", _boom)
        component = _check_embedding_state()
        assert component["status"] == "unknown"
        assert "catalog gone" in component["detail"]
