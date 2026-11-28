"""Concurrency of change-impact analysis (plan S4.7, race row).

Two properties are pinned here, both on real committed rows and real
cross-connection lock contention (``transaction=True`` is mandatory, not
cosmetic: under the default fixture every writer would share one outer
transaction and the test would pass vacuously):

* **Two parallel ``analyze`` calls yield exactly one run.** The partial UNIQUE
  ``(change_request, graph_fingerprint)`` is the durable anchor; the
  transaction-scoped advisory lock over the change-request UUID turns the race
  into a deterministic *reuse* instead of an ``IntegrityError``. Both callers
  must therefore succeed and both must come back with the same run.
* **``analyze`` racing ``submit`` neither double-analyses nor deadlocks.**
  ``submit`` runs the policy's ``on_submit`` analysis in its own transaction
  before the transition; the manual run shares the same advisory lock, so the
  two serialise and the second one reuses the first one's run. A second
  completed run for the same graph would be a silent double-cost and a
  divergent gate verdict.
"""
from __future__ import annotations

import threading
from typing import Callable

import pytest
from django.db import close_old_connections

from application.change_impact_engine import ChangeImpactEngine
from application.change_request_service import ChangeRequestService
from application.models import ChangeImpactRun, ChangeRequestAffectedItem
from auth_tenancy.models import PREFERENCE_SCOPE_WORKSPACE, PreferenceValue
from persistence.tenancy import TenantContext

from ._change_impact_gate_helpers import gate_env


def _run_in_thread(
    tenant_id,
    name: str,
    body: Callable[[], str],
    outcomes: dict,
    lock: threading.Lock,
    barrier: threading.Barrier,
) -> None:
    """Run *body* on its own connection after the shared start barrier."""
    close_old_connections()
    try:
        TenantContext.set_tenant(tenant_id)
        barrier.wait(timeout=10)
        outcome = f"ok:{body()}"
    except Exception as exc:  # noqa: BLE001 — the outcome is the assertion input
        outcome = f"error:{type(exc).__name__}: {exc}"
    finally:
        with lock:
            outcomes[name] = outcome
        TenantContext.clear_tenant()
        close_old_connections()


def _race(tenant_id, workers: dict[str, Callable[[], str]]) -> dict[str, str]:
    outcomes: dict[str, str] = {}
    lock = threading.Lock()
    barrier = threading.Barrier(len(workers), timeout=10)
    threads = [
        threading.Thread(
            target=_run_in_thread,
            args=(tenant_id, name, body, outcomes, lock, barrier),
            name=name,
        )
        for name, body in workers.items()
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=120)
    assert not any(t.is_alive() for t in threads), "worker thread did not finish"
    return outcomes


@pytest.mark.django_db(transaction=True)
def test_two_parallel_analyses_yield_exactly_one_run() -> None:
    with gate_env() as env:
        engine = ChangeImpactEngine()

        def _analyze() -> str:
            return str(engine.analyze(env.cr.id, env.ctx).id)

        outcomes = _race(env.tenant.id, {"a": _analyze, "b": _analyze})

        assert outcomes["a"].startswith("ok:"), outcomes
        assert outcomes["b"].startswith("ok:"), outcomes
        # Both callers see the same run — the loser reused the winner's row.
        assert outcomes["a"] == outcomes["b"], outcomes

        runs = ChangeImpactRun.objects.filter(change_request_id=env.cr.id)
        assert runs.count() == 1, [str(run.id) for run in runs]
        assert runs.get().status == ChangeImpactRun.Status.COMPLETED


@pytest.mark.django_db(transaction=True)
def test_analyze_and_submit_do_not_double_analyze_or_deadlock() -> None:
    with gate_env(tier="extended") as env:
        PreferenceValue.objects.create(
            tenant_id=env.tenant.id,
            scope=PREFERENCE_SCOPE_WORKSPACE,
            key="change_impact.trigger",
            value="on_submit",
            workspace=env.workspace,
        )
        # The gate requires a change set; one affected item is enough.
        from persistence.tests.factories import make_requirement

        root = make_requirement(env.workspace, title="race root")
        ChangeRequestAffectedItem.objects.create(
            tenant=env.tenant,
            change_request=env.cr,
            item_id=str(root.artifact_id),
            change_action="modify",
        )
        engine = ChangeImpactEngine()
        service = ChangeRequestService()

        def _analyze() -> str:
            return str(engine.analyze(env.cr.id, env.ctx).id)

        def _submit() -> str:
            service.transition_status(
                env.cr.id, "submitted", env.ctx, change_reason="submit it"
            )
            return "submitted"

        outcomes = _race(
            env.tenant.id, {"analyze": _analyze, "submit": _submit}
        )

        assert outcomes["analyze"].startswith("ok:"), outcomes
        assert outcomes["submit"].startswith("ok:"), outcomes

        runs = ChangeImpactRun.objects.filter(change_request_id=env.cr.id)
        assert runs.count() == 1, [str(run.id) for run in runs]
        assert runs.get().status == ChangeImpactRun.Status.COMPLETED
        assert runs.get().trigger in {"manual", "on_submit"}
