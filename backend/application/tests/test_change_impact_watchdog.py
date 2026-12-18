"""Change-impact watchdog (plan S4.8 / S4.7).

Spec §4.2.3: a run left ``pending``/``running`` past a bounded timeout is marked
``failed`` with ``error="timeout"``. Liveness is the most recent of
``heartbeat_at``/``started_at``/``created_at``, so a run that waited in the queue
or is still heartbeating is never killed for the age of its row alone (H-87).
Without the sweep an orphaned ``pending`` row blocks both the gate and the
idempotency unique forever — the reason the plan extends the watchdog to
``pending`` and not just ``running``.

``pinned``/``forced`` is deliberately **not** an exemption: pinning protects a
run from retention (deletion), never from a timeout. A hung run has no verdict
to protect, and leaving it ``running`` would keep the gate blocked.
"""
from __future__ import annotations

import uuid
from datetime import timedelta

import pytest
from django.utils import timezone

from application.change_impact_async import (
    WATCHDOG_TIMEOUT_ERROR,
    WATCHDOG_TIMEOUT_MINUTES,
    sweep_stale_runs,
)
from application.models import ChangeImpactRun, ChangeRequest
from persistence.models import Tenant
from persistence.tests.factories import make_workspace
from persistence.tenancy import TenantContext

pytestmark = pytest.mark.django_db


@pytest.fixture
def tenant() -> Tenant:
    tenant = Tenant.objects.create(
        name=f"wd-{uuid.uuid4().hex[:8]}",
        slug=f"wd-{uuid.uuid4().hex[:8]}",
        is_active=True,
    )
    TenantContext.set_tenant(tenant.id)
    try:
        yield tenant
    finally:
        TenantContext.clear_tenant()


@pytest.fixture
def cr(tenant: Tenant) -> ChangeRequest:
    workspace = make_workspace(tenant, name="Watchdog WS")
    return ChangeRequest.objects.create(
        tenant=tenant, workspace_id=workspace.id, title="Watchdog CR"
    )


def _run(tenant, cr, *, status, age_minutes, **extra) -> ChangeImpactRun:
    terminal = status in {
        ChangeImpactRun.Status.COMPLETED,
        ChangeImpactRun.Status.FAILED,
    }
    if terminal and "finished_at" not in extra:
        # The model's CHECK constraints require a finished timestamp (and the
        # error text for `failed`) on a terminal run.
        extra["finished_at"] = timezone.now()
    if status == ChangeImpactRun.Status.FAILED and "error" not in extra:
        extra["error"] = "earlier failure"
    run = ChangeImpactRun.objects.create(
        tenant=tenant,
        change_request=cr,
        workspace_id=cr.workspace_id,
        status=status,
        graph_fingerprint=uuid.uuid4().hex,
        **extra,
    )
    ChangeImpactRun.objects.filter(id=run.id).update(
        created_at=timezone.now() - timedelta(minutes=age_minutes)
    )
    run.refresh_from_db()
    return run


@pytest.mark.parametrize(
    "status",
    [ChangeImpactRun.Status.PENDING, ChangeImpactRun.Status.RUNNING],
)
def test_a_run_older_than_the_timeout_is_failed_with_timeout(
    tenant, cr, status
) -> None:
    run = _run(tenant, cr, status=status, age_minutes=WATCHDOG_TIMEOUT_MINUTES + 1)

    counts = sweep_stale_runs()

    assert counts["swept"] == 1
    run.refresh_from_db()
    assert run.status == ChangeImpactRun.Status.FAILED
    assert run.error == WATCHDOG_TIMEOUT_ERROR
    assert run.finished_at is not None


@pytest.mark.parametrize(
    "status",
    [ChangeImpactRun.Status.PENDING, ChangeImpactRun.Status.RUNNING],
)
def test_a_fresh_run_is_left_untouched(tenant, cr, status) -> None:
    run = _run(tenant, cr, status=status, age_minutes=1)

    counts = sweep_stale_runs()

    assert counts["swept"] == 0
    run.refresh_from_db()
    assert run.status == status
    assert run.error == ""
    assert run.finished_at is None


@pytest.mark.parametrize(
    "liveness",
    [{"started_at": timezone.now()}, {"heartbeat_at": timezone.now()}],
)
def test_a_healthy_run_with_an_old_row_is_not_swept(tenant, cr, liveness) -> None:
    """H-87: liveness beats row age.

    A run that waited in the queue (old ``created_at``) but only started
    recently, or a long-running run that keeps heartbeating, is healthy and
    must never be failed by the watchdog.
    """
    run = _run(
        tenant,
        cr,
        status=ChangeImpactRun.Status.RUNNING,
        age_minutes=WATCHDOG_TIMEOUT_MINUTES + 30,
        **liveness,
    )

    counts = sweep_stale_runs()

    assert counts["swept"] == 0
    run.refresh_from_db()
    assert run.status == ChangeImpactRun.Status.RUNNING
    assert run.finished_at is None


def test_a_run_whose_heartbeat_stopped_is_swept(tenant, cr) -> None:
    """A stale heartbeat is the signal the watchdog acts on."""
    run = _run(
        tenant,
        cr,
        status=ChangeImpactRun.Status.RUNNING,
        age_minutes=WATCHDOG_TIMEOUT_MINUTES + 5,
        started_at=timezone.now() - timedelta(minutes=WATCHDOG_TIMEOUT_MINUTES + 5),
        heartbeat_at=timezone.now() - timedelta(minutes=WATCHDOG_TIMEOUT_MINUTES + 5),
    )

    counts = sweep_stale_runs()

    assert counts["swept"] == 1
    run.refresh_from_db()
    assert run.status == ChangeImpactRun.Status.FAILED
    assert run.error == WATCHDOG_TIMEOUT_ERROR


def test_a_pinned_and_forced_run_is_swept_too(tenant, cr) -> None:
    """Pinning protects retention, not timeouts (documented rule)."""
    run = _run(
        tenant,
        cr,
        status=ChangeImpactRun.Status.RUNNING,
        age_minutes=WATCHDOG_TIMEOUT_MINUTES + 5,
        pinned=True,
        forced=True,
    )

    counts = sweep_stale_runs()

    assert counts["swept"] == 1
    run.refresh_from_db()
    assert run.status == ChangeImpactRun.Status.FAILED
    assert run.error == WATCHDOG_TIMEOUT_ERROR
    # The pin itself survives, so retention still honours it.
    assert run.pinned is True


def test_terminal_runs_are_never_touched(tenant, cr) -> None:
    completed = _run(
        tenant,
        cr,
        status=ChangeImpactRun.Status.COMPLETED,
        age_minutes=WATCHDOG_TIMEOUT_MINUTES + 60,
    )
    failed = _run(
        tenant,
        cr,
        status=ChangeImpactRun.Status.FAILED,
        age_minutes=WATCHDOG_TIMEOUT_MINUTES + 60,
        error="earlier failure",
    )

    counts = sweep_stale_runs()

    assert counts["swept"] == 0
    completed.refresh_from_db()
    failed.refresh_from_db()
    assert completed.status == ChangeImpactRun.Status.COMPLETED
    assert failed.error == "earlier failure"


def test_the_timeout_is_configurable(tenant, cr) -> None:
    run = _run(tenant, cr, status=ChangeImpactRun.Status.RUNNING, age_minutes=5)

    counts = sweep_stale_runs(timeout_minutes=2)

    assert counts["swept"] == 1
    run.refresh_from_db()
    assert run.status == ChangeImpactRun.Status.FAILED
