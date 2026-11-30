"""Per-worker memory cost of the in-process embedding model (#2136).

WHY THIS MODULE EXISTS
----------------------
``llm_adapter.embedding_service.SentenceTransformersEmbeddingProvider`` caches
the loaded ``sentence-transformers`` model in a **class-level** lazy singleton:
one copy per *process*, not one per container. Gunicorn with N workers therefore
holds N copies, and ``BACKEND_MEM_LIMIT`` (a container-wide cgroup limit) has to
cover all of them. The two knobs default independently, so a stack can start
healthy and only die once every worker has served its first embedding request.

Measured (issue #2136): with a ``1536M`` limit, four workers were ``OOMKilled``
and restart-looped under embedding load; ``BACKEND_WORKERS=1`` stayed up. That is
the whole measurement — the per-worker model footprint itself was **not**
measured, so this module never derives or assumes a byte budget. It reports the
worker count and the actual cgroup limit and names the multiplication, and the
default worker count was lowered to the measured-stable value instead.

The function is deliberately pure (no logging, no I/O) so it is testable without
a container; ``reqogniloom.worker`` supplies the real values and logs the result.
"""
from __future__ import annotations

from pathlib import Path

#: cgroup v2 first (what every current Docker daemon uses), then v1.
CGROUP_MEMORY_FILES: tuple[str, ...] = (
    "/sys/fs/cgroup/memory.max",
    "/sys/fs/cgroup/memory/memory.limit_in_bytes",
)

#: cgroup v1 reports "no limit" as a near-2**63 sentinel; >= 1 EiB is unbounded.
_UNBOUNDED_THRESHOLD = 1 << 60

_MIB = 1 << 20


def cgroup_memory_limit_bytes(paths: tuple[str, ...] = CGROUP_MEMORY_FILES) -> int | None:
    """Return this container's memory limit in bytes, or None when unbounded.

    Best effort on purpose: the hook runs in a worker's ``__init__`` and must
    never delay or break a start. An unreadable file, the literal ``max`` of
    cgroup v2 and the v1 "unlimited" sentinel all mean "no limit known here".

    Args:
        paths: Candidate cgroup files, most preferred first (tests pass a
            temporary file).
    """
    for candidate in paths:
        try:
            raw = Path(candidate).read_text(encoding="utf-8").strip()
        except OSError:
            continue
        if not raw or raw == "max":
            continue
        try:
            limit = int(raw)
        except ValueError:
            continue
        if limit <= 0 or limit >= _UNBOUNDED_THRESHOLD:
            continue
        return limit
    return None


def worker_memory_warning(workers: int, limit_bytes: int | None) -> str | None:
    """Return the startup warning for a multi-worker setup, or None.

    Args:
        workers: The configured gunicorn worker count.
        limit_bytes: The container memory limit (``None`` = unknown/unbounded).

    Returns:
        A message when ``workers`` > 1, otherwise None. The message names the
        multiplication and the measured failure; it deliberately contains no
        per-worker megabyte figure, because none has been measured.
    """
    if workers <= 1:
        return None

    if limit_bytes is None:
        limit = "an unknown/unbounded container memory limit"
    else:
        limit = f"a container memory limit of {limit_bytes // _MIB} MiB"

    return (
        f"gunicorn runs {workers} workers against {limit}. Each worker process "
        "loads its OWN copy of the embedding model on first use "
        "(llm_adapter/embedding_service.py keeps it in a class-level singleton, "
        "i.e. once per process), so memory demand is multiplied by the worker "
        "count. Measured (#2136): 4 workers under a 1536M limit were OOMKilled "
        "under embedding load, 1 worker stayed up; the per-worker model "
        "footprint itself is not measured. Keep the default of 1 worker, or "
        "raise BACKEND_MEM_LIMIT together with BACKEND_WORKERS "
        "(deploy/README.md, 'Resource requirements')."
    )


__all__ = [
    "CGROUP_MEMORY_FILES",
    "cgroup_memory_limit_bytes",
    "worker_memory_warning",
]
