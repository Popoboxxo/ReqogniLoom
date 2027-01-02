"""Health + ``degraded`` envelope for memory responses (RFC #1002 PR B, F9).

Every REST and MCP memory response must carry ``backend`` and ``degraded``. The
semantics are defined exactly once, here:

* ``backend`` is the active backend's identifier (``pgvector``/``honcho``/...);
* ``degraded`` is ``True`` whenever the active backend is not healthy — i.e.
  ``not health.ok or health.degraded`` (a backend can be reachable but unable
  to do its full job, e.g. an unconfigured embedding endpoint).

F9's whole point is that "the backend is down" must be distinguishable from
"nothing is remembered": a read that legitimately returns no rows still answers
``degraded=True`` when the backend is unhealthy, so an agent does not conclude
"no memory exists" from an outage.

Calling ``backend.health()`` on every request would be unacceptable — the honcho
probe performs a real HTTP round trip. The result is therefore cached in the
Django cache for :data:`HEALTH_CACHE_TTL_SECONDS`; a settings/backend change is
picked up within that TTL rather than instantly, which is the same
best-effort staleness trade-off ``admin_ops.rate_limits`` makes.

Capability reporting (RFC #1002 F6)
-----------------------------------
The envelope also carries ``digest_available``: whether the active backend
implements the digest contract. It exists so a *client* can hide/disable a
digest surface instead of discovering an unimplemented capability by calling it
and rendering an empty panel — the shipped backends all implement it, so ``True``
is the normal answer and ``False`` means "the active backend could not be
resolved" (in which case ``degraded`` already says the backend is unusable). It
is probed and cached separately from the health *result*, because the health
cache holds a :class:`~memory.backends.MemoryHealth` (a different object) and
resolving a backend on every request would re-read ``SystemMemorySettings``.

``ask_available`` is the natural-language sibling and is backend-specific: the
``ask`` contract is abstract and never raises, so every backend "has" it, but
only a dialectic backend (Honcho) can actually answer -- pgvector degrades by
design. Reporting that difference lets a client hide the surface instead of
calling it and always getting ``degraded=True``.

``derivation_status`` (AP-B5.1, #1155) is the deriver sibling: the envelope
answers the *scope-less capability* question (``unsupported`` for pgvector,
``unknown`` for a backend that can derive but has no scope to probe on this
surface), while the per-scope truth (``ok``/``none``/``failed``) travels on
the digest surface (``MemoryDigest.derivation_status``). This keeps "the
backend is healthy" from silently implying "it derives" -- the beta.18 Honcho
symptom where the Deriver never ran (Zen-Go quota, HTTP 429) while every
health read still said ``healthy``.
"""
from __future__ import annotations

import json
import logging
from dataclasses import asdict, is_dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

from django.core.cache import cache

from memory.backends import (
    VALID_DERIVATION_STATUSES,
    MemoryCapabilities,
    MemoryHealth,
    get_memory_backend,
    unsupported_derivation_slo,
)

logger = logging.getLogger(__name__)

#: Short enough that a backend recovering (or going down) is reflected quickly,
#: long enough that the honcho network probe does not run per request.
HEALTH_CACHE_TTL_SECONDS = 20

#: Single cache key: the process has exactly one active memory backend, and the
#: resolved ``MemoryHealth`` carries its own ``backend`` name for the response.
HEALTH_CACHE_KEY = "mem:memory:health"

#: Cache key for the ``digest_available`` capability probe. Separate from
#: :data:`HEALTH_CACHE_KEY` because it is a bool, not a ``MemoryHealth``; same
#: TTL, so a backend swap is reflected within one window on both.
DIGEST_CACHE_KEY = "mem:memory:digest_available"

#: Cache key for the ``ask_available`` capability probe -- the natural-language
#: sibling of :data:`DIGEST_CACHE_KEY`, cached separately for the same reason
#: (a bool, not a ``MemoryHealth``).
ASK_CACHE_KEY = "mem:memory:ask_available"

#: Cache key for the ``derivation_status`` capability probe (AP-B5.1, #1155) --
#: the deriver sibling of :data:`DIGEST_CACHE_KEY`/:data:`ASK_CACHE_KEY`,
#: cached separately for the same reason (a str, not a ``MemoryHealth``).
DERIVATION_CACHE_KEY = "mem:memory:derivation_status"

#: Cache key for the scope-less backend-neutral derivation SLO block (#2732).
#: Holds a plain JSON-friendly dict (datetimes already ISO-ised). Tenant-scoped
#: SLO reads (the System-Admin endpoint) bypass this cache on purpose.
SLO_CACHE_KEY = "mem:memory:derivation_slo"


def _probe() -> MemoryHealth:
    """Call the active backend's ``health()``; never raises."""
    try:
        backend = get_memory_backend()
        return backend.health()
    except Exception as exc:  # noqa: BLE001 - any failure is a "down"/degraded detail
        return MemoryHealth(
            ok=False, backend="unknown", detail=str(exc), degraded=True
        )


def memory_health(*, use_cache: bool = True) -> MemoryHealth:
    """Return the active backend's health, cached for :data:`HEALTH_CACHE_TTL_SECONDS`."""
    if not use_cache:
        return _probe()
    try:
        cached = cache.get(HEALTH_CACHE_KEY)
    except Exception:  # noqa: BLE001 - a cache outage must not fail the request
        return _probe()
    if isinstance(cached, MemoryHealth):
        return cached
    health = _probe()
    try:
        cache.set(HEALTH_CACHE_KEY, health, HEALTH_CACHE_TTL_SECONDS)
    except Exception:  # noqa: BLE001, S110 - see module docstring: best-effort cache
        pass
    return health


def invalidate_health_cache() -> None:
    """Drop every cached memory-health probe result.

    The four probes are cached under four separate keys, so they are always
    deleted as a set — invalidating only some of them would produce a *torn*
    envelope (a fresh health result next to a stale digest/ask/derivation
    capability).

    One production caller: the inbound Honcho webhook receiver (Plan A
    T-A4-7, :func:`memory.webhooks.invalidate_memory_caches`), which runs after
    a signed delivery proves that the engine's state changed — there the
    atomic set deletion is exactly what is wanted, and the "which tenant?"
    question does not arise because these keys are deployment-global by design
    (one process, one active backend). A memory-settings write could hook in
    the same way to make a backend swap instant instead of within
    :data:`HEALTH_CACHE_TTL_SECONDS`, but the documented staleness window
    remains the honest behaviour for that path until it needs to change.
    """
    for key in (
        HEALTH_CACHE_KEY,
        DIGEST_CACHE_KEY,
        ASK_CACHE_KEY,
        DERIVATION_CACHE_KEY,
        SLO_CACHE_KEY,
    ):
        try:
            cache.delete(key)
        except Exception:  # noqa: BLE001, S110 - best-effort, mirrors the read path
            pass


def _probe_digest_available() -> bool:
    """Whether the active backend exposes a callable ``digest``; never raises.

    Since ``MemoryBackend.digest`` is abstract, this is ``True`` for every
    backend that could be instantiated at all; the probe exists so a legacy or
    third-party backend that bypasses the ABC cannot make a digest surface
    advertise a capability it does not have.
    """
    try:
        return callable(getattr(get_memory_backend(), "digest", None))
    except Exception:  # noqa: BLE001 - an unresolvable backend has no digest
        return False


def digest_available(*, use_cache: bool = True) -> bool:
    """Return whether the active backend implements the digest contract.

    Cached for :data:`HEALTH_CACHE_TTL_SECONDS` for the same reason the health
    probe is: resolving a backend constructs it (and, for honcho, may read
    ``SystemMemorySettings``), which must not happen on every memory response.
    """
    if not use_cache:
        return _probe_digest_available()
    try:
        cached = cache.get(DIGEST_CACHE_KEY)
    except Exception:  # noqa: BLE001 - a cache outage must not fail the request
        return _probe_digest_available()
    if isinstance(cached, bool):
        return cached
    available = _probe_digest_available()
    try:
        cache.set(DIGEST_CACHE_KEY, available, HEALTH_CACHE_TTL_SECONDS)
    except Exception:  # noqa: BLE001, S110 - see module docstring: best-effort cache
        pass
    return available


def is_degraded() -> bool:
    """Whether the active backend is currently unhealthy/degraded."""
    health = memory_health()
    return (not health.ok) or health.degraded


def _probe_ask_available() -> bool:
    """Whether the active backend can answer a natural-language question.

    Unlike :func:`_probe_digest_available` (``True`` for every instantiable
    backend), this is backend-specific: ``ask`` is abstract and never raises,
    but only a backend with a generative dialectic surface can actually answer.
    ``PgvectorMemoryBackend`` declares ``ask_available = False`` -- it degrades
    by design -- so a client can hide the surface instead of invoking it and
    always getting ``degraded=True``. Never raises.
    """
    try:
        return bool(get_memory_backend().ask_available)
    except Exception:  # noqa: BLE001 - an unresolvable backend cannot answer
        return False


def ask_available(*, use_cache: bool = True) -> bool:
    """Return whether the active backend supports natural-language answers.

    Cached for :data:`HEALTH_CACHE_TTL_SECONDS` for the same reason the digest
    probe is: resolving a backend constructs it (and, for honcho, may read
    ``SystemMemorySettings``), which must not happen on every memory response.
    """
    if not use_cache:
        return _probe_ask_available()
    try:
        cached = cache.get(ASK_CACHE_KEY)
    except Exception:  # noqa: BLE001 - a cache outage must not fail the request
        return _probe_ask_available()
    if isinstance(cached, bool):
        return cached
    available = _probe_ask_available()
    try:
        cache.set(ASK_CACHE_KEY, available, HEALTH_CACHE_TTL_SECONDS)
    except Exception:  # noqa: BLE001, S110 - see module docstring: best-effort cache
        pass
    return available


def _probe_derivation_status() -> str:
    """Scope-less derivation status of the active backend; never raises.

    The health surface has no scope to probe, so it can only answer the
    *capability* question (AP-B5.1, #1155): a backend with no deriver at all
    (``pgvector``) says ``unsupported``; a dialectic backend (``honcho``)
    keeps the base-class ``unknown``, which here reads as "derivation is
    possible, but this surface cannot tell whether it happened" -- the
    per-scope truth travels on the digest (``MemoryDigest.derivation_status``,
    surfaced by ``memory.digest``/REST digest). A rogue value that is not in
    ``VALID_DERIVATION_STATUSES`` normalises to ``unknown`` so the envelope
    vocabulary can never drift through a third-party backend.
    """
    try:
        raw = getattr(get_memory_backend(), "derivation_status", "unknown")
    except Exception:  # noqa: BLE001 - an unresolvable backend cannot derive either
        return "unknown"
    return raw if raw in VALID_DERIVATION_STATUSES else "unknown"


def derivation_status(*, use_cache: bool = True) -> str:
    """Return the active backend's scope-less derivation status.

    Cached for :data:`HEALTH_CACHE_TTL_SECONDS` for the same reason as the
    digest/ask probes: resolving a backend constructs it (and, for honcho, may
    read ``SystemMemorySettings``), which must not happen per memory response.
    """
    if not use_cache:
        return _probe_derivation_status()
    try:
        cached = cache.get(DERIVATION_CACHE_KEY)
    except Exception:  # noqa: BLE001 - a cache outage must not fail the request
        return _probe_derivation_status()
    if isinstance(cached, str) and cached in VALID_DERIVATION_STATUSES:
        return cached
    status = _probe_derivation_status()
    try:
        cache.set(DERIVATION_CACHE_KEY, status, HEALTH_CACHE_TTL_SECONDS)
    except Exception:  # noqa: BLE001, S110 - see module docstring: best-effort cache
        pass
    return status


def slo_to_dict(slo: Any) -> dict[str, Any]:
    """Serialise a :class:`~memory.backend_contract.MemoryDerivationSLO`.

    Datetimes become ISO-8601 strings so the dict is JSON/cache friendly;
    every other field (including the nested thresholds/breaches dicts) passes
    through unchanged. Accepts any object with the SLO dataclass attributes
    (test doubles) via :func:`dataclasses.asdict` only when it is a dataclass.
    """
    if is_dataclass(slo) and not isinstance(slo, type):
        data = asdict(slo)
    elif isinstance(slo, dict):
        data = dict(slo)
    else:
        data = {
            key: getattr(slo, key, None)
            for key in (
                "supported",
                "source",
                "backend",
                "derivation_status",
                "queue_status",
                "last_success_at",
                "last_error_at",
                "last_error",
                "last_error_class",
                "queue_error_rate",
                "queue_depth",
                "queue_processed",
                "queue_errored",
                "queue_pending",
                "queue_in_progress",
                "queue_total",
                "queue_completed",
                "thresholds",
                "breaches",
                "detail",
            )
        }
    for key in ("last_success_at", "last_error_at"):
        value = data.get(key)
        if isinstance(value, datetime):
            data[key] = value.isoformat()
    return data


def _slo_backend_name(fallback: str = "") -> str:
    """Best-effort active backend name for an SLO dict; never raises."""
    if isinstance(fallback, str) and fallback:
        return fallback
    try:
        name = memory_health().backend
    except Exception:  # noqa: BLE001 - naming must never break the snapshot
        return ""
    return name if isinstance(name, str) else ""


def _scope_less_slo() -> dict[str, Any]:
    """Build the cached, scope-less SLO snapshot; never raises (#2732)."""
    try:
        backend = get_memory_backend()
        producer = getattr(backend, "derivation_slo", None)
        if not callable(producer):
            raise TypeError("active backend does not implement derivation_slo")
        data = slo_to_dict(producer(None))
    except Exception as exc:  # noqa: BLE001 - a health read degrades, never fails
        logger.warning("memory health: derivation SLO probe failed - %s", exc)
        data = slo_to_dict(
            unsupported_derivation_slo(derivation_status="unknown")
        )
    if not isinstance(data.get("backend"), str) or not data.get("backend"):
        data["backend"] = _slo_backend_name()
    try:
        json.dumps(data)
    except (TypeError, ValueError):
        data = slo_to_dict(
            unsupported_derivation_slo(derivation_status="unknown")
        )
        data["backend"] = _slo_backend_name()
    return data


def derivation_slo_snapshot(
    *, tenant_id: UUID | str | None = None, use_cache: bool = True
) -> dict[str, Any]:
    """Return the backend-neutral derivation/queue SLO block (#2732).

    * Without ``tenant_id`` (the response envelope / unauthenticated
      ``/health`` surface) this is the cached SCOPE-LESS capability snapshot:
      queue counters stay null because tenant-bound engines cannot be probed
      without a tenant. Cached for :data:`HEALTH_CACHE_TTL_SECONDS`.
    * With ``tenant_id`` (the System-Admin derivation-health endpoint) the
      call is LIVE and tenant-scoped -- ``use_cache`` is ignored -- so the
      admin sees the engine's current queue counters rather than the cached
      capability answer.

    Never raises: an unresolvable backend yields an explicit
    unsupported/unknown dict.
    """
    if tenant_id is not None:
        try:
            backend = get_memory_backend()
            producer = getattr(backend, "derivation_slo", None)
            if not callable(producer):
                raise TypeError("active backend does not implement derivation_slo")
            data = slo_to_dict(producer(tenant_id))
        except Exception as exc:  # noqa: BLE001 - admin read degrades, never 500
            logger.warning(
                "memory health: tenant derivation SLO probe failed tenant=%s - %s",
                tenant_id,
                exc,
            )
            data = slo_to_dict(
                unsupported_derivation_slo(derivation_status="unknown")
            )
        if not isinstance(data.get("backend"), str) or not data.get("backend"):
            data["backend"] = _slo_backend_name()
        try:
            json.dumps(data)
        except (TypeError, ValueError):
            data = slo_to_dict(
                unsupported_derivation_slo(derivation_status="unknown")
            )
            data["backend"] = _slo_backend_name()
        return data

    if not use_cache:
        return _scope_less_slo()
    try:
        cached = cache.get(SLO_CACHE_KEY)
    except Exception:  # noqa: BLE001 - cache outage must not fail the request
        return _scope_less_slo()
    if isinstance(cached, dict):
        return cached
    data = _scope_less_slo()
    try:
        cache.set(SLO_CACHE_KEY, data, HEALTH_CACHE_TTL_SECONDS)
    except Exception:  # noqa: BLE001, S110 - best-effort cache
        pass
    return data


def envelope() -> dict[str, Any]:
    """Return the response envelope.

    Shape: ``{backend, ok, detail, degraded, digest_available,
    ask_available, derivation_status, derivation_slo, capabilities}``.

    ``derivation_status`` (AP-B5.1, #1155) is the scope-less capability
    answer -- ``unsupported`` on backends without a deriver, ``unknown`` on
    backends that can derive but were not probed for a concrete scope here.
    The per-scope derivation truth lives on the digest surface
    (``MemoryDigest.derivation_status``), never on this cached envelope.
    ``derivation_slo`` (#2732) is the scope-less backend-neutral SLO block;
    the live tenant-scoped block rides the System-Admin derivation-health
    endpoint.
    """
    health = memory_health()
    # T-A0b-1: additive capability block. Existing keys stay byte-identical;
    # ``scopes`` is normalised to a list so the JSON shape is stable (asdict
    # keeps the tuple).
    # A test double / third-party backend may predate the declaration; the
    # declared caps are then unknowable, so report the conservative default
    # instead of turning a health read into a 500.
    declared = None
    # H-221: resolving the backend or reading its capabilities must never turn
    # a health read into a 500 -- a broken or third-party backend reports the
    # conservative defaults instead (asdict also rejects a non-dataclass
    # capabilities object, which is exactly the "predates the declaration"
    # case the comment below describes).
    try:
        declared = getattr(get_memory_backend(), "capabilities", None)
        capabilities = asdict(declared if declared is not None else MemoryCapabilities())
        capabilities["scopes"] = list(capabilities["scopes"])
    except Exception:  # noqa: BLE001 - a health read degrades, it never fails
        logger.exception("memory health: capability lookup failed; reporting defaults")
        capabilities = asdict(MemoryCapabilities())
        capabilities["scopes"] = list(capabilities["scopes"])
    return {
        "backend": health.backend,
        "ok": health.ok,
        "detail": health.detail,
        "degraded": (not health.ok) or health.degraded,
        "digest_available": digest_available(),
        "ask_available": ask_available(),
        "derivation_status": derivation_status(),
        "derivation_slo": derivation_slo_snapshot(),
        "capabilities": capabilities,
    }


def lite_envelope() -> dict[str, Any]:
    """Return only the F9-invariant health fields (``backend``, ``degraded``).

    Every memory response must tell an agent "this backend is up/down" so a
    legitimately empty read is not mistaken for an outage (see the module
    docstring). That promise needs only two cached fields. It does NOT need the
    full :func:`envelope` — in particular the large ``capabilities`` block
    (``asdict(MemoryCapabilities)``) and the digest/ask/derivation probes, which
    belong on the one explicit capabilities/overview surface (issue #2038).

    Ordinary memory responses (writes, admin list/export/delete) therefore use
    this helper instead of :func:`envelope`, keeping the blob out of every
    unrelated call while preserving the documented ``backend``/``degraded``
    contract. ``health_view``/REST callers that do advertise capabilities keep
    using :func:`envelope`.
    """
    health = memory_health()
    return {
        "backend": health.backend,
        "degraded": (not health.ok) or health.degraded,
    }


def health_view() -> dict[str, Any]:
    """Return the shape used by the ``admin/health`` ``memory`` component.

    Same fields as :func:`envelope`, so REST/MCP/admin all describe the backend
    identically.
    """
    return envelope()


__all__ = [
    "ASK_CACHE_KEY",
    "DERIVATION_CACHE_KEY",
    "DIGEST_CACHE_KEY",
    "HEALTH_CACHE_KEY",
    "HEALTH_CACHE_TTL_SECONDS",
    "SLO_CACHE_KEY",
    "ask_available",
    "derivation_slo_snapshot",
    "derivation_status",
    "digest_available",
    "envelope",
    "health_view",
    "invalidate_health_cache",
    "is_degraded",
    "lite_envelope",
    "memory_health",
    "slo_to_dict",
]
