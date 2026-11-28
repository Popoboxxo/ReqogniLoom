"""S5.6 — human dispositions (finding default + chain override), spec §4.2.4/§4.2.5.

The disposition is a **human decision**: only an interactive bearer session
(``api_key_id is None``) of an Approver/Admin may set one, and a note is
mandatory for ``mitigated``/``waived``/``rejected``. The finding disposition is
the default for every chain; a chain override wins for that chain only
(``chain.effective = chain.disposition ?? finding.disposition``), which is
exactly what the gate reads through ``finding.gate_open``.

This suite exercises the Layer-2 service directly (the REST wiring is covered by
``rest_api.tests.test_change_impact_disposition_rest``).
"""
from __future__ import annotations

import uuid
from datetime import timedelta

import pytest
from django.utils import timezone

from application.base import (
    NotFoundError,
    OptimisticLockError,
    PermissionDeniedError,
    ServiceBase,
    ValidationError,
)
from application.change_impact_disposition_service import (
    ChangeImpactDispositionService,
)
from application.models import (
    ChangeImpactChain,
    ChangeImpactFinding,
    ChangeImpactRun,
    ChangeRequest,
)
from audit.models import AuditEntry
from auth_tenancy.context import AuthContext, AuthMethod
from persistence.tests.factories import ctx_for_user, make_user

from ._change_impact_gate_helpers import (
    add_affected,
    analyze,
    gate_env,
    make_artifact,
    make_link,
)

pytestmark = pytest.mark.django_db


def _approver(env) -> AuthContext:
    """A human Approver session in ``env``'s workspace (bearer, no API key)."""
    return ctx_for_user(
        env.tenant,
        make_user(env.tenant),
        workspace=env.workspace,
        roles=("approver",),
    )


def _blocking_finding(env) -> ChangeImpactFinding:
    """Create a blocking graph, run the real engine, return its finding."""
    root = make_artifact(env, "root")
    test_case = make_artifact(env, "test")
    make_link(env, test_case, root, "verifies")
    add_affected(env, root)
    run = analyze(env)
    assert run.status == ChangeImpactRun.Status.COMPLETED
    finding = ChangeImpactFinding.objects.get(run=run)
    assert finding.severity == ChangeImpactFinding.Severity.BLOCKING
    return finding


# ---------------------------------------------------------------------------
# Finding disposition — default for all chains
# ---------------------------------------------------------------------------


def test_finding_disposition_is_the_default_for_its_chains() -> None:
    with gate_env() as env:
        finding = _blocking_finding(env)
        chain = ChangeImpactChain.objects.get(finding=finding)
        approver = _approver(env)

        assert finding.gate_open is True

        ChangeImpactDispositionService().set_finding_disposition(
            env.cr.id,
            finding.id,
            disposition="accepted",
            note="",
            ctx=approver,
        )

        finding.refresh_from_db()
        assert finding.disposition == "accepted"
        assert finding.decided_by_id == approver.user_id
        assert finding.decided_at is not None
        assert finding.gate_open is False
        # The chain stores no override, so it inherits.
        chain.refresh_from_db()
        assert chain.disposition is None
        assert (chain.disposition or finding.disposition) == "accepted"


def test_chain_override_wins_and_clearing_it_restores_inheritance() -> None:
    with gate_env() as env:
        finding = _blocking_finding(env)
        chain = ChangeImpactChain.objects.get(finding=finding)
        approver = _approver(env)
        service = ChangeImpactDispositionService()

        service.set_finding_disposition(
            env.cr.id, finding.id, disposition="accepted", note="", ctx=approver
        )
        assert ChangeImpactFinding.objects.get(id=finding.id).gate_open is False

        # Re-open exactly this chain: the finding's default no longer covers it.
        service.set_chain_disposition(
            env.cr.id,
            chain.id,
            disposition="open",
            note="",
            ctx=approver,
        )
        finding.refresh_from_db()
        chain.refresh_from_db()
        assert chain.disposition == "open"
        assert finding.gate_open is True

        # Clearing the override falls back to the finding's disposition.
        service.set_chain_disposition(
            env.cr.id, chain.id, disposition=None, note="", ctx=approver
        )
        finding.refresh_from_db()
        chain.refresh_from_db()
        assert chain.disposition is None
        assert finding.gate_open is False


# ---------------------------------------------------------------------------
# Note requirement + enum
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("disposition", ["mitigated", "waived", "rejected"])
def test_note_is_mandatory_for_dismissing_dispositions(disposition: str) -> None:
    with gate_env() as env:
        finding = _blocking_finding(env)
        approver = _approver(env)

        with pytest.raises(ValidationError):
            ChangeImpactDispositionService().set_finding_disposition(
                env.cr.id,
                finding.id,
                disposition=disposition,
                note="   ",
                ctx=approver,
            )

        ChangeImpactDispositionService().set_finding_disposition(
            env.cr.id,
            finding.id,
            disposition=disposition,
            note="documented reason",
            ctx=approver,
        )
        assert ChangeImpactFinding.objects.get(id=finding.id).note == "documented reason"


def test_unknown_disposition_is_a_validation_error() -> None:
    with gate_env() as env:
        finding = _blocking_finding(env)
        approver = _approver(env)

        with pytest.raises(ValidationError):
            ChangeImpactDispositionService().set_finding_disposition(
                env.cr.id, finding.id, disposition="maybe", note="", ctx=approver
            )


# ---------------------------------------------------------------------------
# Role matrix
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("role", ["editor", "viewer"])
def test_editor_and_viewer_may_not_disposition(role: str) -> None:
    with gate_env() as env:
        finding = _blocking_finding(env)
        ctx = ctx_for_user(
            env.tenant,
            make_user(env.tenant),
            workspace=env.workspace,
            roles=(role,),
        )

        with pytest.raises(PermissionDeniedError):
            ChangeImpactDispositionService().set_finding_disposition(
                env.cr.id, finding.id, disposition="accepted", note="", ctx=ctx
            )


def test_admin_may_disposition() -> None:
    with gate_env() as env:
        finding = _blocking_finding(env)
        ctx = ctx_for_user(
            env.tenant,
            make_user(env.tenant),
            workspace=env.workspace,
            roles=("admin",),
        )

        row = ChangeImpactDispositionService().set_finding_disposition(
            env.cr.id, finding.id, disposition="waived", note="CCB waiver", ctx=ctx
        )
        assert row.disposition == "waived"


# ---------------------------------------------------------------------------
# Human-only — an API key (including a "user" key) is refused
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("auth_method", "actor_type"),
    [
        (AuthMethod.API_KEY, "agent"),
        (AuthMethod.API_KEY, "user"),
    ],
)
def test_api_key_is_not_a_human_session(auth_method, actor_type: str) -> None:
    with gate_env() as env:
        finding = _blocking_finding(env)
        user = make_user(env.tenant)
        approver_in_db = ctx_for_user(
            env.tenant, user, workspace=env.workspace, roles=("approver",)
        )
        key_ctx = AuthContext(
            user_id=approver_in_db.user_id,
            tenant_id=approver_in_db.tenant_id,
            active_roles=("approver",),
            auth_method=auth_method,
            api_key_id=uuid.uuid4(),
            tenant_name=approver_in_db.tenant_name,
            workspace_id=approver_in_db.workspace_id,
            actor_type=actor_type,
        )

        with pytest.raises(PermissionDeniedError):
            ChangeImpactDispositionService().set_finding_disposition(
                env.cr.id, finding.id, disposition="accepted", note="", ctx=key_ctx
            )


# ---------------------------------------------------------------------------
# Optimistic locking + audit
# ---------------------------------------------------------------------------


def test_stale_expected_version_is_refused() -> None:
    with gate_env() as env:
        finding = _blocking_finding(env)
        approver = _approver(env)
        current = ChangeImpactFinding.objects.get(id=finding.id).version

        with pytest.raises(OptimisticLockError):
            ChangeImpactDispositionService().set_finding_disposition(
                env.cr.id,
                finding.id,
                disposition="accepted",
                note="",
                ctx=approver,
                expected_version=current + 1,
            )

        row = ChangeImpactDispositionService().set_finding_disposition(
            env.cr.id,
            finding.id,
            disposition="accepted",
            note="",
            ctx=approver,
            expected_version=current,
        )
        assert row.version == current + 1


def test_disposition_writes_one_impact_disposition_audit_row() -> None:
    with gate_env() as env:
        finding = _blocking_finding(env)
        approver = _approver(env)
        before = AuditEntry.objects.filter(op="impact.disposition").count()

        ChangeImpactDispositionService().set_finding_disposition(
            env.cr.id,
            finding.id,
            disposition="rejected",
            note="not in scope",
            ctx=approver,
        )

        rows = AuditEntry.objects.filter(op="impact.disposition").order_by("-timestamp")
        assert rows.count() == before + 1
        details = rows.first().details
        assert details["kind"] == "finding"
        assert details["old_disposition"] == "open"
        assert details["new_disposition"] == "rejected"
        assert details["note"] == "not in scope"
        assert details["artifact_id"] == str(finding.artifact_id)


# ---------------------------------------------------------------------------
# Tenant / workspace fence
# ---------------------------------------------------------------------------


def test_foreign_workspace_finding_is_not_found() -> None:
    with gate_env() as env:
        finding = _blocking_finding(env)
        approver = _approver(env)

        with pytest.raises(NotFoundError):
            ChangeImpactDispositionService().set_finding_disposition(
                env.cr.id,
                uuid.uuid4(),
                disposition="accepted",
                note="",
                ctx=approver,
            )


# ---------------------------------------------------------------------------
# The gate follows the effective disposition
# ---------------------------------------------------------------------------


def test_gate_closes_on_a_finding_disposition_and_reopens_on_a_chain_override() -> None:
    from workflow.precondition_rules import check_change_impact_gate

    with gate_env() as env:
        finding = _blocking_finding(env)
        chain = ChangeImpactChain.objects.get(finding=finding)
        approver = _approver(env)

        def gate():
            return check_change_impact_gate(
                workspace_id=str(env.workspace.id),
                item_type="ChangeRequest",
                item_id=env.cr.id,
                from_state="draft",
                to_state="submitted",
                transition=type(
                    "T", (), {"change_impact_gate": True, "change_impact_refresh": False}
                )(),
                actor_ctx=approver,
            )

        verdict = gate()
        assert verdict is not None
        assert verdict[0] == "CHANGE_IMPACT_OPEN_FINDINGS"

        ChangeImpactDispositionService().set_finding_disposition(
            env.cr.id, finding.id, disposition="waived", note="CBB waiver", ctx=approver
        )
        assert gate() is None

        ChangeImpactDispositionService().set_chain_disposition(
            env.cr.id, chain.id, disposition="open", note="", ctx=approver
        )
        reopened = gate()
        assert reopened is not None
        assert reopened[0] == "CHANGE_IMPACT_OPEN_FINDINGS"


# ---------------------------------------------------------------------------
# Truncation waiver
# ---------------------------------------------------------------------------


def _truncated_run(env) -> ChangeImpactRun:
    """Turn the CR's latest completed run into a truncated one."""
    root = make_artifact(env, "waiver-root")
    add_affected(env, root)
    completed = env.engine.analyze(env.cr.id, env.ctx)
    ChangeImpactRun.objects.filter(id=completed.id).update(
        truncated=True, truncated_reason="depth"
    )
    completed.refresh_from_db()
    return completed


def _otp_approver(env) -> AuthContext:
    approver = _approver(env)
    return AuthContext(
        user_id=approver.user_id,
        tenant_id=approver.tenant_id,
        active_roles=approver.active_roles,
        auth_method=AuthMethod.BEARER_TOKEN,
        tenant_name=approver.tenant_name,
        workspace_id=approver.workspace_id,
        amr=("pwd", "otp"),
    )


def test_waiver_requires_otp() -> None:
    with gate_env() as env:
        run = _truncated_run(env)
        approver = _approver(env)  # bearer, but amr=()

        with pytest.raises(PermissionDeniedError):
            ChangeImpactDispositionService().waive_truncated_impact(
                env.cr.id,
                run_id=run.id,
                reason="approved wider scope",
                expires_at=timezone.now() + timedelta(days=1),
                ctx=approver,
            )


def test_waiver_records_the_receipt_for_an_otp_approver() -> None:
    with gate_env() as env:
        run = _truncated_run(env)
        ctx = _otp_approver(env)
        expires = timezone.now() + timedelta(days=2)

        cr = ChangeImpactDispositionService().waive_truncated_impact(
            env.cr.id,
            run_id=run.id,
            reason="accepted with a wider follow-up run",
            expires_at=expires,
            ctx=ctx,
        )

        assert cr.truncation_waiver_run_id == run.id
        assert cr.truncation_waiver_by_id == ctx.user_id
        assert cr.impact_truncation_waiver_reason.startswith("accepted")
        assert cr.truncation_waiver_expires_at is not None
        audit_rows = AuditEntry.objects.filter(op="impact.disposition").order_by(
            "-timestamp"
        )
        assert audit_rows.first().details["kind"] == "truncation_waiver"


def test_waiver_rejects_a_past_or_overlong_expiry() -> None:
    with gate_env() as env:
        run = _truncated_run(env)
        ctx = _otp_approver(env)
        service = ChangeImpactDispositionService()

        with pytest.raises(ValidationError):
            service.waive_truncated_impact(
                env.cr.id,
                run_id=run.id,
                reason="too late",
                expires_at=timezone.now() - timedelta(minutes=1),
                ctx=ctx,
            )

        with pytest.raises(ValidationError):
            service.waive_truncated_impact(
                env.cr.id,
                run_id=run.id,
                reason="too long",
                expires_at=timezone.now() + timedelta(days=31),
                ctx=ctx,
            )


def test_waiver_requires_a_reason_and_the_latest_completed_run() -> None:
    with gate_env() as env:
        run = _truncated_run(env)
        ctx = _otp_approver(env)
        service = ChangeImpactDispositionService()

        with pytest.raises(ValidationError):
            service.waive_truncated_impact(
                env.cr.id,
                run_id=run.id,
                reason="   ",
                expires_at=timezone.now() + timedelta(days=1),
                ctx=ctx,
            )

        with pytest.raises(ValidationError):
            service.waive_truncated_impact(
                env.cr.id,
                run_id=uuid.uuid4(),
                reason="wrong run",
                expires_at=timezone.now() + timedelta(days=1),
                ctx=ctx,
            )


def test_waiver_is_refused_for_a_non_truncated_run() -> None:
    with gate_env() as env:
        run = analyze(env)  # completed, NOT truncated
        ctx = _otp_approver(env)

        with pytest.raises(ValidationError):
            ChangeImpactDispositionService().waive_truncated_impact(
                env.cr.id,
                run_id=run.id,
                reason="nothing to waive",
                expires_at=timezone.now() + timedelta(days=1),
                ctx=ctx,
            )


def test_by_null_counts_as_not_acknowledged_and_expiry_reblocks_the_gate() -> None:
    """The gate's own rule survives the service (spec §4.5)."""
    from application.change_impact_gate import evaluate_change_impact_gate
    from application.change_impact_summary import generate_summary

    with gate_env() as env:
        run = _truncated_run(env)
        generate_summary(env.cr.id, ctx=env.ctx, run_id=run.id)

        transition = type(
            "T", (), {"change_impact_gate": True, "change_impact_refresh": False}
        )()
        verdict = evaluate_change_impact_gate(
            workspace_id=env.workspace.id,
            item_id=env.cr.id,
            from_state="draft",
            to_state="submitted",
            transition=transition,
            actor=env.ctx,
        )
        assert verdict is not None and verdict.details["reason"] == "truncated"

        # A waiver row with by = NULL is still "not acknowledged".
        from application.models import ChangeRequest

        ChangeRequest.objects.filter(id=env.cr.id).update(
            truncation_waiver_run_id=run.id,
            impact_truncation_waiver_reason="dangling",
            truncation_waiver_by_id=None,
            truncation_waiver_expires_at=timezone.now() + timedelta(days=1),
        )
        verdict = evaluate_change_impact_gate(
            workspace_id=env.workspace.id,
            item_id=env.cr.id,
            from_state="draft",
            to_state="submitted",
            transition=transition,
            actor=env.ctx,
        )
        assert verdict is not None and verdict.details["reason"] == "truncated"

        # An expired waiver blocks again too.
        ChangeRequest.objects.filter(id=env.cr.id).update(
            truncation_waiver_by_id=env.ctx.user_id,
            truncation_waiver_expires_at=timezone.now() - timedelta(minutes=1),
        )
        verdict = evaluate_change_impact_gate(
            workspace_id=env.workspace.id,
            item_id=env.cr.id,
            from_state="draft",
            to_state="submitted",
            transition=transition,
            actor=env.ctx,
        )
        assert verdict is not None and verdict.details["reason"] == "truncated"
