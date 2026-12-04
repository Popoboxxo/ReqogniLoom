"""Asynchronous change-impact execution (plan S4.8).

Contract under test:

* ``async_requested=True`` answers the ``pending`` placeholder **immediately**;
  the Celery task fills that very row (``running`` + ``heartbeat_at`` ->
  ``completed`` + summary), so the caller polls the id it already holds and the
  change request ends with exactly **one** run.
* A failure inside the worker is terminal: the run is ``failed`` with the error
  text (never stuck ``running``), which is what keeps the gate readable.
* The size heuristic dispatches without the flag once the workspace is larger
  than the effective ``max_nodes`` ceiling; a small workspace keeps the
  synchronous path (that behaviour is also covered by the existing manual
  analyze suites and asserted here once for symmetry).

The Celery task runs eagerly (``CELERY_TASK_ALWAYS_EAGER`` in
``settings_test``); ``django_capture_on_commit_callbacks(execute=True)`` fires
the ``transaction.on_commit`` dispatch inside the test's transaction.
"""
from __future__ import annotations

import uuid
from typing import Any

import pytest
from django.core.cache import cache

from application.change_impact_analyze_service import ChangeImpactAnalyzeService
from application.models import (
    ChangeImpactRun,
    ChangeRequest,
    ChangeRequestAffectedItem,
)
from auth_tenancy.models import PREFERENCE_SCOPE_WORKSPACE, PreferenceValue
from persistence.models import Artifact, Tenant, TraceLink, Workspace
from persistence.tests.factories import (
    editor_ctx,
    make_requirement,
    make_workspace,
)
from persistence.tenancy import TenantContext

pytestmark = pytest.mark.django_db


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _clear_cache():
    cache.clear()
    yield
    cache.clear()


@pytest.fixture
def tenant() -> Tenant:
    tenant = Tenant.objects.create(
        name=f"async-{uuid.uuid4().hex[:8]}",
        slug=f"async-{uuid.uuid4().hex[:8]}",
        is_active=True,
    )
    TenantContext.set_tenant(tenant.id)
    try:
        yield tenant
    finally:
        TenantContext.clear_tenant()


@pytest.fixture
def workspace(tenant: Tenant) -> Workspace:
    return make_workspace(tenant, name="Async WS")


def _set_policy(tenant: Tenant, workspace: Workspace, key: str, value: Any) -> None:
    PreferenceValue.objects.create(
        tenant_id=tenant.id,
        scope=PREFERENCE_SCOPE_WORKSPACE,
        key=key,
        value=value,
        workspace=workspace,
    )


@pytest.fixture
def graph(tenant: Tenant, workspace: Workspace):
    """One ``derives-from`` hop rooted at the change set."""
    root = make_requirement(workspace, title="root")
    first = make_requirement(workspace, title="hop 1")
    TraceLink.objects.create(
        tenant=tenant,
        source=first.artifact,
        target=root.artifact,
        link_type="derives-from",
    )
    cr = ChangeRequest.objects.create(
        tenant=tenant,
        workspace_id=workspace.id,
        title="Async CR",
        change_reason="async test",
    )
    ChangeRequestAffectedItem.objects.create(
        tenant=tenant, change_request=cr, item_id=str(root.artifact_id)
    )
    return cr, root, first


def _service() -> ChangeImpactAnalyzeService:
    return ChangeImpactAnalyzeService()


# ---------------------------------------------------------------------------
# Happy path
# ---------------------------------------------------------------------------


def test_async_request_answers_pending_and_the_worker_completes_it(
    tenant, workspace, graph, django_capture_on_commit_callbacks
) -> None:
    cr, _root, first = graph
    ctx = editor_ctx(tenant, workspace)

    with django_capture_on_commit_callbacks(execute=True):
        payload = _service().analyze(cr.id, ctx, async_requested=True)

    # The transport answer is the placeholder, not a finished verdict.
    assert payload["run"]["status"] == "pending"
    assert payload["async"] == {
        "dispatched": True,
        "run_id": payload["run"]["id"],
    }
    assert payload["findings"] == []
    assert payload["summary"] == {"present": False, "summary_run_id": None}

    run_id = payload["run"]["id"]
    run = ChangeImpactRun.objects.get(id=uuid.UUID(run_id))

    # The very same row carries the verdict — no second run.
    assert ChangeImpactRun.objects.filter(change_request_id=cr.id).count() == 1
    assert run.status == ChangeImpactRun.Status.COMPLETED
    assert run.started_at is not None
    assert run.finished_at is not None
    assert run.heartbeat_at is not None
    assert run.error == ""
    assert run.findings.count() == 1
    assert run.findings.get().artifact_id == str(first.artifact_id)

    # A completed run leaves the gate summary behind (S4.5 check 6).
    cr.refresh_from_db(fields=["impact_summary", "summary_run_id"])
    assert cr.summary_run_id == run.id
    assert cr.impact_summary.strip()


def test_a_small_workspace_stays_synchronous(tenant, workspace, graph) -> None:
    cr, _root, first = graph
    ctx = editor_ctx(tenant, workspace)

    payload = _service().analyze(cr.id, ctx)

    assert payload["run"]["status"] == "completed"
    assert "async" not in payload
    assert [f["artifact_id"] for f in payload["findings"]] == [
        str(first.artifact_id)
    ]


# ---------------------------------------------------------------------------
# Failure path
# ---------------------------------------------------------------------------


def test_a_worker_failure_finishes_the_run_failed_with_its_error(
    tenant, workspace, graph, monkeypatch, django_capture_on_commit_callbacks
) -> None:
    cr, _root, _first = graph
    ctx = editor_ctx(tenant, workspace)

    def _boom(self, *args, **kwargs):
        raise RuntimeError("graph walk exploded")

    monkeypatch.setattr(
        "application.change_impact_async.ChangeImpactEngine.analyze", _boom
    )

    with django_capture_on_commit_callbacks(execute=True):
        payload = _service().analyze(cr.id, ctx, async_requested=True)

    run = ChangeImpactRun.objects.get(id=uuid.UUID(payload["run"]["id"]))
    assert run.status == ChangeImpactRun.Status.FAILED
    # BE-15: only the exception class is persisted (the raw text can carry SQL
    # fragments/provider details and is part of the client DTO); the full
    # message is logged.
    assert run.error == "RuntimeError"
    assert run.finished_at is not None
    assert run.findings.count() == 0


# ---------------------------------------------------------------------------
# Size heuristic
# ---------------------------------------------------------------------------


def test_a_workspace_above_the_node_ceiling_dispatches_without_the_flag(
    tenant, workspace, graph
) -> None:
    cr, _root, _first = graph
    ctx = editor_ctx(tenant, workspace)
    _set_policy(tenant, workspace, "change_impact.max_nodes", "100")

    Artifact.objects.bulk_create(
        [
            Artifact(
                tenant=tenant, workspace=workspace, artifact_type="Requirement"
            )
            for _ in range(120)
        ]
    )

    payload = _service().analyze(cr.id, ctx)

    assert payload["run"]["status"] == "pending"
    assert payload["async"]["dispatched"] is True
    run = ChangeImpactRun.objects.get(id=uuid.UUID(payload["run"]["id"]))
    assert run.status == ChangeImpactRun.Status.PENDING
    # No findings were written by the request thread.
    assert run.findings.count() == 0
