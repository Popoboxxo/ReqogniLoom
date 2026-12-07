"""Celery tasks for the admin_ops app.

Currently hosts the **legacy** Celery-beat heartbeat task that feeds the
``celery_beat`` row of the system-health dashboard (issue #822,
``admin_ops.health_rest._check_celery_beat``).

Issue #2295: the heartbeat is no longer *scheduled*. It is written by the beat
scheduler process itself
(:class:`admin_ops.beat_scheduler.HeartbeatDatabaseScheduler`), because a
scheduled task only proves beat liveness after a worker has drained it from a
FIFO queue — and a bulk ``application.embed_rows`` backlog on the ``default``
queue starved exactly that. The task is kept registered (and writes the same
cache key through the same helper) so a ``PeriodicTask`` row synced by an older
deployment keeps working instead of being rejected as unregistered.
"""
from __future__ import annotations

from celery import shared_task

from admin_ops.celery_beat_heartbeat import record_heartbeat_safely


@shared_task(name="admin_ops.record_celery_beat_heartbeat")
def record_celery_beat_heartbeat() -> None:
    """Record a beat heartbeat (legacy, unscheduled since issue #2295).

    Kept for deployments whose database still carries the
    ``record-celery-beat-heartbeat`` ``PeriodicTask`` row: dropping the task
    would turn those deliveries into "received unregistered task" errors. It
    writes the same key as the beat scheduler, so it can only make the
    heartbeat fresher, never hide a dead beat.

    A cache outage is logged and swallowed (issue #822 contract) — the next
    delivery simply retries.
    """
    record_heartbeat_safely()
