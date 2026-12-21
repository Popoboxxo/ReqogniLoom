"""Issue #2588: ``/health/ready`` must expose stale-claim reclaims.

The poller reclaims an outbox row whose claim lease expired before its worker
wrote an outcome back — the worker died mid-dispatch. That is *not* a publish
failure, but the pre-#2588 code charged it to the publish-retry budget, so five
worker deaths (a deploy, a restart storm) dead-lettered 272 deliverable events
with a message that read like a poison-message verdict.

These tests pin the visibility half of the fix:

* a reclaim is counted (``application.event_bus_metrics``) and published as
  ``advisory.outbox_reclaims`` with the decay window beside it, so the number is
  never read out of context;
* **repeated** reclaims (at or above ``RECLAIM_ADVISORY_THRESHOLD``) raise an
  advisory warning whose text says what a reclaim is (a lost worker) and what it
  is not (a poison event), because an operator reading ``outbox_dlq`` growth
  cannot tell those apart from the number alone — while a single reclaim stays
  visible as the number and as a poller WARNING, without moving the endpoint's
  status;
* a missing/unreadable counter degrades to a warning string, never to a crash or
  a fake ``0``;
* the whole block stays advisory: it never becomes a ``checks`` entry and never
  changes the HTTP status.
"""
from __future__ import annotations

import pytest
from django.core.cache import cache
from django.test import Client

from application import event_bus_metrics
from reqogniloom.health import _advisory_outbox_reclaims

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _clean_reclaim_counter():
    """Every test starts and ends with the counter key absent."""
    cache.delete(event_bus_metrics.RECLAIM_TOTAL_KEY)
    yield
    cache.delete(event_bus_metrics.RECLAIM_TOTAL_KEY)


def _ready(monkeypatch: pytest.MonkeyPatch):
    """GET /health/ready with the mandatory probes stubbed as healthy."""
    from reqogniloom import health

    monkeypatch.setattr(
        health,
        "_run_required_checks",
        lambda: {name: "ok" for name in health._REQUIRED_CHECK_NAMES},
    )
    # Keeps the advisory path DB-free for the parts this test does not cover.
    monkeypatch.setattr(health, "_embedding_dimension_mismatches", lambda: [])
    return Client().get("/health/ready")


def test_reclaim_advisory_publishes_the_count_and_its_window(monkeypatch):
    monkeypatch.setattr(
        "application.event_bus_metrics.reclaim_count",
        lambda: event_bus_metrics.RECLAIM_ADVISORY_THRESHOLD,
    )
    advisory: dict[str, str] = {}
    warnings: list[str] = []

    _advisory_outbox_reclaims(advisory, warnings)

    assert advisory["outbox_reclaims"] == str(
        event_bus_metrics.RECLAIM_ADVISORY_THRESHOLD
    )
    assert advisory["outbox_reclaim_window_seconds"] == str(
        event_bus_metrics.counter_window_seconds()
    ), "the count must never be published without its decay window"
    assert warnings, "repeated reclaims must raise an operator warning"
    assert "outbox_reclaims" in warnings[0]
    assert "not at a poison event" in warnings[0], (
        "the warning must distinguish a lost worker from a poison event"
    )


def test_a_single_reclaim_is_counted_but_does_not_escalate(monkeypatch):
    """One lost worker is a log line, not a degraded growth signal (#2588)."""
    assert event_bus_metrics.RECLAIM_ADVISORY_THRESHOLD > 1
    monkeypatch.setattr("application.event_bus_metrics.reclaim_count", lambda: 1)
    advisory: dict[str, str] = {}
    warnings: list[str] = []

    _advisory_outbox_reclaims(advisory, warnings)

    assert advisory["outbox_reclaims"] == "1"
    assert warnings == []


def test_reclaim_advisory_is_quiet_while_zero(monkeypatch):
    monkeypatch.setattr("application.event_bus_metrics.reclaim_count", lambda: 0)
    advisory: dict[str, str] = {}
    warnings: list[str] = []

    _advisory_outbox_reclaims(advisory, warnings)

    assert advisory["outbox_reclaims"] == "0"
    assert warnings == []


def test_reclaim_advisory_degrades_when_the_counter_is_unavailable(monkeypatch):
    def _unavailable() -> int:
        raise RuntimeError("cache down")

    monkeypatch.setattr(
        "application.event_bus_metrics.reclaim_count", _unavailable
    )
    advisory: dict[str, str] = {}
    warnings: list[str] = []

    _advisory_outbox_reclaims(advisory, warnings)

    assert "outbox_reclaims" not in advisory
    assert warnings == ["outbox-reclaim counter unavailable"]


def test_ready_exposes_reclaims_from_the_real_counter(monkeypatch):
    """End to end: the counter the poller bumps is the value an operator reads."""
    for _ in range(event_bus_metrics.RECLAIM_ADVISORY_THRESHOLD):
        event_bus_metrics.record_reclaim("RequirementUpdated")

    response = _ready(monkeypatch)
    body = response.json()

    assert response.status_code == 200, "an advisory must never fail readiness"
    assert body["status"] == "warning"
    assert body["advisory"]["outbox_reclaims"] == str(
        event_bus_metrics.RECLAIM_ADVISORY_THRESHOLD
    )
    assert any("outbox_reclaims" in warning for warning in body["warnings"])
    assert not set(body["advisory"]) & set(body["checks"])
