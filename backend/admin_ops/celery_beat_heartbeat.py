"""Celery-beat liveness heartbeat.

The timestamp is written by the **beat scheduler process itself**
(:class:`admin_ops.beat_scheduler.HeartbeatDatabaseScheduler`, configured via
``CELERY_BEAT_SCHEDULER``): every scheduler tick calls
:func:`record_heartbeat_safely`, which writes the current epoch timestamp into
Django's default cache. The system-health dashboard reads it back via
:func:`admin_ops.health_rest._check_celery_beat` and compares its age against
:data:`HEARTBEAT_STALE_AFTER_SECONDS`.

Why beat-local (issue #2295): the heartbeat used to be a *scheduled task*
(``admin_ops.record_celery_beat_heartbeat``) that a worker had to execute, so
proving "beat is alive" required a full ``beat -> broker -> worker`` roundtrip
through a FIFO task queue. A bulk ``application.embed_rows`` backlog on the
shared ``default`` queue starved that task indefinitely: beat dispatched, the
timestamp was never written, and readiness reported ``celery_beat: unknown``
on a perfectly healthy stack. Writing from the scheduler loop removes the
worker from the proof of *beat* liveness — and weakens nothing, because worker
liveness is proven separately by :func:`admin_ops.health_rest._check_celery_worker`
over the control channel (``celery_app.control.inspect().ping()``), which is
not queue-bound and therefore not blocked by that backlog.

The legacy worker task is kept registered as documented, unscheduled legacy
(a ``PeriodicTask`` row synced by an older deployment keeps working); it writes
the same key through the same helper.

Non-expiring by design (issue #822 acceptance): the cached timestamp is written
with ``timeout=None`` (Django caches such values forever). A finite TTL would
let a beat that stopped for longer than the TTL lose its cache key, so the
health check would read no value and report ``unknown`` with the "beat has not
started since deploy" wording — factually wrong, because a heartbeat *was*
recorded. The #822 acceptance criterion reserves ``unknown`` for the case where
no heartbeat has ever been recorded (or the cache is unreadable). A stopped beat
must therefore keep reading as ``down`` (stale) indefinitely, which is only
possible if the remembered value never expires.

The mechanism is deliberately cache-only (no DB access), bounded and
side-effect free from the web worker's perspective, which only reads.
"""
from __future__ import annotations

import logging
import time

from django.conf import settings
from django.core.cache import cache

logger = logging.getLogger(__name__)

#: Cache key holding the last heartbeat epoch timestamp (seconds).
HEARTBEAT_CACHE_KEY = "reqogniloom:celery_beat:heartbeat"

#: Expected refresh cadence of the heartbeat, in seconds. Sourced from the
#: shared setting so the staleness window cannot drift from the deployment's
#: expectation. Since issue #2295 the beat scheduler refreshes the value far
#: more often (every tick); this interval is only the yardstick for "stale".
HEARTBEAT_INTERVAL_SECONDS: int = int(
    getattr(settings, "CELERY_BEAT_HEARTBEAT_INTERVAL_SECONDS", 60)
)

#: A heartbeat older than this is treated as stale ("down"). Deliberately a
#: small multiple (3x) of the interval: it tolerates a couple of consecutive
#: missed runs from transient hiccups without hiding a genuinely stopped beat
#: for long.
HEARTBEAT_STALE_AFTER_SECONDS: int = HEARTBEAT_INTERVAL_SECONDS * 3


def record_heartbeat() -> None:
    """Write the current epoch timestamp to Django's default cache.

    Called by the beat-scheduled task on every run. The value is stored with
    ``timeout=None`` (never expires) so that a stopped beat leaves a
    readable-but-stale value — reported as ``down`` forever — rather than
    letting the key expire into a misleading ``unknown`` ("beat has not started
    since deploy"). See the module docstring for the #822 acceptance rationale.
    """
    cache.set(HEARTBEAT_CACHE_KEY, time.time(), timeout=None)


def record_heartbeat_safely() -> bool:
    """Record a heartbeat, swallowing and logging any cache failure.

    Both writers must survive a cache outage: the beat scheduler (a crash there
    stops *every* periodic task) and the legacy task, whose #822 contract is
    that a cache outage never turns into a task failure. Returning a bool rather
    than raising keeps that "never crash the loop" contract explicit for callers
    and makes the write observable to tests.

    Returns:
        ``True`` when the timestamp was written, ``False`` when the cache call
        failed (the failure is logged with its traceback).
    """
    try:
        record_heartbeat()
    except Exception:  # noqa: BLE001 - a cache outage must not kill beat
        logger.exception("could not record the celery beat heartbeat")
        return False
    return True


def read_heartbeat_timestamp() -> float | None:
    """Return the last recorded heartbeat timestamp, or ``None`` if absent.

    May raise if the cache backend is unreachable; callers that must never
    raise (the health check) are responsible for guarding the call.
    """
    value = cache.get(HEARTBEAT_CACHE_KEY)
    if value is None:
        return None
    return float(value)


__all__ = [
    "HEARTBEAT_CACHE_KEY",
    "HEARTBEAT_INTERVAL_SECONDS",
    "HEARTBEAT_STALE_AFTER_SECONDS",
    "read_heartbeat_timestamp",
    "record_heartbeat",
    "record_heartbeat_safely",
]
