"""Issue #2295 — beat liveness must not depend on a worker draining a queue.

A fresh seed enqueues ~2.5k ``application.embed_rows`` messages onto the shared
``default`` queue. The ``celery_beat`` heartbeat used to be a *scheduled task*
as well, so it sat at the head of that FIFO backlog, was never consumed, the
cache key was never written, and ``/health/`` reported 503 on a stack where
database, cache, worker and beat were all healthy.

The heartbeat is now written by the beat scheduler process itself
(``admin_ops.beat_scheduler.HeartbeatDatabaseScheduler``). These tests pin both
halves of the fix, including the half that must NOT change: a dead beat still
fails readiness (the anti-weakening proof).
"""
from __future__ import annotations

import time
from pathlib import Path
from unittest.mock import patch

import pytest
import yaml
from celery.utils.imports import symbol_by_name
from django.conf import settings
from django.core.cache import cache
from django_celery_beat.schedulers import DatabaseScheduler

from admin_ops import celery_beat_heartbeat as heartbeat

# backend/admin_ops/tests/test_issue_2295_beat_liveness.py ->
#   parents[0] = tests/  parents[1] = admin_ops/  parents[2] = backend/
#   parents[3] = repo root
# On the host that is <repo>; inside the backend test container the mounted
# backend lives at /app, so it resolves to / and the deploy files are absent —
# the deploy-contract guards below SKIP there instead of erroring (same pattern
# as the other deploy guards, e.g. auth_tenancy's compose contract test).
_REPO_ROOT = Path(__file__).resolve().parents[3]
_DEPLOY_COMPOSE = _REPO_ROOT / "deploy" / "docker-compose.yml"
_DEV_OVERRIDE_COMPOSE = _REPO_ROOT / "deploy" / "docker-compose.override.yml"
_CI_WORKFLOW = _REPO_ROOT / ".github" / "workflows" / "playwright.yml"


class _ComposeLoader(yaml.SafeLoader):
    """``SafeLoader`` that ignores Compose's own merge tags (``!override``)."""


def _compose_node(loader: yaml.SafeLoader, _tag_suffix: str, node: yaml.Node):
    if isinstance(node, yaml.MappingNode):
        return loader.construct_mapping(node)
    return loader.construct_sequence(node)


_ComposeLoader.add_multi_constructor("!", _compose_node)


def _load_yaml(path: Path) -> dict:
    return yaml.load(  # noqa: S506 — SafeLoader subclass, no arbitrary objects
        path.read_text(encoding="utf-8"), Loader=_ComposeLoader
    )


@pytest.fixture(autouse=True)
def _clear_heartbeat():
    """Isolate every test from heartbeat state written by another test."""
    cache.delete(heartbeat.HEARTBEAT_CACHE_KEY)
    yield
    cache.delete(heartbeat.HEARTBEAT_CACHE_KEY)


def _scheduler_class() -> type[DatabaseScheduler]:
    # `CELERY_BEAT_SCHEDULER` uses Celery's `module:attribute` form, which is
    # resolved by Celery's own symbol resolver (Django's import_string only
    # understands dotted paths).
    return symbol_by_name(settings.CELERY_BEAT_SCHEDULER)


def _tick_scheduler_without_a_database() -> float:
    """Run one real ``tick()`` with only the DB-driven super tick stubbed.

    ``object.__new__`` skips ``__init__`` (which would read/sync the
    ``PeriodicTask`` table); the heartbeat hook and the delegation to the parent
    scheduler stay fully real.
    """
    scheduler = object.__new__(_scheduler_class())
    with patch.object(DatabaseScheduler, "tick", return_value=4.2) as super_tick:
        interval = scheduler.tick()
    super_tick.assert_called_once_with()
    return interval


def _isolate_readiness_probes(monkeypatch: pytest.MonkeyPatch) -> None:
    """Pin every readiness probe that needs live infra, except ``celery_beat``.

    ``celery_beat`` deliberately stays REAL — it is the check under test.
    ``celery_worker`` is stubbed to ``ok`` because that probe proves worker
    liveness over the Celery *control channel*
    (``control.inspect().ping()``), which is queue-bound-independent and answers
    in the incident too.
    """
    from admin_ops import health_rest

    monkeypatch.setattr(
        health_rest,
        "_check_redis",
        lambda: {"name": "redis", "status": "ok", "detail": "PING ok"},
    )
    monkeypatch.setattr(
        health_rest,
        "_check_celery_worker",
        lambda: {"name": "celery_worker", "status": "ok", "detail": "1 worker"},
    )

    class _MemoryBackend:
        @staticmethod
        def health_check():
            return True, "reachable"

    monkeypatch.setattr("memory.backends.get_memory_backend", lambda: _MemoryBackend())
    monkeypatch.setenv("EMBEDDING_PROVIDER", "mock")


# ---------------------------------------------------------------------------
# The write path: the scheduler itself
# ---------------------------------------------------------------------------


def test_2295_settings_select_the_heartbeat_scheduler() -> None:
    """``CELERY_BEAT_SCHEDULER`` must stay a DatabaseScheduler — plus the hook."""
    scheduler_cls = _scheduler_class()

    assert issubclass(scheduler_cls, DatabaseScheduler), (
        "the project scheduler must keep the DatabaseScheduler behaviour "
        f"(PeriodicTask rows), got {scheduler_cls!r}"
    )
    assert "tick" in vars(scheduler_cls), "the heartbeat hook is gone from tick()"


def test_2295_beat_scheduler_writes_heartbeat_without_a_worker() -> None:
    """The scheduler tick alone writes the key — no task, no broker, no worker."""
    assert heartbeat.read_heartbeat_timestamp() is None

    before = time.time()
    interval = _tick_scheduler_without_a_database()
    after = time.time()

    assert interval == 4.2, "tick() must return the parent scheduler's interval"
    recorded = heartbeat.read_heartbeat_timestamp()
    assert recorded is not None, "the scheduler tick did not record a heartbeat"
    assert before <= recorded <= after


def test_2295_scheduler_startup_records_a_heartbeat() -> None:
    """Boot writes one heartbeat, so the container is not dead until the 1st tick."""
    scheduler = object.__new__(_scheduler_class())
    with patch.object(DatabaseScheduler, "setup_schedule") as super_setup:
        scheduler.setup_schedule()

    super_setup.assert_called_once_with()
    assert heartbeat.read_heartbeat_timestamp() is not None


def test_2295_beat_scheduler_never_raises_on_a_cache_outage() -> None:
    """A cache outage must not crash beat (it would stop every periodic task)."""
    with patch.object(
        heartbeat, "record_heartbeat", side_effect=OSError("cache down")
    ):
        assert _tick_scheduler_without_a_database() == 4.2


# ---------------------------------------------------------------------------
# The routing half: a bulk backlog no longer shares the control-plane lane
# ---------------------------------------------------------------------------


def test_2295_embedding_backlog_is_routed_off_the_control_plane_queue() -> None:
    """``embed_rows`` gets its own queue; the heartbeat's task stays on default."""
    from reqogniloom.celery import app

    embedding_route = app.amqp.router.route({}, "application.embed_rows")
    heartbeat_route = app.amqp.router.route(
        {}, "admin_ops.record_celery_beat_heartbeat"
    )

    assert embedding_route["queue"].name == "embedding"
    assert heartbeat_route["queue"].name == "default"
    assert embedding_route["queue"].name != heartbeat_route["queue"].name


# ---------------------------------------------------------------------------
# The contract: 200 with a backed-up queue, 503 when beat is dead
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_2295_readiness_stays_ok_with_a_backed_up_default_queue(monkeypatch) -> None:
    """The exact incident: heartbeat present, nothing consumed, readiness 200."""
    from reqogniloom import health

    _isolate_readiness_probes(monkeypatch)

    # The heartbeat arrives through the scheduler tick — the worker-side task
    # that used to starve behind `application.embed_rows` is gone from the
    # schedule, so no queue position can influence this check any more.
    _tick_scheduler_without_a_database()
    scheduled_tasks = [
        entry["task"] for entry in settings.CELERY_BEAT_SCHEDULE.values()
    ]
    assert "admin_ops.record_celery_beat_heartbeat" not in scheduled_tasks

    payload, http_status = health._readiness_payload()

    assert http_status == 200, payload
    assert payload["status"] != "degraded"
    assert payload["checks"]["celery_beat"] == "ok"
    assert "celery_beat" not in {dep["name"] for dep in payload["dependencies"]}


@pytest.mark.django_db
def test_2295_readiness_503_when_beat_is_dead(monkeypatch) -> None:
    """Anti-weakening proof: a beat that stopped ticking still fails closed."""
    from reqogniloom import health

    _isolate_readiness_probes(monkeypatch)

    # Never ticked (beat never started) ...
    payload, http_status = health._readiness_payload()

    assert http_status == 503
    assert payload["checks"]["celery_beat"] == "error"
    assert "celery_beat" in {dep["name"] for dep in payload["dependencies"]}

    # ... and stopped ticking after a healthy phase (stale timestamp).
    stale = time.time() - (heartbeat.HEARTBEAT_STALE_AFTER_SECONDS + 60)
    cache.set(heartbeat.HEARTBEAT_CACHE_KEY, stale, timeout=None)

    payload, http_status = health._readiness_payload()

    assert http_status == 503
    assert payload["checks"]["celery_beat"] == "error"


# ---------------------------------------------------------------------------
# Deploy contract: the queue and the scheduler class must reach the container
# ---------------------------------------------------------------------------


def _worker_commands() -> dict[str, str]:
    """Every shipped worker command line, keyed by the file it comes from."""
    commands: dict[str, str] = {}
    for path in (_DEPLOY_COMPOSE, _DEV_OVERRIDE_COMPOSE):
        if path.is_file():
            commands[path.name] = _load_yaml(path)["services"]["celery"]["command"]
    if _CI_WORKFLOW.is_file():
        for line in _CI_WORKFLOW.read_text(encoding="utf-8").splitlines():
            if "celery -A reqogniloom worker" in line:
                commands[_CI_WORKFLOW.name] = line
    return commands


def test_2295_every_worker_command_consumes_the_embedding_queue() -> None:
    """Routing to a queue no worker consumes would silently stop embeddings."""
    commands = _worker_commands()
    if not commands:
        pytest.skip("deploy/ + .github/ not mounted — host/CI-checkout-only guard")

    missing = sorted(
        name
        for name, command in commands.items()
        if "-Q" not in command or "embedding" not in command.split("-Q", 1)[1]
    )

    assert missing == [], (
        "these worker commands do not consume the `embedding` queue, so every "
        f"routed application.embed_rows message would never run: {missing}"
    )


def test_2295_deploy_beat_does_not_override_the_scheduler_setting() -> None:
    """``--scheduler`` on the beat command would bypass the heartbeat hook."""
    if not _DEPLOY_COMPOSE.is_file():
        pytest.skip("deploy/ not mounted — host/CI-checkout-only guard")

    beat_command = _load_yaml(_DEPLOY_COMPOSE)["services"]["celery-beat"]["command"]

    assert "--scheduler" not in beat_command, (
        "a `--scheduler` flag on the beat command overrides "
        "CELERY_BEAT_SCHEDULER and silently drops "
        "admin_ops.beat_scheduler.HeartbeatDatabaseScheduler — the class that "
        "writes the celery_beat heartbeat (issue #2295)"
    )
