"""#2152 — ``embed_rows`` must hand a whole DB chunk to the provider at once.

The operator-visible symptom was one ``Batches: 1/1`` line per row: sentence-
transformers ran a 1-item DataLoader because ``embed_rows`` called
``generate_embedding_with_model`` inside a ``for row in rows:`` loop, and
``--batch-size`` only chunked the *ids*. These tests count provider calls, so a
regression back to the per-row shape fails here instead of showing up as a
saturated container in production.

Correctness is pinned alongside the call count: the vector written for a row is
exactly the vector a single-text call produces for that row's text, the
provenance id is still stamped, and one bad row still cannot strand the rest of
the chunk. No real model is involved — the provider is a stub.
"""
from __future__ import annotations

import hashlib
import random
from io import StringIO
from typing import ClassVar

import pytest
from django.core.management import call_command

from application.embedding_backfill import embed_rows
from application.management.commands.backfill_embeddings import _PROBE_TEXT
from llm_adapter import embedding_service as es
from llm_adapter.embedding_service import get_embedding_text
from persistence.embedding_dimensions import EMBEDDING_VECTOR_DIMENSIONS
from persistence.tests.factories import active_tenant, make_requirement, make_workspace

_STUB_KEY = "backfill-stub-2152"


def _vector_for(text: str) -> list[float]:
    """Deterministic per-text vector, identical to the stub provider's output."""
    seed = int(hashlib.sha256(text.encode("utf-8")).hexdigest(), 16) % (2**32)
    rng = random.Random(seed)
    return [rng.uniform(-1.0, 1.0) for _ in range(EMBEDDING_VECTOR_DIMENSIONS)]


class _RecordingProvider(es.EmbeddingProvider):
    """Batch-capable stub recording every provider call it receives."""

    dimensions = EMBEDDING_VECTOR_DIMENSIONS
    _DEFAULT_MODEL = "recording"

    batch_calls: ClassVar[list[list[str]]] = []
    single_calls: ClassVar[list[str]] = []
    #: Texts this stub refuses one-by-one (per-row isolation tests).
    poisoned: ClassVar[set[str]] = set()

    def __init__(self, config: es.EmbeddingProviderConfig) -> None:
        self._config = config

    def embed(self, text: str) -> list[float] | None:
        if not text or not text.strip():
            return None
        type(self).single_calls.append(text)
        if text in type(self).poisoned:
            raise RuntimeError("this text cannot be embedded")
        return _vector_for(text)

    def embed_batch(self, texts) -> list[list[float] | None]:
        type(self).batch_calls.append(list(texts))
        return [
            None if not text or not text.strip() else _vector_for(text)
            for text in texts
        ]


@pytest.fixture(autouse=True)
def _stub_provider(monkeypatch):
    """Use the recording stub and bypass the DB-backed settings override."""
    es.clear_embedding_cache()
    monkeypatch.setitem(es.EMBEDDING_PROVIDER_REGISTRY, _STUB_KEY, _RecordingProvider)
    monkeypatch.setattr(_RecordingProvider, "batch_calls", [])
    monkeypatch.setattr(_RecordingProvider, "single_calls", [])
    monkeypatch.setattr(_RecordingProvider, "poisoned", set())
    monkeypatch.setattr(
        es,
        "_read_config",
        lambda: es.EmbeddingProviderConfig(provider_name=_STUB_KEY),
    )
    yield
    es.clear_embedding_cache()


def _seed_requirements(workspace, count: int) -> list:
    return [
        make_requirement(workspace, title=f"Batched requirement {index}")
        for index in range(count)
    ]


@pytest.mark.django_db
class TestEmbedRowsBatchesTheChunk:
    def test_one_provider_batch_call_per_db_chunk(self):
        """5 rows with ``--batch-size 2`` == 3 provider calls, not 5."""
        with active_tenant() as tenant:
            workspace = make_workspace(tenant)
            _seed_requirements(workspace, 5)

            out = StringIO()
            call_command(
                "backfill_embeddings",
                tenant=str(tenant.id),
                model="requirement",
                batch_size=2,
                stdout=out,
            )

        # The command's up-front dimension probe is itself a batch of one; the
        # chunk calls are what must match `--batch-size`.
        chunk_calls = [
            chunk for chunk in _RecordingProvider.batch_calls if chunk != [_PROBE_TEXT]
        ]
        assert [len(chunk) for chunk in chunk_calls] == [2, 2, 1]
        assert (
            _RecordingProvider.single_calls == []
        ), "no row may be embedded through the per-row entry point"
        assert "embedded=5" in out.getvalue()

    def test_embed_rows_issues_exactly_one_batch_call(self):
        with active_tenant() as tenant:
            workspace = make_workspace(tenant)
            requirements = _seed_requirements(workspace, 3)

            written = embed_rows("requirement", [row.id for row in requirements])

        assert written == 3
        assert len(_RecordingProvider.batch_calls) == 1
        assert _RecordingProvider.single_calls == []

    def test_batched_vectors_equal_the_single_text_vectors(self):
        """Same vectors as N single-text calls — batching is not a new model."""
        with active_tenant() as tenant:
            workspace = make_workspace(tenant)
            requirements = _seed_requirements(workspace, 4)

            embed_rows("requirement", [row.id for row in requirements])
            expected = {}
            for row in requirements:
                row.refresh_from_db()
                expected[row.id] = _vector_for(get_embedding_text(row))

        stored = {}
        for row in requirements:
            assert row.embedding is not None
            stored[row.id] = [float(value) for value in row.embedding]

        for row_id, vector in expected.items():
            assert stored[row_id] == pytest.approx(vector), (
                "the batched vector must equal the single-text vector for the "
                "same row text (#2152)"
            )
        assert len({tuple(vector) for vector in stored.values()}) == len(stored), (
            "each row must keep its own vector — a positional mix-up would "
            "still produce valid-looking vectors"
        )

    def test_provenance_id_is_still_stamped(self):
        with active_tenant() as tenant:
            workspace = make_workspace(tenant)
            requirement = make_requirement(workspace, title="Provenance requirement")

            embed_rows("requirement", [requirement.id])
            requirement.refresh_from_db()

        assert requirement.embedding_model == (
            f"{_STUB_KEY}:recording:{EMBEDDING_VECTOR_DIMENSIONS}"
        )

    def test_only_rows_without_a_vector_are_selected_by_the_command(self):
        """The idempotent ``embedding IS NULL`` filter is untouched."""
        with active_tenant() as tenant:
            workspace = make_workspace(tenant)
            requirement = make_requirement(workspace, title="Already embedded")
            requirement.embedding = [0.5] * EMBEDDING_VECTOR_DIMENSIONS
            requirement.save(update_fields=["embedding"])

            call_command(
                "backfill_embeddings",
                tenant=str(tenant.id),
                model="requirement",
                stdout=StringIO(),
            )
            requirement.refresh_from_db()

        assert _RecordingProvider.batch_calls == [[_PROBE_TEXT]], (
            "nothing pending: the dimension probe is the only provider call"
        )
        assert all(
            abs(float(value) - 0.5) < 1e-6 for value in requirement.embedding
        ), "the existing vector is untouched"


@pytest.mark.django_db
class TestPerRowIsolationSurvivesBatching:
    def test_a_failed_batch_falls_back_to_per_row_and_keeps_the_good_rows(self, monkeypatch):
        """One unembeddable row must not strand the rest of the chunk."""

        def _boom(self, texts):
            raise RuntimeError("batch encoder exploded")

        monkeypatch.setattr(_RecordingProvider, "embed_batch", _boom)

        with active_tenant() as tenant:
            workspace = make_workspace(tenant)
            requirements = _seed_requirements(workspace, 3)
            poisoned_text = get_embedding_text(requirements[1])
            monkeypatch.setattr(
                _RecordingProvider, "poisoned", {poisoned_text}
            )

            totals = {"embedded": 0, "skipped_empty": 0, "failed": 0}
            written = embed_rows(
                "requirement", [row.id for row in requirements], totals=totals
            )

            for row in requirements:
                row.refresh_from_db()

        assert written == 2
        assert totals["failed"] == 1
        assert requirements[0].embedding is not None
        assert requirements[1].embedding is None, "the poisoned row is skipped"
        assert requirements[2].embedding is not None
        assert len(_RecordingProvider.single_calls) == 3, (
            "the fallback retries each text individually"
        )

    def test_empty_texts_are_counted_and_never_written(self):
        with active_tenant() as tenant:
            workspace = make_workspace(tenant)
            requirement = make_requirement(workspace, title="   ")

            totals = {"embedded": 0, "skipped_empty": 0, "failed": 0}
            written = embed_rows("requirement", [requirement.id], totals=totals)
            requirement.refresh_from_db()

        assert written == 0
        assert totals["skipped_empty"] == 1
        assert requirement.embedding is None
        assert _RecordingProvider.batch_calls == []
