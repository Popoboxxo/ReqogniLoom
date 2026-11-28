"""Change-impact run retention/GC (plan S7.9, spec §4.2.3/§5.2).

The purge rule under test (documented in
``application.change_impact_retention``): a run is deleted only when **both**
bounds allow it — it is beyond the newest ``keep_last`` runs of its change
request **and** older than the TTL — and nothing protects it (``pinned``,
``summary_run_id``, ``truncation_waiver_run_id``, ``inherited_from_run_id``, a
decided finding, a chain override or a chain decision).

The tests call ``purge_runs`` directly (no Celery round-trip) and assert on the
real rows, so "kept" and "deleted" are observed, not just counted.
"""
from __future__ import annotations

import uuid
from datetime import timedelta

import pytest
from django.utils import timezone

from application.change_impact_retention import purge_runs
from application.models import (
    ChangeImpactChain,
    ChangeImpactFinding,
    ChangeImpactRun,
    ChangeRequest,
)
from persistence.models import Tenant
from persistence.tenancy import TenantContext
from persistence.tests.factories import make_user, make_workspace

pytestmark = pytest.mark.django_db


def _tenant(name: str) -> Tenant:
    return Tenant.objects.create(
        name=f"{name}-{uuid.uuid4().hex[:8]}",
        slug=f"{name}-{uuid.uuid4().hex[:8]}",
        is_active=True,
    )


@pytest.fixture
def tenant() -> Tenant:
    tenant = _tenant("rt")
    TenantContext.set_tenant(tenant.id)
    try:
        yield tenant
    finally:
        TenantContext.clear_tenant()


@pytest.fixture
def cr(tenant: Tenant) -> ChangeRequest:
    workspace = make_workspace(tenant, name="Retention WS")
    return ChangeRequest.objects.create(
        tenant=tenant, workspace_id=workspace.id, title="Retention CR"
    )


def _days_ago(days: int):
    return timezone.now() - timedelta(days=days)


def _run(tenant, cr, *, age_days: int, **extra) -> ChangeImpactRun:
    """Create a completed run ``age_days`` old (creation order == age order)."""
    run = ChangeImpactRun.objects.create(
        tenant=tenant,
        change_request=cr,
        workspace_id=cr.workspace_id,
        status=ChangeImpactRun.Status.COMPLETED,
        graph_fingerprint=uuid.uuid4().hex,
        finished_at=timezone.now(),
        **extra,
    )
    ChangeImpactRun.objects.filter(id=run.id).update(created_at=_days_ago(age_days))
    run.refresh_from_db()
    return run


def _finding(tenant, run, *, artifact_id: str | None = None, **extra):
    return ChangeImpactFinding.objects.create(
        tenant=tenant,
        run=run,
        artifact_id=artifact_id or str(uuid.uuid4()),
        entity_type="Requirement",
        hop_distance=1,
        weight="0.5000",
        severity=ChangeImpactFinding.Severity.WARNING,
        origin=ChangeImpactFinding.Origin.DETERMINISTIC,
        **extra,
    )


def _chain(tenant, finding, **extra):
    path = [
        {
            "artifact_id": finding.artifact_id,
            "link_id": str(uuid.uuid4()),
            "link_type": "derives-from",
            "direction": "downstream",
            "suspect": False,
            "weight": "0.5000",
        }
    ]
    return ChangeImpactChain.objects.create(
        tenant=tenant,
        finding=finding,
        root_artifact_id=str(uuid.uuid4()),
        path_hash=uuid.uuid4().hex,
        path=path,
        hop_distance=1,
        weight="0.5000",
        origin=ChangeImpactChain.Origin.DETERMINISTIC,
        **extra,
    )


def _ids(runs) -> set:
    return {run.id for run in runs}


def _survivors(cr) -> set:
    return set(
        ChangeImpactRun.objects.filter(change_request_id=cr.id).values_list(
            "id", flat=True
        )
    )


# ---------------------------------------------------------------------------
# keep-last bound
# ---------------------------------------------------------------------------


def test_keeps_the_newest_n_and_deletes_the_older_ones(tenant, cr) -> None:
    """Beyond keep_last AND beyond the TTL ⇒ deleted; the newest N survive."""
    runs = [_run(tenant, cr, age_days=age) for age in range(5, 0, -1)]

    summary = purge_runs(keep_last=3, ttl_days=1)

    assert summary["runs"] == 2
    assert _survivors(cr) == _ids(runs[-3:])
    assert summary["kept_recent"] == 3


def test_a_run_beyond_keep_last_but_inside_the_ttl_is_kept(tenant, cr) -> None:
    """Both bounds are conjunctive: recent age alone protects the run."""
    _run(tenant, cr, age_days=3)
    _run(tenant, cr, age_days=2)
    _run(tenant, cr, age_days=1)

    summary = purge_runs(keep_last=1, ttl_days=90)

    assert summary["runs"] == 0
    assert len(_survivors(cr)) == 3
    assert summary["kept_fresh"] == 2


def test_ttl_boundary_is_strictly_older_than(tenant, cr) -> None:
    """Exactly at the cutoff is not "older than the TTL": the run stays.

    Deterministic because the TTL reference instant is passed in explicitly and
    the three runs are one day apart (``created_at`` alone decides the order).
    """
    now = timezone.now()
    fresh = _run(tenant, cr, age_days=9)
    boundary = _run(tenant, cr, age_days=10)
    ChangeImpactRun.objects.filter(id=boundary.id).update(
        created_at=now - timedelta(days=10)
    )
    older = _run(tenant, cr, age_days=11)

    summary = purge_runs(now=now, keep_last=1, ttl_days=10)

    survivors = _survivors(cr)
    assert summary["runs"] == 1
    assert fresh.id in survivors
    assert boundary.id in survivors
    assert older.id not in survivors


# ---------------------------------------------------------------------------
# protections
# ---------------------------------------------------------------------------


def test_pinned_run_is_never_deleted(tenant, cr) -> None:
    """Beyond keep_last and older than the TTL — only the pin saves it."""
    oldest = _run(tenant, cr, age_days=400, pinned=True)
    victim = _run(tenant, cr, age_days=397)
    _run(tenant, cr, age_days=396)
    _run(tenant, cr, age_days=395)

    summary = purge_runs(keep_last=2, ttl_days=180)

    survivors = _survivors(cr)
    assert summary["runs"] == 1
    assert oldest.id in survivors
    assert victim.id not in survivors
    assert summary["kept_protected"] == 1


def test_run_referenced_by_summary_run_id_is_kept(tenant, cr) -> None:
    referenced = _run(tenant, cr, age_days=400)
    ChangeRequest.objects.filter(id=cr.id).update(summary_run_id=referenced.id)
    victim = _run(tenant, cr, age_days=397)
    _run(tenant, cr, age_days=396)
    _run(tenant, cr, age_days=395)

    summary = purge_runs(keep_last=2, ttl_days=180)

    survivors = _survivors(cr)
    assert summary["runs"] == 1
    assert referenced.id in survivors
    assert victim.id not in survivors


def test_run_referenced_by_truncation_waiver_run_id_is_kept(tenant, cr) -> None:
    referenced = _run(tenant, cr, age_days=400)
    ChangeRequest.objects.filter(id=cr.id).update(
        truncation_waiver_run_id=referenced.id
    )
    victim = _run(tenant, cr, age_days=397)
    _run(tenant, cr, age_days=396)
    _run(tenant, cr, age_days=395)

    summary = purge_runs(keep_last=2, ttl_days=180)

    survivors = _survivors(cr)
    assert summary["runs"] == 1
    assert referenced.id in survivors
    assert victim.id not in survivors


@pytest.mark.parametrize("carrier", ["finding", "chain"])
def test_run_referenced_by_inherited_from_run_id_is_kept(tenant, cr, carrier) -> None:
    """A carried-over disposition names its source run; that run is evidence."""
    old = _run(tenant, cr, age_days=400)
    victim = _run(tenant, cr, age_days=397)
    _run(tenant, cr, age_days=396)
    current = _run(tenant, cr, age_days=395)
    finding = _finding(
        tenant, current, disposition=ChangeImpactFinding.Disposition.ACCEPTED
    )
    if carrier == "finding":
        ChangeImpactFinding.objects.filter(id=finding.id).update(
            inherited_from_run_id=old.id
        )
    else:
        chain = _chain(tenant, finding)
        ChangeImpactChain.objects.filter(id=chain.id).update(
            inherited_from_run_id=old.id
        )

    summary = purge_runs(keep_last=2, ttl_days=180)

    survivors = _survivors(cr)
    assert summary["runs"] == 1
    assert old.id in survivors
    assert victim.id not in survivors


def test_run_with_a_decided_finding_is_kept(tenant, cr) -> None:
    decided = _run(tenant, cr, age_days=400)
    finding = _finding(tenant, decided)
    ChangeImpactFinding.objects.filter(id=finding.id).update(
        disposition=ChangeImpactFinding.Disposition.ACCEPTED
    )
    victim = _run(tenant, cr, age_days=397)
    _run(tenant, cr, age_days=396)
    _run(tenant, cr, age_days=395)

    summary = purge_runs(keep_last=2, ttl_days=180)

    survivors = _survivors(cr)
    assert summary["runs"] == 1
    assert decided.id in survivors
    assert victim.id not in survivors


def test_run_with_a_decided_finding_is_kept_when_only_decided_by_is_set(
    tenant, cr
) -> None:
    """``decided_by`` alone (disposition still ``open``) is a decision too."""
    decided = _run(tenant, cr, age_days=400)
    finding = _finding(tenant, decided)
    ChangeImpactFinding.objects.filter(id=finding.id).update(
        decided_by=make_user(tenant),
        decided_at=timezone.now(),
    )
    victim = _run(tenant, cr, age_days=397)
    _run(tenant, cr, age_days=396)
    _run(tenant, cr, age_days=395)

    summary = purge_runs(keep_last=2, ttl_days=180)

    survivors = _survivors(cr)
    assert summary["runs"] == 1
    assert decided.id in survivors
    assert victim.id not in survivors


def test_run_with_a_chain_override_is_kept(tenant, cr) -> None:
    overridden = _run(tenant, cr, age_days=400)
    finding = _finding(tenant, overridden)
    chain = _chain(tenant, finding)
    ChangeImpactChain.objects.filter(id=chain.id).update(
        disposition=ChangeImpactChain.Disposition.ACCEPTED
    )
    victim = _run(tenant, cr, age_days=397)
    _run(tenant, cr, age_days=396)
    _run(tenant, cr, age_days=395)

    summary = purge_runs(keep_last=2, ttl_days=180)

    survivors = _survivors(cr)
    assert summary["runs"] == 1
    assert overridden.id in survivors
    assert victim.id not in survivors


# ---------------------------------------------------------------------------
# cascade, counters, idempotency, tenant isolation
# ---------------------------------------------------------------------------


def test_cascade_removes_findings_and_chains_and_counts_them(tenant, cr) -> None:
    doomed = _run(tenant, cr, age_days=400)
    finding_one = _finding(tenant, doomed)
    finding_two = _finding(tenant, doomed)
    _chain(tenant, finding_one)
    _chain(tenant, finding_one)
    _chain(tenant, finding_two)
    _run(tenant, cr, age_days=399)
    _run(tenant, cr, age_days=398)

    summary = purge_runs(keep_last=2, ttl_days=180)

    assert summary["runs"] == 1
    assert summary["findings"] == 2
    assert summary["chains"] == 3
    assert not ChangeImpactFinding.objects.filter(run_id=doomed.id).exists()
    assert not ChangeImpactChain.objects.filter(
        finding_id__in=[finding_one.id, finding_two.id]
    ).exists()
    # The surviving runs keep their own (empty) child sets.
    assert ChangeImpactFinding.objects.filter(run__change_request_id=cr.id).count() == 0


def test_second_run_is_a_no_op(tenant, cr) -> None:
    for age in (400, 399, 398):
        _run(tenant, cr, age_days=age)

    first = purge_runs(keep_last=2, ttl_days=180)
    second = purge_runs(keep_last=2, ttl_days=180)

    assert first["runs"] == 1
    assert second["runs"] == 0
    assert second["findings"] == 0
    assert second["chains"] == 0
    assert second["candidates"] == 0


def test_disabled_flag_makes_the_purge_a_no_op(tenant, cr, settings) -> None:
    """``CHANGE_IMPACT_RETENTION_ENABLED=false`` deletes nothing."""
    settings.CHANGE_IMPACT_RETENTION_ENABLED = False
    for age in (400, 399, 398):
        _run(tenant, cr, age_days=age)

    summary = purge_runs(keep_last=1, ttl_days=180)

    assert summary["enabled"] is False
    assert summary["runs"] == 0
    assert len(_survivors(cr)) == 3


def test_a_second_tenant_is_untouched(tenant, cr) -> None:
    other_tenant = _tenant("rt-other")
    other_cr = None
    other_runs = []
    TenantContext.set_tenant(other_tenant.id)
    try:
        workspace = make_workspace(other_tenant, name="Other WS")
        other_cr = ChangeRequest.objects.create(
            tenant=other_tenant,
            workspace_id=workspace.id,
            title="Other CR",
        )
        other_runs = [_run(other_tenant, other_cr, age_days=age) for age in (400, 399)]
    finally:
        TenantContext.set_tenant(tenant.id)

    _run(tenant, cr, age_days=400)
    _run(tenant, cr, age_days=399)

    summary = purge_runs(keep_last=1, ttl_days=180)

    assert summary["runs"] == 2  # one per tenant
    assert summary["tenants"] >= 2
    TenantContext.set_tenant(other_tenant.id)
    try:
        remaining = set(
            ChangeImpactRun.objects.filter(change_request_id=other_cr.id).values_list(
                "id", flat=True
            )
        )
    finally:
        TenantContext.set_tenant(tenant.id)
    # The second tenant keeps its own newest run; only its older run went.
    assert len(remaining) == 1
    assert remaining.issubset(_ids(other_runs))
