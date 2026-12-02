"""#2152 — batched embedding generation and the native math-thread cap.

Two regressions are pinned here:

1. **Batching.** ``backfill_embeddings`` used to call the provider once per row,
   which sentence-transformers answered with a 1-item DataLoader (one
   ``Batches: 1/1`` line per row). ``--batch-size`` only ever chunked ids, never
   inference. The provider API now has a batch entry point and the single-text
   wrapper is a thin facade over it.

2. **Thread cap.** torch/OpenMP/MKL default to one thread per HOST core, which
   inside a container is blind to the cgroup budget (measured: 256 threads,
   ~1997 % of a 2005 % budget, ``/health/`` timing out). ``EMBEDDING_TORCH_THREADS``
   is clamped and applied at provider initialisation; torch stays optional.

No real model is downloaded: every provider here is a stub, and the
sentence-transformers tests install a fake ``sentence_transformers`` module.
"""
from __future__ import annotations

import hashlib
import random
import subprocess
import sys
import types
from pathlib import Path
from typing import ClassVar

import pytest

from llm_adapter import embedding_service as es
from persistence.embedding_dimensions import EMBEDDING_VECTOR_DIMENSIONS


def _vector_for(text: str) -> list[float]:
    """Deterministic per-text vector (same shape as the mock provider)."""
    seed = int(hashlib.sha256(text.encode("utf-8")).hexdigest(), 16) % (2**32)
    rng = random.Random(seed)
    return [rng.uniform(-1.0, 1.0) for _ in range(EMBEDDING_VECTOR_DIMENSIONS)]


class _StubProvider(es.EmbeddingProvider):
    """Batch-capable stub that records the calls it receives.

    ``embed_batch`` is overridden on purpose: the base implementation loops over
    ``embed``, which is exactly the shape a *non*-batch provider has, and the
    point of the call-count tests is that a chunk reaches the provider once.
    """

    dimensions = EMBEDDING_VECTOR_DIMENSIONS
    _DEFAULT_MODEL = "stub"

    batch_calls: ClassVar[list[list[str]]] = []
    single_calls: ClassVar[list[str]] = []

    def __init__(self, config: es.EmbeddingProviderConfig) -> None:
        self._config = config

    def embed(self, text: str) -> list[float] | None:
        if not text or not text.strip():
            return None
        type(self).single_calls.append(text)
        return _vector_for(text)

    def embed_batch(self, texts) -> list[list[float] | None]:
        type(self).batch_calls.append(list(texts))
        return [_vector_for(text) if text and text.strip() else None for text in texts]


class _LoopOnlyProvider(es.EmbeddingProvider):
    """A provider that cannot batch: it only implements ``embed``."""

    dimensions = EMBEDDING_VECTOR_DIMENSIONS
    _DEFAULT_MODEL = "loop-only"

    def __init__(self, config: es.EmbeddingProviderConfig) -> None:
        self._config = config

    def embed(self, text: str) -> list[float] | None:
        if not text or not text.strip():
            return None
        return _vector_for(text)


_STUB_KEY = "stub-2152"
_LOOP_KEY = "loop-only-2152"


@pytest.fixture(autouse=True)
def _clean_state(monkeypatch):
    """Register the stubs, pin the config, and isolate the embedding cache."""
    es.clear_embedding_cache()
    monkeypatch.setitem(es.EMBEDDING_PROVIDER_REGISTRY, _STUB_KEY, _StubProvider)
    monkeypatch.setitem(es.EMBEDDING_PROVIDER_REGISTRY, _LOOP_KEY, _LoopOnlyProvider)
    monkeypatch.setattr(_StubProvider, "batch_calls", [])
    monkeypatch.setattr(_StubProvider, "single_calls", [])
    # Bypass the DB-backed settings override: the tests name the stub provider
    # themselves, so no SystemMemorySettings row may interject.
    monkeypatch.setattr(
        es,
        "_read_config",
        lambda: es.EmbeddingProviderConfig(provider_name=_STUB_KEY),
    )
    yield
    es.clear_embedding_cache()


class TestGenerateEmbeddingsContract:
    def test_empty_input_returns_empty_list_without_touching_the_provider(self):
        assert es.generate_embeddings([]) == []
        assert _StubProvider.batch_calls == []
        assert _StubProvider.single_calls == []

    def test_one_vector_per_input_in_input_order(self):
        texts = ["first", "second", "third"]

        vectors = es.generate_embeddings(texts)

        assert len(vectors) == 3
        assert vectors == [_vector_for(text) for text in texts]
        assert _StubProvider.batch_calls == [texts], "one call for the whole chunk"
        assert _StubProvider.single_calls == [], (
            "a batch-capable provider must not be driven one text at a time"
        )

    def test_blank_texts_are_none_and_never_sent_to_the_model(self):
        vectors = es.generate_embeddings(["good", "   ", ""])

        assert vectors[0] is not None
        assert vectors[1] is None
        assert vectors[2] is None
        assert _StubProvider.batch_calls == [["good"]]

    def test_a_provider_without_batch_support_still_works_through_the_wrapper(self):
        """The interface is additive: ollama/openai keep working unchanged."""
        assert (
            _LoopOnlyProvider.embed_batch is es.EmbeddingProvider.embed_batch
        ), "precondition: this provider only implements the single-text method"
        provider = _LoopOnlyProvider(es.EmbeddingProviderConfig(provider_name=_LOOP_KEY))

        texts = ["alpha", "beta"]
        batched = provider.embed_batch(texts)

        assert batched == [provider.embed("alpha"), provider.embed("beta")]

    def test_single_text_wrapper_is_the_same_code_path_as_the_batch_of_one(self):
        text = "same text, two entry points"

        single = es.generate_embedding(text)
        es.clear_embedding_cache()
        batch = es.generate_embeddings([text])[0]

        assert single == batch

    def test_generate_embedding_with_model_is_a_thin_wrapper(self):
        text = "provenance stays attached"

        vector, model_id = es.generate_embedding_with_model(text)

        assert vector == _vector_for(text)
        assert model_id == f"{_STUB_KEY}:stub:{EMBEDDING_VECTOR_DIMENSIONS}"

    def test_generate_embedding_with_model_returns_none_for_blank_text(self):
        vector, model_id = es.generate_embedding_with_model("   ")

        assert vector is None
        assert model_id == f"{_STUB_KEY}:stub:{EMBEDDING_VECTOR_DIMENSIONS}"

    def test_batch_failure_falls_back_to_per_text_calls(self, monkeypatch):
        """Isolation: one unembeddable text must not strand the rest."""

        def _boom(self, texts):
            raise RuntimeError("batch encoder exploded")

        monkeypatch.setattr(_StubProvider, "embed_batch", _boom)

        vectors = es.generate_embeddings(["one", "two"])

        assert vectors == [_vector_for("one"), _vector_for("two")]
        assert _StubProvider.single_calls == ["one", "two"]


class TestSentenceTransformersBatch:
    """``model.encode`` must receive the WHOLE chunk in ONE call (#2152)."""

    @staticmethod
    def _install_fake_sentence_transformers(monkeypatch, calls: list[dict]):
        import sys as _sys

        module = types.ModuleType("sentence_transformers")

        class _Encoded(list):
            def tolist(self):
                return [list(row) for row in self]

        class _FakeModel:
            def encode(self, sentences, **kwargs):
                calls.append({"sentences": sentences, **kwargs})
                assert isinstance(sentences, list), (
                    "a list input is what makes sentence-transformers batch; a "
                    "bare string produces the 1-item DataLoader of #2152"
                )
                return _Encoded([[0.1] * 384 for _ in sentences])

        class _FakeSentenceTransformer:
            def __init__(self, model_name):
                self.model_name = model_name

            def encode(self, sentences, **kwargs):
                return _FakeModel().encode(sentences, **kwargs)

        module.SentenceTransformer = _FakeSentenceTransformer
        monkeypatch.setitem(_sys.modules, "sentence_transformers", module)

    def _provider(self, monkeypatch, calls, *, batch_size=32):
        from llm_adapter.embedding_service import (
            SentenceTransformersEmbeddingProvider,
        )

        monkeypatch.setattr(SentenceTransformersEmbeddingProvider, "_model", None)
        monkeypatch.setattr(
            SentenceTransformersEmbeddingProvider, "_loaded_model_name", None
        )
        # The thread cap is exercised on its own below; keep this test about
        # the encode call shape and prove the hook fires at init.
        monkeypatch.setattr(es, "apply_torch_thread_cap", lambda *a, **k: 2)
        self._install_fake_sentence_transformers(monkeypatch, calls)
        return SentenceTransformersEmbeddingProvider(
            es.EmbeddingProviderConfig(
                provider_name="sentence-transformers", encode_batch_size=batch_size
            )
        )

    def test_one_encode_call_for_the_whole_chunk(self, monkeypatch):
        calls: list[dict] = []
        provider = self._provider(monkeypatch, calls, batch_size=16)

        vectors = provider.embed_batch(["a", "b", "c"])

        assert len(calls) == 1, "one encode call per chunk, not one per row"
        assert calls[0]["sentences"] == ["a", "b", "c"]
        assert calls[0]["batch_size"] == 16
        assert calls[0]["normalize_embeddings"] is True
        assert calls[0]["show_progress_bar"] is False, (
            "without this the operator gets one tqdm line per row"
        )
        assert len(vectors) == 3
        assert all(vector is not None and len(vector) == EMBEDDING_VECTOR_DIMENSIONS
                   for vector in vectors)

    def test_single_text_embed_goes_through_the_batch_path(self, monkeypatch):
        calls: list[dict] = []
        provider = self._provider(monkeypatch, calls)

        assert provider.embed("only one") is not None
        assert calls[0]["sentences"] == ["only one"]

        assert provider.embed("   ") is None
        assert len(calls) == 1, "blank text is never encoded"

    def test_blank_texts_inside_a_chunk_keep_their_position(self, monkeypatch):
        calls: list[dict] = []
        provider = self._provider(monkeypatch, calls)

        vectors = provider.embed_batch(["", "kept", "  "])

        assert vectors[0] is None
        assert vectors[1] is not None
        assert vectors[2] is None
        assert calls[0]["sentences"] == ["kept"]

    def test_encode_batch_size_is_read_from_the_environment(self, monkeypatch):
        monkeypatch.setenv("EMBEDDING_ENCODE_BATCH_SIZE", "7")
        assert es._read_env_config().encode_batch_size == 7

        monkeypatch.setenv("EMBEDDING_ENCODE_BATCH_SIZE", "not-a-number")
        assert es._read_env_config().encode_batch_size == es.DEFAULT_ENCODE_BATCH_SIZE

        monkeypatch.setenv("EMBEDDING_ENCODE_BATCH_SIZE", "0")
        assert es._read_env_config().encode_batch_size == es.DEFAULT_ENCODE_BATCH_SIZE


class TestTorchThreadCap:
    def test_clamping_table(self):
        assert es.clamp_torch_threads(None) == es.DEFAULT_TORCH_THREADS
        assert es.clamp_torch_threads("") == es.DEFAULT_TORCH_THREADS
        assert es.clamp_torch_threads("garbage") == es.DEFAULT_TORCH_THREADS
        assert es.clamp_torch_threads("0") == es.MIN_TORCH_THREADS, "never 0"
        assert es.clamp_torch_threads("-4") == es.MIN_TORCH_THREADS
        assert es.clamp_torch_threads("3") == 3
        assert es.clamp_torch_threads("999") == es.MAX_TORCH_THREADS

    def test_clamp_is_never_zero_for_any_input(self):
        for raw in (None, "", "x", "0", "-1", "1", "8", "1000"):
            assert es.clamp_torch_threads(raw) >= 1

    def test_it_is_applied_once_per_process(self, monkeypatch):
        fake = types.ModuleType("torch")
        applied: list[int] = []
        fake.set_num_threads = applied.append  # type: ignore[attr-defined]
        monkeypatch.setitem(sys.modules, "torch", fake)
        monkeypatch.setattr(es, "_torch_threads_applied", None)

        assert es.apply_torch_thread_cap("2") == 2
        assert es.apply_torch_thread_cap("2") == 2, "an unchanged value is not re-applied"
        assert applied == [2]

        assert es.apply_torch_thread_cap("0") == 1, "a changed value is applied"
        assert applied == [2, 1]

    def test_the_cap_is_applied_at_provider_initialisation(self, monkeypatch):
        """Before the model is used: ``__init__`` is the only safe hook."""
        from llm_adapter.embedding_service import (
            SentenceTransformersEmbeddingProvider,
        )

        calls: list[int] = []
        monkeypatch.setattr(
            es, "apply_torch_thread_cap", lambda *a, **k: calls.append(1) or 2
        )

        SentenceTransformersEmbeddingProvider(
            es.EmbeddingProviderConfig(provider_name="sentence-transformers")
        )

        assert calls, "constructing the provider must cap the thread pool"

    def test_torch_absent_is_not_an_error(self, monkeypatch):
        """ollama/openai deployments (and torch-less images) must still run."""
        monkeypatch.setitem(sys.modules, "torch", None)  # makes `import torch` raise
        monkeypatch.setattr(es, "_torch_threads_applied", None)

        assert es.apply_torch_thread_cap("3") == 3


_FRESH_PROCESS_IMPORT = """
import sys
sys.modules["torch"] = None          # simulate an image without torch
from llm_adapter.embedding_service import (
    EmbeddingProvider,
    EmbeddingProviderConfig,
    SentenceTransformersEmbeddingProvider,
    apply_torch_thread_cap,
)
print(f"THREADS={apply_torch_thread_cap('2')}")
print(f"HAS_BATCH={hasattr(EmbeddingProvider, 'embed_batch')}")
SentenceTransformersEmbeddingProvider(
    EmbeddingProviderConfig(provider_name="sentence-transformers")
)
print("PROVIDER_INIT_OK")
"""


class TestTorchIsOptionalOnTheImportPath:
    def test_import_and_provider_init_survive_without_torch(self):
        """The command must not depend on torch being importable (#2152)."""
        result = subprocess.run(
            [sys.executable, "-c", _FRESH_PROCESS_IMPORT],
            cwd=Path(__file__).resolve().parents[2],
            capture_output=True,
            text=True,
            timeout=300,
            check=False,
        )

        assert result.returncode == 0, result.stderr
        assert "THREADS=2" in result.stdout
        assert "HAS_BATCH=True" in result.stdout
        assert "PROVIDER_INIT_OK" in result.stdout
