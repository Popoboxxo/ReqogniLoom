"""Reaction jobs and linked recomputation (SPEC-reaction-rules 4.2/4.4/6.5)."""
from __future__ import annotations

import threading
from datetime import timedelta
from types import SimpleNamespace

import pytest
from django.db import close_old_connections, connection
from django.db.models import F
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from application.artifact_freeze import ArtifactFreezeLookupError, FreezeInfo
from application.attribute_definition_service import AttributeDefinitionService
from application.models import Comment
from application.reaction_rule_service import ReactionRuleService
from application.reaction_rules import engine, jobs, runner
from application.reaction_rules.writes import WrittenItem
from application.risk_service import RiskService
from application.trace_link_service import TraceLinkService
from audit.models import AuditEntry
from auth_tenancy.context import AuthContext, AuthMethod
from persistence.custom_fields import coerce_custom_fields
from persistence.errors import PermissionDeniedError, ValidationError
from persistence.models import (
    Artifact,
    ReactionJob,
    ReactionRule,
    Requirement,
    Risk,
    Tenant,
    TraceLink,
    User,
    Workspace,
)
from persistence.tenancy import TenantContext
from traceability import services as te
from workflow.models import WorkflowEngineDefinition
from workflow.services import outdate, reactivate

LINKED_COST = 'sum(linked("mitigates","incoming").cost)'


def _attribute(name, kind="extended", type_="number", **over):
    from attribute_definitions._schema_vocabulary import ATTRIBUTE_DEFAULTS

    return {
        **ATTRIBUTE_DEFAULTS,
        "name": name,
        "kind": kind,
        "type": type_,
        "section": "general",
        **over,
    }


DEFINITION = {
    "attributes": [
        *(_attribute(n) for n in ("a", "b", "c", "cost", "value")),
        _attribute("title", "core", "text", required=True),
        _attribute("status", "core", "text", editable="workflow"),
    ],
    "sections": [],
}


@pytest.fixture
def env(db, monkeypatch):
    tenant = Tenant.objects.create(name="Jobs", slug="jobs", is_active=True)
    TenantContext.set_tenant(tenant.id)
    user = User.objects.create(username="jobs", email="jobs@t.test", tenant=tenant)
    workspace = Workspace.objects.create(tenant=tenant, name="ws")
    monkeypatch.setattr(
        AttributeDefinitionService, "resolve", lambda *args, **kwargs: DEFINITION
    )
    ctx = AuthContext(
        user_id=user.id,
        tenant_id=tenant.id,
        active_roles=("admin",),
        auth_method=AuthMethod.BEARER_TOKEN,
        workspace_id=workspace.id,
    )
    yield SimpleNamespace(
        tenant=tenant, workspace=workspace, ctx=ctx, user=user
    )
    TenantContext.clear_tenant()


def _item(env, model=Requirement, title="Item", **custom):
    artifact = Artifact.objects.create(
        tenant=env.tenant,
        workspace=env.workspace,
        artifact_type=model.__name__,
        custom_fields=custom,
    )
    return model.objects.create(
        tenant=env.tenant,
        artifact=artifact,
        workspace_id=env.workspace.id,
        title=title,
    )


def _rule(env, key, actions, fields=("a",), item_type="Requirement", **over):
    return ReactionRule.objects.create(
        **{
            "tenant": env.tenant,
            "workspace": env.workspace,
            "key": key,
            "name": f"Rule {key}",
            "item_type": item_type,
            "trigger": {"kind": "attributes_changed", "fields": list(fields)},
            "actions": actions,
            **over,
        }
    )


def _set(attribute, expression):
    return {"type": "set_value", "attribute": attribute, "expression": expression}


def _recompute(link_type="mitigates", direction="outgoing", item_type="Requirement"):
    return {
        "type": "recompute_linked",
        "link_type": link_type,
        "direction": direction,
        "item_type": item_type,
    }


def _link(env, source, target, link_type="mitigates"):
    return TraceLink.objects.create(
        tenant=env.tenant,
        source=source.artifact,
        target=target.artifact,
        link_type=link_type,
    )


def _custom(entity) -> dict:
    entity.artifact.refresh_from_db()
    return coerce_custom_fields(entity.artifact.custom_fields)


def _ensure_risk_workflow(env):
    return WorkflowEngineDefinition.objects.create(
        tenant=env.tenant,
        workspace_id=env.workspace.id,
        item_type="Risk",
        preset="standard",
        workflow_json={
            "states": ["draft", "outdated"],
            "transitions": [],
            "state_meta": {},
        },
    )


def _viewer_ctx(env) -> AuthContext:
    return AuthContext(
        user_id=env.user.id,
        tenant_id=env.tenant.id,
        active_roles=("viewer",),
        auth_method=AuthMethod.BEARER_TOKEN,
        workspace_id=env.workspace.id,
    )


def _write_fields(env, entity, values, changed=None):
    artifact = entity.artifact
    artifact.custom_fields = {
        **coerce_custom_fields(artifact.custom_fields),
        **values,
    }
    artifact.save(update_fields=["custom_fields", "modified_at"])
    names = set(changed or values)
    written = WrittenItem(
        env.ctx,
        type(entity).__name__,
        getattr(entity, "version", None),
        changed=names,
        explicit=set(names),
    )
    written.instances = [entity]
    runner.run_rules(artifact.id, written)
    entity.refresh_from_db()


def _queued(env):
    return list(ReactionJob.objects.filter(status=ReactionJob.Status.QUEUED))


def _run_all(env):
    for job in _queued(env):
        jobs.run(job.id)


def _sum_rule(env):
    return _rule(
        env,
        "sum",
        [_set("b", LINKED_COST)],
        fields=("a",),
    )


def _audit_protocol():
    return [
        line
        for entry in AuditEntry.objects.all()
        for line in (entry.details or {}).get("reaction_rules", [])
    ]


# ---------------------------------------------------------------------------
# Source changes / link writers / lifecycle
# ---------------------------------------------------------------------------


def test_source_change_recomputes_linked_sum(env):
    _sum_rule(env)
    req = _item(env, Requirement, b=0)
    risk = _item(env, Risk, cost=5)
    _link(env, risk, req)

    RiskService().update_risk(risk.id, env.ctx, custom_fields={"cost": 8})

    queued = _queued(env)
    assert len(queued) == 1
    assert queued[0].targets == [str(req.artifact_id)]
    jobs.run(queued[0].id)

    queued[0].refresh_from_db()
    assert queued[0].status == ReactionJob.Status.SUCCEEDED
    assert queued[0].changed == 1
    assert _custom(req)["b"] == 8


def test_link_created_and_deleted_recompute_sum(env):
    _sum_rule(env)
    req = _item(env, Requirement, b=0)
    risk = _item(env, Risk, cost=5)

    link = te.create_trace_link(risk.artifact_id, req.artifact_id, "mitigates")
    assert len(_queued(env)) == 1
    _run_all(env)
    assert _custom(req)["b"] == 5

    te.delete_trace_link(link.id)
    assert len(_queued(env)) == 1
    _run_all(env)
    assert _custom(req)["b"] == 0


def test_link_update_recomputes_old_and_new_type(env):
    _sum_rule(env)
    req = _item(env, Requirement, b=0)
    risk = _item(env, Risk, cost=5)
    link = _link(env, risk, req)
    # Start from the current sum without a job in the way.
    jobs.enqueue(env.ctx, ReactionRule.objects.get(key="sum"), risk.artifact_id)
    _run_all(env)
    assert _custom(req)["b"] == 5

    te.update_trace_link(link.id, link_type="derives-from")
    assert len(_queued(env)) == 1
    _run_all(env)
    assert _custom(req)["b"] == 0


def test_batch_create_and_batch_delete_recompute_sum(env):
    _sum_rule(env)
    req = _item(env, Requirement, b=0)
    risk1 = _item(env, Risk, cost=5)
    risk2 = _item(env, Risk, cost=7)

    created = te.batch_create_trace_links(
        [
            {
                "source_id": risk1.artifact_id,
                "target_id": req.artifact_id,
                "link_type": "mitigates",
            },
            {
                "source_id": risk2.artifact_id,
                "target_id": req.artifact_id,
                "link_type": "mitigates",
            },
        ]
    )
    assert len(_queued(env)) == 2
    _run_all(env)
    assert _custom(req)["b"] == 12

    te.batch_delete_trace_links([link.id for link in created])
    assert len(_queued(env)) == 2
    _run_all(env)
    assert _custom(req)["b"] == 0


def test_outdated_reactivated_and_deleted_source_recompute(env):
    _sum_rule(env)
    _ensure_risk_workflow(env)
    req = _item(env, Requirement, b=0)
    risk = _item(env, Risk, cost=5)
    _link(env, risk, req)
    jobs.enqueue(env.ctx, ReactionRule.objects.get(key="sum"), risk.artifact_id)
    _run_all(env)
    assert _custom(req)["b"] == 5

    # Outdated via the real workflow service through the registered hook.
    outdate(
        item_id=risk.id,
        item_type="Risk",
        workspace_id=env.workspace.id,
        ctx=env.ctx,
    )
    _run_all(env)
    assert _custom(req)["b"] == 0

    # Reactivated via the real workflow service through the registered hook.
    reactivate(
        item_id=risk.id,
        item_type="Risk",
        workspace_id=env.workspace.id,
        ctx=env.ctx,
    )
    _run_all(env)
    assert _custom(req)["b"] == 5

    # Hard delete: the job is enqueued before delete, targets from the links.
    from application.artifact_service import ArtifactService

    ArtifactService().delete_artifact(risk.artifact_id, env.ctx)
    assert not TraceLink.objects.filter(source_id=risk.artifact_id).exists()
    queued = _queued(env)
    assert len(queued) == 1
    assert queued[0].targets == [str(req.artifact_id)]
    jobs.run(queued[0].id)
    assert _custom(req)["b"] == 0


# ---------------------------------------------------------------------------
# Runtime loop detection / cascade limit
# ---------------------------------------------------------------------------


def _chain_rule(env):
    return _rule(
        env,
        "chain",
        [
            _set("b", "a"),
            _recompute("derives-from", "outgoing", "Requirement"),
        ],
        fields=("a",),
    )


def _diamond(env, close_cycle: bool):
    a = _item(env, Requirement, a=0, b=0, title="A")
    b = _item(env, Requirement, a=0, b=0, title="B")
    c = _item(env, Requirement, a=0, b=0, title="C")
    d = _item(env, Requirement, a=0, b=0, title="D")
    for source, target in ((a, b), (a, c), (b, d), (c, d)):
        _link(env, source, target, "derives-from")
    if close_cycle:
        _link(env, d, a, "derives-from")
    return a, b, c, d


def test_diamond_ends_without_loop_detected(env):
    _chain_rule(env)
    a, _b, _c, _d = _diamond(env, close_cycle=False)

    _write_fields(env, a, {"a": 1})
    queued = _queued(env)
    assert len(queued) == 1
    jobs.run(queued[0].id)

    queued[0].refresh_from_db()
    assert queued[0].status == ReactionJob.Status.SUCCEEDED
    assert queued[0].loop_detected is False
    assert not any(
        line.get("code") == jobs.LOOP_PROTOCOL_CODE for line in _audit_protocol()
    )


def test_real_cycle_sets_loop_detected_and_ends(env):
    _chain_rule(env)
    a, _b, _c, _d = _diamond(env, close_cycle=True)

    _write_fields(env, a, {"a": 1})
    queued = _queued(env)
    assert len(queued) == 1
    jobs.run(queued[0].id)

    queued[0].refresh_from_db()
    assert queued[0].status in (
        ReactionJob.Status.SUCCEEDED,
        ReactionJob.Status.PARTIAL,
    )
    assert queued[0].loop_detected is True
    assert any(
        line.get("code") == jobs.LOOP_PROTOCOL_CODE for line in _audit_protocol()
    )


def test_trigger_loop_between_constant_rules_is_detected(env):
    """Constant rules form no static read edge; runtime detection still stops."""
    a = _item(env, Requirement, a=0, b=0, c=0, title="A")
    b = _item(env, Requirement, a=0, b=0, c=0, title="B")
    _link(env, a, b, "derives-from")
    _link(env, b, a, "derives-from")
    _rule(
        env,
        "ping",
        [_set("b", "1"), _recompute("derives-from", "outgoing", "Requirement")],
        fields=("c",),
    )
    _rule(
        env,
        "pong",
        [_set("a", "2"), _recompute("derives-from", "outgoing", "Requirement")],
        fields=("b",),
    )

    _write_fields(env, a, {"c": 1})
    queued = _queued(env)
    assert queued
    for job in queued:
        jobs.run(job.id)

    assert any(job.loop_detected for job in ReactionJob.objects.all())


def test_cascade_limit_1001_items_is_partial(env):
    rule = _rule(
        env,
        "push",
        [_recompute("derives-from", "outgoing", "Requirement")],
        fields=("a",),
    )
    source = _item(env, Requirement, a=1)
    artifacts = Artifact.objects.bulk_create(
        Artifact(
            tenant=env.tenant,
            workspace=env.workspace,
            artifact_type="Requirement",
            custom_fields={"a": 0},
        )
        for _ in range(1001)
    )
    Requirement.objects.bulk_create(
        Requirement(
            tenant=env.tenant,
            artifact=artifact,
            workspace_id=env.workspace.id,
            title="Target",
        )
        for artifact in artifacts
    )
    TraceLink.objects.bulk_create(
        TraceLink(
            tenant=env.tenant,
            source=source.artifact,
            target=artifact,
            link_type="derives-from",
        )
        for artifact in artifacts
    )

    job = jobs.enqueue(env.ctx, rule, source.artifact_id)
    assert job.total == 1001
    jobs.run(job.id)
    job.refresh_from_db()
    assert job.status == ReactionJob.Status.PARTIAL
    assert any(
        error.get("code") == jobs.CASCADE_LIMIT_CODE
        for error in (job.errors or [])
        if isinstance(error, dict)
    )


# ---------------------------------------------------------------------------
# Workspace recomputation (blocks, cursor, resume)
# ---------------------------------------------------------------------------


def _bulk_requirements(env, count: int):
    artifacts = Artifact.objects.bulk_create(
        Artifact(
            tenant=env.tenant,
            workspace=env.workspace,
            artifact_type="Requirement",
            custom_fields={"a": 1, "b": 1},
        )
        for _ in range(count)
    )
    Requirement.objects.bulk_create(
        Requirement(
            tenant=env.tenant,
            artifact=artifact,
            workspace_id=env.workspace.id,
            title="Item",
        )
        for artifact in artifacts
    )
    return [artifact.id for artifact in artifacts]


def test_recompute_workspace_processes_each_item_once_and_resumes(env, monkeypatch):
    _rule(env, "recalc", [_set("b", "a")], fields=("a",))
    ids = _bulk_requirements(env, 3566)
    job = jobs.recompute_workspace(env.ctx, env.workspace.id, "Requirement")
    assert job.total == 3566

    real = jobs._process_item_with_retries
    processed: list[str] = []

    def spy(ctx, job_row, artifact_id, *, path, chain):
        processed.append(str(artifact_id))
        return real(ctx, job_row, artifact_id, path=path, chain=chain)

    monkeypatch.setattr(jobs, "_process_item_with_retries", spy)
    for _ in range(5):
        jobs.run(job.id)
        job.refresh_from_db()
        assert job.status == ReactionJob.Status.QUEUED

    assert job.resume_cursor == str(sorted(ids)[999])
    assert job.changed == 0
    assert len(processed) == 1000
    assert len(set(processed)) == 1000

    # Abort in block 6: the job returns to queued and keeps the block-5 cursor.
    def abort(ctx, job_row, artifact_id, *, path, chain):
        raise RuntimeError("simulated abort in block 6")

    monkeypatch.setattr(jobs, "_process_item_with_retries", abort)
    with pytest.raises(RuntimeError):
        jobs.run(job.id)
    job.refresh_from_db()
    assert job.status == ReactionJob.Status.QUEUED
    assert job.resume_cursor == str(sorted(ids)[999])

    monkeypatch.setattr(jobs, "_process_item_with_retries", spy)
    resumed = jobs.recompute_workspace(
        env.ctx, env.workspace.id, "Requirement", resume_job_id=job.id
    )
    assert resumed.id == job.id
    for _ in range(30):
        job.refresh_from_db()
        if job.status != ReactionJob.Status.QUEUED:
            break
        jobs.run(job.id)

    job.refresh_from_db()
    assert job.status == ReactionJob.Status.SUCCEEDED
    assert job.changed == 0
    assert len(processed) == 3566
    assert len(set(processed)) == 3566
    assert set(processed) == set(map(str, ids))
    assert not any(
        error.get("code") == jobs.CASCADE_LIMIT_CODE
        for error in (job.errors or [])
        if isinstance(error, dict)
    )


# ---------------------------------------------------------------------------
# Deduplication, released targets, cancellation, sweeper, retries
# ---------------------------------------------------------------------------


def test_duplicate_enqueue_creates_one_job(env):
    rule = _sum_rule(env)
    req = _item(env, Requirement, b=0)
    risk = _item(env, Risk, cost=5)
    _link(env, risk, req)

    first = jobs.enqueue(env.ctx, rule, risk.artifact_id)
    second = jobs.enqueue(env.ctx, rule, risk.artifact_id)
    assert first.id == second.id
    assert ReactionJob.objects.filter(rule=rule, source_artifact_id=risk.artifact_id).count() == 1
    assert second.targets == [str(req.artifact_id)]


def test_released_target_is_skipped_with_comment(env, monkeypatch):
    rule = _sum_rule(env)
    req = _item(env, Requirement, b=0)
    risk = _item(env, Risk, cost=5)
    _link(env, risk, req)
    job = jobs.enqueue(env.ctx, rule, risk.artifact_id)
    monkeypatch.setattr(jobs, "is_released", lambda artifact: FreezeInfo("done"))

    jobs.run(job.id)
    job.refresh_from_db()
    assert job.status == ReactionJob.Status.SUCCEEDED
    assert job.skipped == 1
    assert job.changed == 0
    assert _custom(req)["b"] == 0
    comment = Comment.objects.get(artifact_id=req.artifact_id)
    assert comment.text == "Neuberechnung nötig"
    assert comment.rule_key == rule.key
    assert comment.author is None


def test_freeze_lookup_error_never_writes(env, monkeypatch):
    rule = _sum_rule(env)
    req = _item(env, Requirement, b=0)
    risk = _item(env, Risk, cost=5)
    _link(env, risk, req)
    job = jobs.enqueue(env.ctx, rule, risk.artifact_id)

    def broken(_artifact):
        raise ArtifactFreezeLookupError("down")

    monkeypatch.setattr(jobs, "is_released", broken)
    jobs.run(job.id)
    job.refresh_from_db()
    assert job.skipped == 1
    assert _custom(req)["b"] == 0
    assert not Comment.objects.filter(artifact_id=req.artifact_id).exists()


def test_rule_deleted_cancels_waiting_job(env):
    rule = _sum_rule(env)
    req = _item(env, Requirement, b=0)
    risk = _item(env, Risk, cost=5)
    _link(env, risk, req)
    job = jobs.enqueue(env.ctx, rule, risk.artifact_id)

    ReactionRuleService().delete(env.ctx, rule.id)
    job.refresh_from_db()
    assert job.status == ReactionJob.Status.CANCELLED


def test_rule_deleted_while_running_cancels_at_next_item(env, monkeypatch):
    rule = _rule(
        env,
        "push",
        [_recompute("derives-from", "outgoing", "Requirement")],
        fields=("a",),
    )
    source = _item(env, Requirement, a=1)
    target1 = _item(env, Requirement, a=0)
    target2 = _item(env, Requirement, a=0)
    _link(env, source, target1, "derives-from")
    _link(env, source, target2, "derives-from")
    job = jobs.enqueue(env.ctx, rule, source.artifact_id)
    assert len(job.targets) == 2

    real = jobs._process_item_with_retries
    calls = 0

    def delete_after_first(ctx, job_row, artifact_id, *, path, chain):
        nonlocal calls
        result = real(ctx, job_row, artifact_id, path=path, chain=chain)
        calls += 1
        if calls == 1:
            ReactionRuleService().delete(env.ctx, rule.id)
        return result

    monkeypatch.setattr(jobs, "_process_item_with_retries", delete_after_first)
    jobs.run(job.id)

    job.refresh_from_db()
    assert job.status == ReactionJob.Status.CANCELLED
    assert calls == 1


def test_sweeper_dispatches_queued_job_without_nudge(env, monkeypatch):
    from application.tasks import sweep_reaction_jobs

    rule = _sum_rule(env)
    req = _item(env, Requirement, b=0)
    risk = _item(env, Risk, cost=5)
    _link(env, risk, req)
    job = jobs.enqueue(env.ctx, rule, risk.artifact_id)
    assert job.status == ReactionJob.Status.QUEUED

    dispatched: list[tuple] = []

    def fake_send_task(name, args=None, **kwargs):
        dispatched.append((name, args))

    monkeypatch.setattr(
        jobs, "current_app", SimpleNamespace(send_task=fake_send_task)
    )
    count = sweep_reaction_jobs()
    assert count >= 1
    assert (
        "application.run_reaction_job",
        [str(job.id), str(env.tenant.id)],
    ) in dispatched
    job.refresh_from_db()
    assert job.status == ReactionJob.Status.QUEUED

    # The dispatched task is what actually executes the job.
    jobs.run(job.id)
    job.refresh_from_db()
    assert job.status == ReactionJob.Status.SUCCEEDED
    assert _custom(req)["b"] == 5


def test_stale_running_job_is_recovered_by_sweeper(env, monkeypatch, settings):
    rule = _sum_rule(env)
    req = _item(env, Requirement, b=0)
    risk = _item(env, Risk, cost=5)
    _link(env, risk, req)
    job = jobs.enqueue(env.ctx, rule, risk.artifact_id)
    ReactionJob.objects.filter(id=job.id).update(
        status=ReactionJob.Status.RUNNING,
        modified_at=timezone.now() - timedelta(hours=1),
    )
    settings.REACTION_RULES_RUNNING_STALE_SECONDS = 0
    dispatched: list[tuple] = []
    monkeypatch.setattr(
        jobs,
        "current_app",
        SimpleNamespace(
            send_task=lambda name, args=None, **kw: dispatched.append((name, args))
        ),
    )
    jobs.sweep_queued_jobs()
    job.refresh_from_db()
    assert job.status == ReactionJob.Status.QUEUED
    assert any(args and args[0] == str(job.id) for _name, args in dispatched)


@pytest.mark.django_db(transaction=True)
def test_parallel_source_changes_final_sum_is_correct(monkeypatch):
    monkeypatch.setattr(
        AttributeDefinitionService, "resolve", lambda *args, **kwargs: DEFINITION
    )
    monkeypatch.setattr(jobs, "_nudge", lambda *args, **kwargs: None)
    tenant = Tenant.objects.create(name="Par", slug="par", is_active=True)
    TenantContext.set_tenant(tenant.id)
    try:
        user = User.objects.create(username="par", email="par@t.test", tenant=tenant)
        workspace = Workspace.objects.create(tenant=tenant, name="ws")
        env = SimpleNamespace(tenant=tenant, workspace=workspace)
        ctx = AuthContext(
            user_id=user.id,
            tenant_id=tenant.id,
            active_roles=("admin",),
            auth_method=AuthMethod.BEARER_TOKEN,
            workspace_id=workspace.id,
        )
        _sum_rule(env)
        req = _item(env, Requirement, b=0)
        risk1 = _item(env, Risk, cost=5)
        risk2 = _item(env, Risk, cost=7)
        _link(env, risk1, req)
        _link(env, risk2, req)
        rule = ReactionRule.objects.get(key="sum")
        job1 = jobs.enqueue(ctx, rule, risk1.artifact_id)
        job2 = jobs.enqueue(ctx, rule, risk2.artifact_id)
    finally:
        TenantContext.clear_tenant()

    barrier = threading.Barrier(2, timeout=15)
    outcomes: dict[str, str] = {}
    lock = threading.Lock()

    def worker(name: str, job_id: str) -> None:
        close_old_connections()
        try:
            TenantContext.set_tenant(tenant.id)
            barrier.wait(timeout=15)
            jobs.run(job_id)
            result = "ok"
        except Exception as exc:  # noqa: BLE001 — diagnostic
            result = f"error:{exc!r}"
        finally:
            with lock:
                outcomes[name] = result
            TenantContext.clear_tenant()
            close_old_connections()

    threads = [
        threading.Thread(target=worker, args=("one", str(job1.id))),
        threading.Thread(target=worker, args=("two", str(job2.id))),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)
    assert not any(thread.is_alive() for thread in threads)
    assert outcomes == {"one": "ok", "two": "ok"}, outcomes

    TenantContext.set_tenant(tenant.id)
    try:
        assert _custom(req)["b"] == 12
        jobs_status = set(
            ReactionJob.objects.filter(id__in=[job1.id, job2.id]).values_list(
                "status", flat=True
            )
        )
        assert jobs_status == {ReactionJob.Status.SUCCEEDED}
        assert not ReactionJob.objects.filter(
            id__in=[job1.id, job2.id]
        ).exclude(failed_count=0).exists()
    finally:
        TenantContext.clear_tenant()


def test_target_is_locked_with_select_for_update(env):
    rule = _sum_rule(env)
    req = _item(env, Requirement, b=0)
    risk = _item(env, Risk, cost=5)
    _link(env, risk, req)
    job = jobs.enqueue(env.ctx, rule, risk.artifact_id)

    with CaptureQueriesContext(connection) as queries:
        jobs.run(job.id)
    sqls = [query["sql"] for query in queries.captured_queries]
    assert any(
        '"pl_artifact"' in sql and "FOR UPDATE" in sql for sql in sqls
    ), "target Artifact row was not locked with select_for_update"
    assert any(
        '"pl_requirement"' in sql and "FOR UPDATE" in sql for sql in sqls
    ), "target Requirement row was not locked with select_for_update"


def test_artifact_level_cas_retries_for_extended_attribute(env, monkeypatch):
    rule = _sum_rule(env)
    req = _item(env, Requirement, b=0)
    risk = _item(env, Risk, cost=5)
    _link(env, risk, req)

    real_apply = jobs.apply_recompute
    calls = {"n": 0}

    def bump_once(ctx, entity, item_type, **kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            Artifact.objects.filter(pk=req.artifact_id).update(
                version=F("version") + 1
            )
        return real_apply(ctx, entity, item_type, **kwargs)

    job = jobs.enqueue(env.ctx, rule, risk.artifact_id)
    monkeypatch.setattr(jobs, "apply_recompute", bump_once)
    jobs.run(job.id)
    job.refresh_from_db()
    assert job.status == ReactionJob.Status.SUCCEEDED
    assert calls["n"] == 2
    assert _custom(req)["b"] == 5


def test_artifact_level_cas_persistent_conflict_records_item_error(env, monkeypatch):
    rule = _sum_rule(env)
    req = _item(env, Requirement, b=0)
    risk = _item(env, Risk, cost=5)
    _link(env, risk, req)

    real_apply = jobs.apply_recompute
    calls = {"n": 0}

    def bump_always(ctx, entity, item_type, **kwargs):
        calls["n"] += 1
        Artifact.objects.filter(pk=req.artifact_id).update(
            version=F("version") + 1
        )
        return real_apply(ctx, entity, item_type, **kwargs)

    job = jobs.enqueue(env.ctx, rule, risk.artifact_id)
    monkeypatch.setattr(jobs, "apply_recompute", bump_always)
    jobs.run(job.id)
    job.refresh_from_db()
    assert job.status == ReactionJob.Status.FAILED
    assert job.failed_count == 1
    assert calls["n"] == jobs.MAX_VERSION_RETRIES + 1
    assert any(
        error.get("code") == "RULE_VERSION_CONFLICT"
        for error in job.errors
        if isinstance(error, dict)
    )
    assert _custom(req)["b"] == 0


def test_persist_outcome_detects_stale_artifact_version_for_extended_field(env):
    _sum_rule(env)
    req = _item(env, Requirement, b=0)
    risk = _item(env, Risk, cost=5)
    _link(env, risk, req)
    entity = Requirement.objects.select_related("artifact").get(id=req.id)
    stale_artifact = entity.artifact
    outcome = engine.apply_recompute(env.ctx, entity, "Requirement")
    assert outcome.changes == {"b": 5}
    Artifact.objects.filter(pk=stale_artifact.pk).update(version=F("version") + 1)

    with pytest.raises(jobs.VersionConflict):
        jobs._persist_outcome(env.ctx, entity, stale_artifact, outcome)
    assert _custom(req).get("b") == 0


def test_run_does_not_reexecute_running_job(env, monkeypatch):
    rule = _sum_rule(env)
    req = _item(env, Requirement, b=0)
    risk = _item(env, Risk, cost=5)
    _link(env, risk, req)
    job = jobs.enqueue(env.ctx, rule, risk.artifact_id)
    ReactionJob.objects.filter(id=job.id).update(
        status=ReactionJob.Status.RUNNING
    )
    called = {"n": 0}
    monkeypatch.setattr(
        jobs,
        "_process_item_with_retries",
        lambda *a, **k: called.__setitem__("n", called["n"] + 1),
    )
    jobs.run(job.id)
    assert called["n"] == 0
    job.refresh_from_db()
    assert job.status == ReactionJob.Status.RUNNING


def test_unexpected_linked_exception_marks_job_failed(env, monkeypatch):
    rule = _sum_rule(env)
    req = _item(env, Requirement, b=0)
    risk = _item(env, Risk, cost=5)
    _link(env, risk, req)
    job = jobs.enqueue(env.ctx, rule, risk.artifact_id)

    def boom(ctx, job_row):
        raise RuntimeError("unexpected worker crash")

    monkeypatch.setattr(jobs, "_run_linked", boom)
    with pytest.raises(RuntimeError):
        jobs.run(job.id)
    job.refresh_from_db()
    assert job.status == ReactionJob.Status.FAILED
    assert job.failed_count == 1
    assert any(
        error.get("code") == jobs.RUN_JOB_FAILED_CODE
        for error in job.errors
        if isinstance(error, dict)
    )


def test_workspace_exception_requeues_only_while_running(env, monkeypatch):
    _rule(env, "recalc", [_set("b", "a")], fields=("a",))
    _bulk_requirements(env, 2)
    job = jobs.recompute_workspace(env.ctx, env.workspace.id, "Requirement")

    def boom(ctx, job_row):
        raise RuntimeError("workspace crash")

    monkeypatch.setattr(jobs, "_run_workspace", boom)
    with pytest.raises(RuntimeError):
        jobs.run(job.id)
    job.refresh_from_db()
    assert job.status == ReactionJob.Status.QUEUED


def test_finalize_never_overwrites_cancelled(env):
    rule = _sum_rule(env)
    req = _item(env, Requirement, b=0)
    risk = _item(env, Risk, cost=5)
    _link(env, risk, req)
    job = jobs.enqueue(env.ctx, rule, risk.artifact_id)
    job.status = ReactionJob.Status.RUNNING  # stale in-memory snapshot
    jobs.cancel(env.ctx, job.id)
    jobs._finalize_job(job)
    job.refresh_from_db()
    assert job.status == ReactionJob.Status.CANCELLED


def test_workspace_exception_never_overwrites_cancelled(env, monkeypatch):
    _rule(env, "recalc", [_set("b", "a")], fields=("a",))
    _bulk_requirements(env, 2)
    job = jobs.recompute_workspace(env.ctx, env.workspace.id, "Requirement")

    def cancel_then_crash(ctx, job_row):
        jobs.cancel(env.ctx, job.id)
        raise RuntimeError("crash after cancel")

    monkeypatch.setattr(jobs, "_run_workspace", cancel_then_crash)
    with pytest.raises(RuntimeError):
        jobs.run(job.id)
    job.refresh_from_db()
    assert job.status == ReactionJob.Status.CANCELLED


def test_public_cancel_cancels_queued_job(env):
    rule = _sum_rule(env)
    req = _item(env, Requirement, b=0)
    risk = _item(env, Risk, cost=5)
    _link(env, risk, req)
    job = jobs.enqueue(env.ctx, rule, risk.artifact_id)
    cancelled = jobs.cancel(env.ctx, job.id)
    assert cancelled.status == ReactionJob.Status.CANCELLED
    job.refresh_from_db()
    assert job.status == ReactionJob.Status.CANCELLED


def test_retry_failed_linked_job_requeues_failed_targets(env, monkeypatch):
    rule = _sum_rule(env)
    req = _item(env, Requirement, b=0)
    risk = _item(env, Risk, cost=5)
    _link(env, risk, req)
    job = jobs.enqueue(env.ctx, rule, risk.artifact_id)

    real_persist = jobs._persist_outcome

    def always_conflict(*args, **kwargs):
        raise jobs.VersionConflict("foreign writer")

    monkeypatch.setattr(jobs, "_persist_outcome", always_conflict)
    jobs.run(job.id)
    job.refresh_from_db()
    assert job.status == ReactionJob.Status.FAILED
    assert job.failed_count == 1

    monkeypatch.setattr(jobs, "_persist_outcome", real_persist)
    retried = jobs.retry_failed(env.ctx, job.id)
    assert retried.status == ReactionJob.Status.QUEUED
    assert retried.targets == [str(req.artifact_id)]
    assert retried.failed_count == 0
    assert retried.errors == []
    jobs.run(job.id)
    job.refresh_from_db()
    assert job.status == ReactionJob.Status.SUCCEEDED
    assert _custom(req)["b"] == 5


def test_retry_failed_workspace_revisits_failed_item(env, monkeypatch):
    _rule(env, "recalc", [_set("b", "a")], fields=("a",))
    reqs = [
        _item(env, Requirement, title=f"Item {index}", a=1, b=0)
        for index in range(2)
    ]
    failed_id = reqs[0].artifact_id
    job = jobs.recompute_workspace(env.ctx, env.workspace.id, "Requirement")

    real_persist = jobs._persist_outcome

    def fail_first(ctx, entity, artifact, outcome):
        if artifact.id == failed_id:
            raise jobs.VersionConflict("foreign writer")
        return real_persist(ctx, entity, artifact, outcome)

    monkeypatch.setattr(jobs, "_persist_outcome", fail_first)
    jobs.run(job.id)
    job.refresh_from_db()
    assert job.status == ReactionJob.Status.PARTIAL
    assert job.failed_count == 1
    assert job.changed == 1
    assert job.resume_cursor == str(max(r.artifact_id for r in reqs))

    monkeypatch.setattr(jobs, "_persist_outcome", real_persist)
    retried = jobs.retry_failed(env.ctx, job.id)
    assert retried.status == ReactionJob.Status.QUEUED
    assert retried.targets == [str(failed_id)]
    assert retried.failed_count == 0
    assert retried.errors == []
    jobs.run(job.id)
    job.refresh_from_db()
    assert job.status == ReactionJob.Status.SUCCEEDED
    assert job.changed == 2
    assert _custom(reqs[0])["b"] == 1
    assert _custom(reqs[1])["b"] == 1


def test_retry_and_resume_reject_running_job(env):
    rule = _sum_rule(env)
    req = _item(env, Requirement, b=0)
    risk = _item(env, Risk, cost=5)
    _link(env, risk, req)
    job = jobs.enqueue(env.ctx, rule, risk.artifact_id)
    ReactionJob.objects.filter(id=job.id).update(
        status=ReactionJob.Status.RUNNING
    )
    with pytest.raises(ValidationError):
        jobs.retry_failed(env.ctx, job.id)

    ws_job = jobs.recompute_workspace(env.ctx, env.workspace.id, "Requirement")
    ReactionJob.objects.filter(id=ws_job.id).update(
        status=ReactionJob.Status.RUNNING
    )
    with pytest.raises(ValidationError):
        jobs.recompute_workspace(
            env.ctx,
            env.workspace.id,
            "Requirement",
            resume_job_id=ws_job.id,
        )


def test_link_hook_failure_rolls_back_link_write(env, monkeypatch):
    req = _item(env, Requirement, b=0)
    risk = _item(env, Risk, cost=5)

    def boom(tenant_id, changes, actor_id):
        raise RuntimeError("hook db failure")

    monkeypatch.setattr(te, "_link_hook", boom)
    with pytest.raises(RuntimeError):
        te.create_trace_link(risk.artifact_id, req.artifact_id, "mitigates")
    assert not TraceLink.objects.filter(
        source_id=risk.artifact_id, target_id=req.artifact_id
    ).exists()


def test_authorization_denies_viewer_and_cross_workspace(env):
    rule = _sum_rule(env)
    req = _item(env, Requirement, b=0)
    risk = _item(env, Risk, cost=5)
    _link(env, risk, req)
    viewer = _viewer_ctx(env)
    with pytest.raises(PermissionDeniedError):
        jobs.enqueue(viewer, rule, risk.artifact_id)
    with pytest.raises(PermissionDeniedError):
        jobs.recompute_workspace(viewer, env.workspace.id, "Requirement")

    job = jobs.enqueue(env.ctx, rule, risk.artifact_id)
    with pytest.raises(PermissionDeniedError):
        jobs.cancel(viewer, job.id)
    with pytest.raises(PermissionDeniedError):
        jobs.retry_failed(viewer, job.id)

    other_ws = Workspace.objects.create(tenant=env.tenant, name="other")
    other_job = ReactionJob.objects.create(
        tenant=env.tenant,
        kind=ReactionJob.Kind.WORKSPACE,
        status=ReactionJob.Status.QUEUED,
        workspace_id=other_ws.id,
        item_type="Requirement",
    )
    with pytest.raises(PermissionDeniedError):
        jobs.cancel(env.ctx, other_job.id)
    with pytest.raises(PermissionDeniedError):
        jobs.retry_failed(env.ctx, other_job.id)
    with pytest.raises(PermissionDeniedError):
        jobs.recompute_workspace(env.ctx, other_ws.id, "Requirement")

    other_req = _item(
        SimpleNamespace(
            tenant=env.tenant, workspace=other_ws, ctx=env.ctx, user=env.user
        ),
        Requirement,
        b=0,
    )
    with pytest.raises(PermissionDeniedError):
        jobs.enqueue(env.ctx, rule, other_req.artifact_id)


@pytest.mark.django_db(transaction=True)
def test_concurrent_duplicate_enqueue_merges_targets(monkeypatch):
    monkeypatch.setattr(
        AttributeDefinitionService, "resolve", lambda *args, **kwargs: DEFINITION
    )
    monkeypatch.setattr(jobs, "_nudge", lambda *args, **kwargs: None)
    tenant = Tenant.objects.create(name="Dup", slug="dup", is_active=True)
    TenantContext.set_tenant(tenant.id)
    try:
        user = User.objects.create(username="dup", email="dup@t.test", tenant=tenant)
        workspace = Workspace.objects.create(tenant=tenant, name="ws")
        env = SimpleNamespace(tenant=tenant, workspace=workspace)
        ctx = AuthContext(
            user_id=user.id,
            tenant_id=tenant.id,
            active_roles=("admin",),
            auth_method=AuthMethod.BEARER_TOKEN,
            workspace_id=workspace.id,
        )
        rule = _sum_rule(env)
        source = _item(env, Risk, cost=5)
        target_a = _item(env, Requirement, b=0)
        target_b = _item(env, Requirement, b=0)
    finally:
        TenantContext.clear_tenant()

    barrier = threading.Barrier(2, timeout=15)
    outcomes: dict[str, str] = {}
    lock = threading.Lock()

    def worker(name: str, target_id: str) -> None:
        close_old_connections()
        try:
            TenantContext.set_tenant(tenant.id)
            barrier.wait(timeout=15)
            jobs._enqueue_job(ctx, rule, source.artifact_id, {target_id})
            result = "ok"
        except Exception as exc:  # noqa: BLE001 — diagnostic
            result = f"error:{exc!r}"
        finally:
            with lock:
                outcomes[name] = result
            TenantContext.clear_tenant()
            close_old_connections()

    threads = [
        threading.Thread(
            target=worker, args=("a", str(target_a.artifact_id))
        ),
        threading.Thread(
            target=worker, args=("b", str(target_b.artifact_id))
        ),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)
    assert not any(thread.is_alive() for thread in threads)
    assert outcomes == {"a": "ok", "b": "ok"}, outcomes

    TenantContext.set_tenant(tenant.id)
    try:
        rows = list(
            ReactionJob.objects.filter(
                rule=rule,
                source_artifact_id=source.artifact_id,
                status=ReactionJob.Status.QUEUED,
            )
        )
        assert len(rows) == 1
        assert set(rows[0].targets) == {
            str(target_a.artifact_id),
            str(target_b.artifact_id),
        }
    finally:
        TenantContext.clear_tenant()


def test_trace_link_service_delete_enqueues_job(env):
    _sum_rule(env)
    req = _item(env, Requirement, b=0)
    risk = _item(env, Risk, cost=5)
    link = _link(env, risk, req)
    ReactionJob.objects.all().delete()

    TraceLinkService().delete_trace_link(link.id, env.ctx)
    assert len(_queued(env)) == 1
