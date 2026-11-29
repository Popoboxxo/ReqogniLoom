"""#2136: the worker count multiplies the per-process embedding model.

``llm_adapter/embedding_service.py`` caches the model in a class-level lazy
singleton — one copy per gunicorn worker *process*. ``reqogniloom.worker_memory``
turns the configured worker count and the container's cgroup limit into a
startup warning, so raising ``BACKEND_WORKERS`` cannot silently push the stack
into an OOM restart loop. The functions are pure: no container, no network, no
Django app required.
"""

from __future__ import annotations

import pytest

from reqogniloom.worker_memory import (
    cgroup_memory_limit_bytes,
    worker_memory_warning,
)

MIB = 1 << 20


# ---------------------------------------------------------------------------
# The warning
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("workers", [0, 1])
def test_one_worker_needs_no_warning(workers: int) -> None:
    assert worker_memory_warning(workers, 1536 * MIB) is None


def test_a_raised_worker_count_warns_with_count_and_limit() -> None:
    message = worker_memory_warning(4, 1536 * MIB)

    assert message is not None
    assert "4 workers" in message
    assert "1536 MiB" in message
    assert "embedding model" in message
    assert "BACKEND_WORKERS" in message
    assert "BACKEND_MEM_LIMIT" in message
    # The measured evidence is quoted; no per-worker footprint is invented.
    assert "per-worker model footprint itself is not measured" in message
    assert "1 worker stayed up" in message


def test_an_unknown_limit_is_named_not_guessed() -> None:
    message = worker_memory_warning(3, None)

    assert message is not None
    assert "unknown/unbounded" in message
    # No fabricated megabyte figure when the limit is unknown.
    assert "MiB" not in message


# ---------------------------------------------------------------------------
# The cgroup reader
# ---------------------------------------------------------------------------


def test_cgroup_v2_limit_is_read_in_bytes(tmp_path) -> None:
    memory_max = tmp_path / "memory.max"
    memory_max.write_text(f"{1536 * MIB}\n", encoding="utf-8")

    assert cgroup_memory_limit_bytes((str(memory_max),)) == 1536 * MIB


def test_cgroup_v2_max_means_unbounded(tmp_path) -> None:
    memory_max = tmp_path / "memory.max"
    memory_max.write_text("max\n", encoding="utf-8")

    assert cgroup_memory_limit_bytes((str(memory_max),)) is None


def test_cgroup_v1_sentinel_means_unbounded(tmp_path) -> None:
    memory_limit = tmp_path / "memory.limit_in_bytes"
    # cgroup v1's "unlimited" sentinel (PAGE_COUNTER_MAX rounded), ~2**63.
    memory_limit.write_text("9223372036854771712\n", encoding="utf-8")

    assert cgroup_memory_limit_bytes((str(memory_limit),)) is None


def test_unreadable_or_garbage_files_mean_unknown(tmp_path) -> None:
    garbage = tmp_path / "memory.max"
    garbage.write_text("not-a-number\n", encoding="utf-8")
    missing = tmp_path / "does-not-exist"

    assert cgroup_memory_limit_bytes((str(missing), str(garbage))) is None


def test_the_first_readable_file_wins(tmp_path) -> None:
    unbounded = tmp_path / "memory.max"
    unbounded.write_text("max\n", encoding="utf-8")
    bounded = tmp_path / "memory.limit_in_bytes"
    bounded.write_text(str(512 * MIB), encoding="utf-8")

    assert cgroup_memory_limit_bytes((str(unbounded), str(bounded))) == 512 * MIB


# ---------------------------------------------------------------------------
# Wiring: the hook lives in the gunicorn worker's boot path
# ---------------------------------------------------------------------------


def test_the_worker_class_imports_the_hook() -> None:
    """The warning must run where each worker boots, not in a doc comment."""
    from reqogniloom import worker

    assert worker.worker_memory_warning is worker_memory_warning
    assert worker.cgroup_memory_limit_bytes is cgroup_memory_limit_bytes
