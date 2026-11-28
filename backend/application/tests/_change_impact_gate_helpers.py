"""Shared builders for the S5.2b change-impact gate tests.

Not a test module (leading underscore), so pytest never collects it.
"""
from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any
from uuid import uuid4

from application.change_impact_engine import ChangeImpactEngine
from application.change_impact_summary import generate_summary
from application.change_request_service import ChangeRequestService
from application.models import ChangeRequest, ChangeRequestAffectedItem
from link_types.workspace_store import provision_workspace_link_types
from persistence.models import Artifact, Workspace
from persistence.tests.factories import active_tenant, editor_ctx
from workflow.services import create_default_workflow


@dataclass
class GateEnv:
    """Armed tenant + extended/standard workspace + CR in ``draft``."""

    tenant: Any
    workspace: Workspace
    ctx: Any
    cr: ChangeRequest
    engine: ChangeImpactEngine
    artifacts: dict[str, Artifact] = field(default_factory=dict)


@contextmanager
def gate_env(*, tier: str = "extended") -> Iterator[GateEnv]:
    """One workspace on *tier* with the real ``ccb_approval`` workflow + a CR."""
    with active_tenant() as tenant:
        workspace = Workspace.objects.create(
            tenant=tenant,
            name=f"WS-gate-{uuid4().hex[:8]}",
            preset={"name": tier},
        )
        provision_workspace_link_types(
            workspace_id=workspace.id, tenant_id=tenant.id
        )
        create_default_workflow(
            workspace_id=workspace.id,
            preset="ccb_approval",
            item_type="ChangeRequest",
            tenant_id=tenant.id,
        )
        ctx = editor_ctx(tenant, workspace)
        cr = ChangeRequestService().create_change_request(
            workspace_id=workspace.id,
            title="Gate subject",
            ctx=ctx,
            description="gate description",
            change_reason="gate reason",
        )
        yield GateEnv(
            tenant=tenant,
            workspace=workspace,
            ctx=ctx,
            cr=cr,
            engine=ChangeImpactEngine(),
        )


def make_artifact(env: GateEnv, name: str) -> Artifact:
    artifact = Artifact.objects.create(
        tenant=env.tenant,
        workspace=env.workspace,
        artifact_type="Requirement",
    )
    env.artifacts[name] = artifact
    return artifact


def make_link(env: GateEnv, source: Artifact, target: Artifact, link_type: str):
    from persistence.models import TraceLink

    return TraceLink.objects.create(
        tenant=env.tenant,
        source=source,
        target=target,
        link_type=link_type,
    )


def add_affected(env: GateEnv, artifact: Artifact) -> ChangeRequestAffectedItem:
    return ChangeRequestAffectedItem.objects.create(
        tenant=env.tenant,
        change_request=env.cr,
        item_id=str(artifact.id),
        entity_type="item",
        change_action="modify",
    )


def analyze(env: GateEnv, *, generate: bool = True, ctx=None):
    """Run the analysis (and the summary generator) once for the change set."""
    run = env.engine.analyze(env.cr.id, ctx or env.ctx)
    if generate and run.status == "completed":
        generate_summary(env.cr.id, ctx=ctx or env.ctx, run_id=run.id)
        env.cr.refresh_from_db(fields=["impact_summary", "summary_run_id"])
    return run


def make_gate_ready(cr, ctx, *, engine: ChangeImpactEngine | None = None):
    """Make an *existing* change request satisfy the impact gate.

    For fixtures that build their own CR through ``ChangeRequestService`` (and
    therefore have no :class:`GateEnv`): runs the real engine over the persisted
    change set and, when the run completed, generates the summary for that very
    run. That is exactly the state the gate's ``(b)``–``(h)`` checks accept —
    ``gate_eligible`` roots bound to the change set, a fresh fingerprint and a
    summary that cites the latest completed run.

    Args:
        cr: The persisted ChangeRequest (must already have affected items).
        ctx: AuthContext with write authority in the CR's workspace.
        engine: Optional pre-built engine (defaults to a fresh one).

    Returns:
        The persisted ``ChangeImpactRun``.

    Raises:
        AssertionError: The run did not reach ``completed`` — the caller's
            fixture is not expressible as a gate-eligible scenario.
    """
    from application.models import ChangeImpactRun

    run = (engine or ChangeImpactEngine()).analyze(cr.id, ctx)
    if run.status != ChangeImpactRun.Status.COMPLETED:
        raise AssertionError(
            "make_gate_ready: analysis did not complete "
            f"(status={run.status!r}, error={run.error!r})"
        )
    generate_summary(cr.id, ctx=ctx, run_id=run.id)
    cr.refresh_from_db(fields=["impact_summary", "summary_run_id"])
    return run


def valid_waiver(env: GateEnv, run) -> None:
    """Record a valid truncation waiver on the CR (named run + user + expiry)."""
    from datetime import timedelta

    from django.utils import timezone

    ChangeRequest.objects.filter(id=env.cr.id).update(
        truncation_waiver_run_id=run.id,
        truncation_waiver_by_id=env.ctx.user_id,
        truncation_waiver_expires_at=timezone.now() + timedelta(days=1),
    )
    env.cr.refresh_from_db(
        fields=[
            "truncation_waiver_run_id",
            "truncation_waiver_by_id",
            "truncation_waiver_expires_at",
        ]
    )


def transition_dto(*, gate: bool = True, refresh: bool = False):
    """A minimal marker carrier matching ``TransitionDefinitionDTO``'s flags."""
    from types import SimpleNamespace

    return SimpleNamespace(change_impact_gate=gate, change_impact_refresh=refresh)


def evaluate(env: GateEnv, *, to_state: str = "submitted", transition=None, actor=None):
    """Call the thin workflow adapter exactly like ``TransitionValidator`` does."""
    from workflow.precondition_rules import check_change_impact_gate

    return check_change_impact_gate(
        workspace_id=str(env.workspace.id),
        item_type="ChangeRequest",
        item_id=env.cr.id,
        from_state="draft",
        to_state=to_state,
        transition=transition or transition_dto(),
        actor_ctx=actor if actor is not None else env.ctx,
    )


__all__ = [
    "GateEnv",
    "add_affected",
    "analyze",
    "evaluate",
    "gate_env",
    "make_artifact",
    "make_gate_ready",
    "make_link",
    "transition_dto",
    "valid_waiver",
]
