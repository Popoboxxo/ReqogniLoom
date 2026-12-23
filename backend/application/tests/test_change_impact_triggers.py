"""Change-impact trigger completeness (plan S4.12).

The policy key ``change_impact.trigger`` decides *when* a run comes into
existence (spec §4.2.6); this suite pins the three seams that implement it:

* ``manual``/``on_submit`` never enqueue an ``on_write`` run — a CR save in such
  a workspace stays a plain save.
* ``on_write`` enqueues **one** run per change request and debounce window
  (60 s cache key), no matter how many field saves arrive; the CR write seam
  (``update_change_request``) is wired to that debounce, not to a per-save task.
* ``scheduled`` scans ``draft``/``submitted`` change requests whose latest run is
  missing, older than the workspace interval, or older than the change request's
  own last modification; a fresh run is left alone and the workspace's analyse
  budget bounds the batch.
* The async size heuristic honours the effective ``max_nodes`` ceiling instead of
  a hardcoded number.

Celery is eagerly configured, and ``run_change_impact_analysis.delay`` is
replaced by a recorder so the assertions count *dispatches* without running the
graph walk.
"""
from __future__ import annotations

import uuid
from datetime import timedelta
from typing import Any

import pytest
from django.core.cache import cache
from django.db import transaction
from django.utils import timezone

from application.change_impact_dispatch import (
    ON_WRITE_DEBOUNCE_KEY_TEMPLATE,
    maybe_enqueue_on_write_analysis,
    should_run_async,
)
from application.change_impact_scheduler import scan_workspace
from application.change_request_service import ChangeRequestService
from application.models import ChangeImpactRun, ChangeRequest, ChangeRequestAffectedItem
from application.change_impact_tasks import run_change_impact_analysis
from auth_tenancy.models import (
    PREFERENCE_SCOPE_WORKSPACE,
    ApiKey,
    PreferenceValue,
    UserRole,
)
from persistence.models import Artifact, Tenant, User, Workspace
from persistence.tests.factories import (
    editor_ctx,
    make_requirement,
    make_workspace,
)
from persistence.tenancy import TenantContext

pytestmark = pytest.mark.django_db


# ---------------------------------------------------------------------------
# Fixtures / helpers
# ---------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _clear_cache():
    cache.clear()
    yield
    cache.clear()


@pytest.fixture
def tenant() -> Tenant:
    tenant = Tenant.objects.create(
        name=f"trig-{uuid.uuid4().hex[:8]}",
        slug=f"trig-{uuid.uuid4().hex[:8]}",
        is_active=True,
    )
    TenantContext.set_tenant(tenant.id)
    try:
        yield tenant
    finally:
        TenantContext.clear_tenant()


@pytest.fixture
def workspace(tenant: Tenant) -> Workspace:
    return make_workspace(tenant, name="Trigger WS")


def _set_policy(tenant: Tenant, workspace: Workspace, key: str, value: Any) -> None:
    PreferenceValue.objects.update_or_create(
        tenant_id=tenant.id,
        scope=PREFERENCE_SCOPE_WORKSPACE,
        key=key,
        workspace=workspace,
        defaults={"value": value},
    )


def _make_cr(tenant: Tenant, workspace: Workspace) -> ChangeRequest:
    root = make_requirement(workspace, title="root")
    cr = ChangeRequest.objects.create(
        tenant=tenant, workspace_id=workspace.id, title="Trigger CR"
    )
    ChangeRequestAffectedItem.objects.create(
        tenant=tenant, change_request=cr, item_id=str(root.artifact_id)
    )
    return cr


def _make_workflow_cr(
    tenant: Tenant, workspace: Workspace, ctx: Any, title: str = "Scheduled CR"
) -> ChangeRequest:
    """Create a CR through the service so a ``WorkflowItemState`` exists.

    The scheduled scan selects ``draft``/``submitted`` through
    ``WorkflowItemState``, so a bare ``ChangeRequest.objects.create`` (no
    workflow row) would be invisible to it.
    """
    from workflow.services import create_default_workflow

    try:
        create_default_workflow(
            workspace_id=workspace.id,
            preset="ccb_approval",
            item_type="ChangeRequest",
            tenant_id=tenant.id,
        )
    except Exception:  # noqa: BLE001 — already provisioned for this workspace
        pass
    root = make_requirement(workspace, title=f"{title} root")
    cr = ChangeRequestService().create_change_request(
        workspace_id=workspace.id,
        title=title,
        ctx=ctx,
        change_reason="scheduled scan",
    )
    ChangeRequestAffectedItem.objects.create(
        tenant=tenant, change_request=cr, item_id=str(root.artifact_id)
    )
    return cr


@pytest.fixture
def dispatches(monkeypatch) -> list[dict[str, Any]]:
    """Record ``run_change_impact_analysis.delay`` calls instead of running."""
    calls: list[dict[str, Any]] = []

    def _record(**kwargs):
        calls.append(kwargs)

    monkeypatch.setattr(run_change_impact_analysis, "delay", _record)
    return calls


def _agent_key(
    tenant: Tenant, workspace: Workspace, *, scope: str = "write"
) -> ApiKey:
    suffix = uuid.uuid4().hex[:8]
    user = User.objects.create(
        username=f"impact-agent-{suffix}",
        email=f"impact-agent-{suffix}@example.com",
        tenant=tenant,
    )
    UserRole.objects.create(
        tenant=tenant, workspace=workspace, user=user, role="editor"
    )
    return ApiKey.objects.create(
        tenant=tenant,
        user=user,
        name="impact-scheduler-bot",
        key_hash=f"sha256p1:{uuid.uuid4().hex}",
        principal_type="agent",
        agent_label="Impact Scheduler",
        scope=scope,
    )


# ---------------------------------------------------------------------------
# manual / on_submit — no on_write dispatch
# ---------------------------------------------------------------------------


class TestOnWritePolicyGate:
    def test_the_default_manual_trigger_enqueues_nothing(
        self, tenant, workspace, dispatches
    ) -> None:
        cr = _make_cr(tenant, workspace)
        ctx = editor_ctx(tenant, workspace)

        assert maybe_enqueue_on_write_analysis(cr, ctx) is False
        assert dispatches == []
        assert ChangeImpactRun.objects.filter(change_request_id=cr.id).count() == 0

    def test_on_submit_does_not_enqueue_on_write(
        self, tenant, workspace, dispatches
    ) -> None:
        _set_policy(tenant, workspace, "change_impact.trigger", "on_submit")
        cr = _make_cr(tenant, workspace)
        ctx = editor_ctx(tenant, workspace)

        assert maybe_enqueue_on_write_analysis(cr, ctx) is False
        assert dispatches == []

    def test_scheduled_does_not_enqueue_on_write(
        self, tenant, workspace, dispatches
    ) -> None:
        _set_policy(tenant, workspace, "change_impact.trigger", "scheduled")
        cr = _make_cr(tenant, workspace)
        ctx = editor_ctx(tenant, workspace)

        assert maybe_enqueue_on_write_analysis(cr, ctx) is False
        assert dispatches == []


# ---------------------------------------------------------------------------
# on_write — one run per CR per debounce window
# ---------------------------------------------------------------------------


class TestOnWriteDebounce:
    def test_two_quick_writes_dispatch_one_run(
        self, tenant, workspace, dispatches, django_capture_on_commit_callbacks
    ) -> None:
        _set_policy(tenant, workspace, "change_impact.trigger", "on_write")
        cr = _make_cr(tenant, workspace)
        ctx = editor_ctx(tenant, workspace)

        with django_capture_on_commit_callbacks(execute=True):
            assert maybe_enqueue_on_write_analysis(cr, ctx) is True
            assert maybe_enqueue_on_write_analysis(cr, ctx) is False

        assert len(dispatches) == 1
        assert dispatches[0]["trigger"] == "on_write"
        assert dispatches[0]["cr_id"] == str(cr.id)
        runs = ChangeImpactRun.objects.filter(change_request_id=cr.id)
        assert runs.count() == 1
        assert runs.get().status == ChangeImpactRun.Status.PENDING

    def test_the_debounce_key_is_per_change_request(self, tenant, workspace) -> None:
        _set_policy(tenant, workspace, "change_impact.trigger", "on_write")
        first = _make_cr(tenant, workspace)
        second = _make_cr(tenant, workspace)
        ctx = editor_ctx(tenant, workspace)

        assert maybe_enqueue_on_write_analysis(first, ctx) is True
        assert maybe_enqueue_on_write_analysis(second, ctx) is True
        key = ON_WRITE_DEBOUNCE_KEY_TEMPLATE.format(
            tenant_id=tenant.id, cr_id=first.id
        )
        assert cache.get(key) is not None

    def test_the_change_request_write_seam_is_debounced(
        self, tenant, workspace, dispatches, django_capture_on_commit_callbacks
    ) -> None:
        _set_policy(tenant, workspace, "change_impact.trigger", "on_write")
        cr = _make_cr(tenant, workspace)
        ctx = editor_ctx(tenant, workspace)
        service = ChangeRequestService()

        with django_capture_on_commit_callbacks(execute=True):
            service.update_change_request(cr.id, ctx, title="first save")
            service.update_change_request(cr.id, ctx, title="second save")

        assert len(dispatches) == 1
        assert dispatches[0]["trigger"] == "on_write"

    @pytest.mark.parametrize("seam", ["set_affected_items", "update_affected_item"])
    def test_the_affected_item_write_seam_is_debounced(
        self,
        seam,
        tenant,
        workspace,
        dispatches,
        django_capture_on_commit_callbacks,
    ) -> None:
        _set_policy(tenant, workspace, "change_impact.trigger", "on_write")
        cr = _make_cr(tenant, workspace)
        ctx = editor_ctx(tenant, workspace)
        service = ChangeRequestService()
        row = ChangeRequestAffectedItem.objects.get(change_request_id=cr.id)

        def write(n: int) -> None:
            if seam == "set_affected_items":
                service.set_affected_items(cr.id, [row.item_id], ctx)
            else:
                service.update_affected_item(
                    cr.id, row.item_id, ctx, rationale=f"save {n}"
                )

        with django_capture_on_commit_callbacks(execute=True):
            write(1)
            write(2)

        assert len(dispatches) == 1

    @pytest.mark.parametrize("seam", ["set_affected_items", "update_affected_item"])
    def test_affected_item_writes_touch_the_debounce_only_after_commit(
        self, seam, tenant, workspace, dispatches
    ) -> None:
        _set_policy(tenant, workspace, "change_impact.trigger", "on_write")
        cr = _make_cr(tenant, workspace)
        ctx = editor_ctx(tenant, workspace)
        service = ChangeRequestService()
        row = ChangeRequestAffectedItem.objects.get(change_request_id=cr.id)

        with pytest.raises(RuntimeError):
            with transaction.atomic():
                if seam == "set_affected_items":
                    service.set_affected_items(cr.id, [row.item_id], ctx)
                else:
                    service.update_affected_item(
                        cr.id, row.item_id, ctx, rationale="rollback"
                    )
                raise RuntimeError

        key = ON_WRITE_DEBOUNCE_KEY_TEMPLATE.format(
            tenant_id=tenant.id, cr_id=cr.id
        )
        assert cache.get(key) is None
        assert dispatches == []


# ---------------------------------------------------------------------------
# scheduled — missing vs stale vs fresh
# ---------------------------------------------------------------------------


class TestScheduledScan:
    @pytest.fixture(autouse=True)
    def _agent_key(self, settings, tenant, workspace):
        key = _agent_key(tenant, workspace)
        settings.CHANGE_IMPACT_SCHEDULED_AGENT_KEY_ID = str(key.id)
        _set_policy(tenant, workspace, "change_impact.trigger", "scheduled")
        return key

    @pytest.fixture(autouse=True)
    def ctx(self, tenant, workspace):
        return editor_ctx(tenant, workspace)

    def _enqueued(self, monkeypatch) -> list[Any]:
        calls: list[Any] = []
        monkeypatch.setattr(
            "application.change_impact_scheduler.dispatch_async_run",
            lambda cr, ctx, **kwargs: calls.append((cr.id, kwargs)),
        )
        return calls

    def test_a_change_request_without_a_run_is_scanned(
        self, tenant, workspace, ctx, monkeypatch
    ) -> None:
        cr = _make_workflow_cr(tenant, workspace, ctx)
        calls = self._enqueued(monkeypatch)

        counts = scan_workspace(tenant.id, workspace.id)

        assert counts["scheduled"] is True
        assert counts["enqueued"] == 1
        assert [call[0] for call in calls] == [cr.id]
        assert calls[0][1]["trigger"] == "scheduled"

    def test_a_fresh_run_is_not_re_enqueued(
        self, tenant, workspace, ctx, monkeypatch
    ) -> None:
        cr = _make_workflow_cr(tenant, workspace, ctx)
        ChangeImpactRun.objects.create(
            tenant=tenant,
            change_request=cr,
            workspace_id=workspace.id,
            status=ChangeImpactRun.Status.COMPLETED,
            finished_at=timezone.now(),
            graph_fingerprint="a" * 64,
        )
        # The run must be newer than the CR's own last modification.
        ChangeRequest.objects.filter(id=cr.id).update(
            modified_at=timezone.now() - timedelta(minutes=5)
        )
        calls = self._enqueued(monkeypatch)

        counts = scan_workspace(tenant.id, workspace.id)

        assert counts["enqueued"] == 0
        assert calls == []

    def test_a_run_older_than_the_interval_is_re_enqueued(
        self, tenant, workspace, ctx, monkeypatch
    ) -> None:
        cr = _make_workflow_cr(tenant, workspace, ctx)
        run = ChangeImpactRun.objects.create(
            tenant=tenant,
            change_request=cr,
            workspace_id=workspace.id,
            status=ChangeImpactRun.Status.COMPLETED,
            finished_at=timezone.now(),
            graph_fingerprint="b" * 64,
        )
        old = timezone.now() - timedelta(days=2)
        ChangeImpactRun.objects.filter(id=run.id).update(created_at=old)
        ChangeRequest.objects.filter(id=cr.id).update(modified_at=old)
        calls = self._enqueued(monkeypatch)

        counts = scan_workspace(tenant.id, workspace.id)

        assert counts["enqueued"] == 1
        assert [call[0] for call in calls] == [cr.id]

    def test_a_run_older_than_the_change_set_is_re_enqueued(
        self, tenant, workspace, ctx, monkeypatch
    ) -> None:
        cr = _make_workflow_cr(tenant, workspace, ctx)
        run = ChangeImpactRun.objects.create(
            tenant=tenant,
            change_request=cr,
            workspace_id=workspace.id,
            status=ChangeImpactRun.Status.COMPLETED,
            finished_at=timezone.now(),
            graph_fingerprint="c" * 64,
        )
        ChangeImpactRun.objects.filter(id=run.id).update(
            created_at=timezone.now() - timedelta(minutes=30)
        )
        calls = self._enqueued(monkeypatch)

        counts = scan_workspace(tenant.id, workspace.id)

        assert counts["enqueued"] == 1
        assert [call[0] for call in calls] == [cr.id]

    def test_a_workspace_on_another_trigger_is_not_scanned(
        self, tenant, workspace, ctx, monkeypatch
    ) -> None:
        _set_policy(tenant, workspace, "change_impact.trigger", "manual")
        _make_workflow_cr(tenant, workspace, ctx)
        calls = self._enqueued(monkeypatch)

        counts = scan_workspace(tenant.id, workspace.id)

        assert counts == {"enqueued": 0, "skipped": 0, "budget": 0, "scheduled": False}
        assert calls == []

    def test_the_workspace_budget_bounds_the_scan(
        self, tenant, workspace, ctx, monkeypatch, settings
    ) -> None:
        _make_workflow_cr(tenant, workspace, ctx)
        _make_workflow_cr(tenant, workspace, ctx)
        calls = self._enqueued(monkeypatch)
        # One run per day for this workspace: the second candidate must stop.
        settings.REST_FRAMEWORK = {
            **settings.REST_FRAMEWORK,
            "DEFAULT_THROTTLE_RATES": {
                **settings.REST_FRAMEWORK.get("DEFAULT_THROTTLE_RATES", {}),
                "change_impact_analyze": "1/day",
            },
        }

        counts = scan_workspace(tenant.id, workspace.id)

        assert counts["enqueued"] == 1
        assert counts["budget"] == 1
        assert len(calls) == 1


# ---------------------------------------------------------------------------
# Effective ceiling for the async heuristic
# ---------------------------------------------------------------------------


class TestAsyncCeiling:
    def test_the_heuristic_uses_the_effective_node_ceiling(
        self, tenant, workspace
    ) -> None:
        cr = _make_cr(tenant, workspace)
        _set_policy(tenant, workspace, "change_impact.max_nodes", "100")
        Artifact.objects.bulk_create(
            [
                Artifact(
                    tenant=tenant, workspace=workspace, artifact_type="Requirement"
                )
                for _ in range(120)
            ]
        )

        assert (
            should_run_async(
                cr=cr,
                effective={"change_impact.max_nodes": 100},
                async_requested=False,
            )
            is True
        )
        assert (
            should_run_async(
                cr=cr,
                effective={"change_impact.max_nodes": 500},
                async_requested=False,
            )
            is False
        )
        assert (
            should_run_async(
                cr=cr,
                effective={"change_impact.max_nodes": 500},
                async_requested=True,
            )
            is True
        )
