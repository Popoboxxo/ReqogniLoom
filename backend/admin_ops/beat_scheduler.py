"""Celery-beat scheduler that records its own liveness.

Issue #2295: ``/health/`` (readiness) stayed 503 after a fresh seed. The
``celery_beat`` mandatory check reads a cache timestamp that used to be written
by the *scheduled task* ``admin_ops.record_celery_beat_heartbeat`` — i.e. only
after a worker had consumed it from a FIFO task queue. A bulk
``application.embed_rows`` backlog on the shared ``default`` queue kept that
task waiting forever, so a healthy beat reported ``celery_beat: unknown`` and
readiness failed its fail-closed contract for the wrong reason.

The fix moves the write into the scheduler loop: this class subclasses the
project's ``DatabaseScheduler`` (the value ``CELERY_BEAT_SCHEDULER`` pointed at
before) and records the heartbeat on every successful tick. Beat liveness is
then proven by the beat process itself and no longer depends on any worker,
queue depth or queue ordering.

Why this does not weaken the readiness contract (ADR-010):

* ``celery_beat`` ("is beat alive") and ``celery_worker`` ("is a worker alive")
  stay two separate mandatory checks — see
  ``reqogniloom.health._REQUIRED_CHECK_NAMES``.
* ``celery_worker`` is proven over the Celery *control* channel
  (``celery_app.control.inspect(timeout=...).ping()``), which is not queue-bound
  and therefore not blocked by a task backlog. Removing the worker from the
  *beat* proof therefore removes nothing from the *worker* proof.
* A dead beat still stops ticking, the timestamp goes stale after
  ``HEARTBEAT_STALE_AFTER_SECONDS`` and readiness goes back to 503. The
  staleness window, the mandatory-check list and ``HEALTH_STRICT_READINESS``
  are all untouched.

The tick delegate is what makes the heartbeat meaningful: the timestamp is only
written after ``DatabaseScheduler.tick()`` returned, so a beat whose scheduler
is broken (database unreachable, corrupted schedule) keeps its old timestamp and
still goes stale instead of reporting a false ``ok``.
"""
from __future__ import annotations

from typing import Any

from django_celery_beat.schedulers import DatabaseScheduler

from admin_ops.celery_beat_heartbeat import record_heartbeat_safely


class HeartbeatDatabaseScheduler(DatabaseScheduler):
    """``DatabaseScheduler`` that records the beat heartbeat on every tick."""

    def setup_schedule(self) -> None:
        """Record a heartbeat once the schedule is loaded, then start ticking.

        Writing after ``super()`` keeps the "only a working scheduler reports a
        fresh heartbeat" property, and closes the boot window in which the
        container would otherwise look dead until the first tick (the compose
        healthcheck starts probing long before that).
        """
        super().setup_schedule()
        record_heartbeat_safely()

    def tick(self, *args: Any, **kwargs: Any) -> float:
        """Run one scheduler tick and record a heartbeat when it succeeded."""
        next_interval = super().tick(*args, **kwargs)
        record_heartbeat_safely()
        return next_interval


__all__ = ["HeartbeatDatabaseScheduler"]
