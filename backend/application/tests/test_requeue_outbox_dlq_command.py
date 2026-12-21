"""Issue #2588 — the operator path out of a dead-lettered outbox backlog.

The reclaim fix stops *new* rows from being buried, but the 272 rows the old
budget produced are still in the DLQ. ``events.dlq_replay`` (MCP) requeues one
event at a time and stays the right tool for a single row; this command is the
same operation for a backlog, and these tests pin what makes it safe to run:

* dry-run by default — nothing is written without ``--apply``;
* a requeued event starts with a *fresh* budget (``retry_count`` and
  ``reclaim_count`` at 0), otherwise the next poll cycle would dead-letter it
  again without a single new attempt;
* ``--workspace`` / ``--event-type`` narrow the selection;
* a second run is a no-op (the DLQ row was deleted), so the command is
  idempotent and safe to repeat.
"""
from __future__ import annotations

import uuid
from io import StringIO

import pytest
from django.core.management import call_command

from application.event_bus import MAX_RETRIES
from application.models import DomainEventDLQ, DomainEventOutbox
from persistence.models import Tenant, Workspace

pytestmark = pytest.mark.django_db


def _seed(label: str) -> tuple[Tenant, Workspace]:
    """Create a tenant + workspace via ``unscoped`` (no context needed)."""
    tenant = Tenant.objects.create(
        name=f"{label}-{uuid.uuid4().hex[:6]}",
        slug=f"{label}-{uuid.uuid4().hex[:10]}",
    )
    workspace = Workspace.unscoped.create(
        tenant=tenant, name=f"{label}-{uuid.uuid4().hex[:6]}"
    )
    return tenant, workspace


def _dlq_row(tenant: Tenant, workspace: Workspace, **overrides) -> DomainEventDLQ:
    defaults = dict(
        event_id=uuid.uuid4(),
        event_type="RequirementUpdated",
        workspace_id=workspace.id,
        tenant_id=tenant.id,
        entity_id=uuid.uuid4(),
        payload={"artifact_id": str(uuid.uuid4())},
        error_message=(
            "max retries exceeded after repeated stale-claim reclaim: the claim "
            "lease expired on 5 consecutive dispatch attempts"
        ),
        retry_count=MAX_RETRIES,
    )
    defaults.update(overrides)
    return DomainEventDLQ.objects.create(**defaults)


def test_dry_run_reports_without_writing() -> None:
    tenant, workspace = _seed("dlq-dry")
    row = _dlq_row(tenant, workspace)
    out = StringIO()

    call_command(
        "requeue_outbox_dlq", "--tenant", str(tenant.id), stdout=out, stderr=out
    )

    assert "Dry run" in out.getvalue()
    assert "RequirementUpdated: 1" in out.getvalue()
    assert DomainEventDLQ.objects.filter(pk=row.pk).exists()
    assert not DomainEventOutbox.objects.filter(event_id=row.event_id).exists()


def test_apply_requeues_with_a_fresh_budget() -> None:
    tenant, workspace = _seed("dlq-apply")
    row = _dlq_row(tenant, workspace)
    out = StringIO()

    call_command(
        "requeue_outbox_dlq",
        "--tenant",
        str(tenant.id),
        "--apply",
        stdout=out,
        stderr=out,
    )

    requeued = DomainEventOutbox.objects.get(event_id=row.event_id)
    assert requeued.retry_count == 0, "replay kept the exhausted publish budget"
    assert requeued.reclaim_count == 0, "replay kept the exhausted reclaim budget"
    assert requeued.published is False
    assert requeued.claimed_at is None
    assert requeued.tenant_id == tenant.id
    assert requeued.workspace_id == workspace.id
    assert requeued.payload == row.payload
    assert not DomainEventDLQ.objects.filter(pk=row.pk).exists()


def test_second_apply_is_a_noop() -> None:
    tenant, workspace = _seed("dlq-idempotent")
    row = _dlq_row(tenant, workspace)
    first, second = StringIO(), StringIO()

    call_command(
        "requeue_outbox_dlq", "--tenant", str(tenant.id), "--apply", stdout=first
    )
    call_command(
        "requeue_outbox_dlq", "--tenant", str(tenant.id), "--apply", stdout=second
    )

    assert "Requeued 1 DLQ event(s)" in first.getvalue()
    assert "No DLQ events matched." in second.getvalue()
    assert DomainEventOutbox.objects.filter(event_id=row.event_id).count() == 1, (
        "the second run duplicated the requeued event"
    )


def test_filters_narrow_the_selection() -> None:
    tenant, workspace = _seed("dlq-filter")
    other_tenant, other_workspace = _seed("dlq-filter-other")
    wanted = _dlq_row(tenant, workspace, event_type="TestCaseCreated")
    other_type = _dlq_row(tenant, workspace, event_type="RequirementUpdated")
    other_tenant_row = _dlq_row(other_tenant, other_workspace)

    call_command(
        "requeue_outbox_dlq",
        "--tenant",
        str(tenant.id),
        "--event-type",
        "TestCaseCreated",
        "--apply",
    )

    assert DomainEventOutbox.objects.filter(event_id=wanted.event_id).exists()
    assert not DomainEventOutbox.objects.filter(
        event_id=other_type.event_id
    ).exists()
    assert not DomainEventOutbox.objects.filter(
        event_id=other_tenant_row.event_id
    ).exists()
    # Only the selected row left the DLQ.
    assert DomainEventDLQ.objects.filter(pk=other_type.pk).exists()
    assert DomainEventDLQ.objects.filter(pk=other_tenant_row.pk).exists()
