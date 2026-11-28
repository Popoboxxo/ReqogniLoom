"""S5.2b — the shared structured change-impact gate (spec §4.5).

Every refusal code in the spec's precedence, the root binding, the truncation
waiver (including ``by IS NULL`` and an expired waiver), the summary binding,
the refresh edge re-check and the fail-closed policy seam.

The gate itself lives in ``application.change_impact_gate`` and is invoked
through ``workflow.precondition_rules.check_change_impact_gate`` exactly as the
``TransitionValidator`` does. Real rows throughout; no mocked ORM.
"""
from __future__ import annotations

from datetime import timedelta
from uuid import uuid4

import pytest

from application.models import ChangeImpactFinding, ChangeImpactRun, ChangeRequest
from persistence.models import Artifact
from presets.exceptions import PresetPolicyUnavailable
from workflow.precondition_rules import (
    EC_CHANGE_IMPACT_INCOMPLETE,
    EC_CHANGE_IMPACT_MISSING,
    EC_CHANGE_IMPACT_OPEN_FINDINGS,
    EC_CHANGE_IMPACT_POLICY_UNAVAILABLE,
    EC_CHANGE_IMPACT_RUNNING,
    EC_CHANGE_IMPACT_STALE,
)

from ._change_impact_gate_helpers import (
    add_affected,
    analyze,
    evaluate,
    gate_env,
    make_artifact,
    make_link,
    transition_dto,
    valid_waiver,
)

pytestmark = pytest.mark.django_db


def _details(result) -> dict:
    assert result is not None
    return result[2]


# ---------------------------------------------------------------------------
# Green path + precedence guards
# ---------------------------------------------------------------------------


def test_fresh_analysis_passes_the_gate() -> None:
    with gate_env() as env:
        root = make_artifact(env, "root")
        add_affected(env, root)
        analyze(env)

        assert evaluate(env) is None


def test_policy_lookup_failure_blocks(monkeypatch) -> None:
    with gate_env() as env:

        def _boom(_workspace_id: str) -> bool:
            raise PresetPolicyUnavailable(
                workspace_id=str(env.workspace.id),
                feature_key="structured_change_impact",
                reason="lookup down",
            )

        monkeypatch.setattr(
            "presets.services.structured_change_impact_enabled_strict", _boom
        )

        result = evaluate(env)
        assert result[0] == EC_CHANGE_IMPACT_POLICY_UNAVAILABLE
        assert _details(result)["reason"] == "policy_unavailable"


def test_empty_change_set_is_incomplete() -> None:
    with gate_env() as env:
        result = evaluate(env)
        assert result[0] == EC_CHANGE_IMPACT_INCOMPLETE
        assert _details(result)["reason"] == "change_set"


def test_running_run_precedes_truncated() -> None:
    with gate_env() as env:
        root = make_artifact(env, "root")
        add_affected(env, root)
        run = analyze(env)
        ChangeImpactRun.objects.filter(id=run.id).update(
            status=ChangeImpactRun.Status.RUNNING, truncated=True
        )

        result = evaluate(env)
        assert result[0] == EC_CHANGE_IMPACT_RUNNING
        assert _details(result)["run_id"] == str(run.id)
        assert _details(result)["status"] == "running"


# ---------------------------------------------------------------------------
# Truncation + waiver
# ---------------------------------------------------------------------------


def test_truncated_run_blocks_without_a_waiver() -> None:
    with gate_env() as env:
        root = make_artifact(env, "root")
        add_affected(env, root)
        run = analyze(env)
        ChangeImpactRun.objects.filter(id=run.id).update(
            truncated=True, truncated_reason="nodes"
        )

        result = evaluate(env)
        assert result[0] == EC_CHANGE_IMPACT_INCOMPLETE
        assert _details(result)["reason"] == "truncated"


def test_truncated_run_passes_with_a_valid_waiver() -> None:
    with gate_env() as env:
        root = make_artifact(env, "root")
        add_affected(env, root)
        run = analyze(env)
        ChangeImpactRun.objects.filter(id=run.id).update(
            truncated=True, truncated_reason="nodes"
        )
        valid_waiver(env, run)

        assert evaluate(env) is None


def test_waiver_with_null_by_is_not_acknowledged() -> None:
    with gate_env() as env:
        root = make_artifact(env, "root")
        add_affected(env, root)
        run = analyze(env)
        ChangeImpactRun.objects.filter(id=run.id).update(
            truncated=True, truncated_reason="nodes"
        )
        valid_waiver(env, run)
        ChangeRequest.objects.filter(id=env.cr.id).update(
            truncation_waiver_by_id=None
        )

        result = evaluate(env)
        assert result[0] == EC_CHANGE_IMPACT_INCOMPLETE
        assert _details(result)["reason"] == "truncated"


def test_expired_waiver_blocks_again() -> None:
    with gate_env() as env:
        root = make_artifact(env, "root")
        add_affected(env, root)
        run = analyze(env)
        ChangeImpactRun.objects.filter(id=run.id).update(
            truncated=True, truncated_reason="nodes"
        )
        valid_waiver(env, run)
        from django.utils import timezone

        ChangeRequest.objects.filter(id=env.cr.id).update(
            truncation_waiver_expires_at=timezone.now() - timedelta(minutes=1)
        )

        result = evaluate(env)
        assert result[0] == EC_CHANGE_IMPACT_INCOMPLETE
        assert _details(result)["reason"] == "truncated"


def test_waiver_for_a_different_run_does_not_apply() -> None:
    with gate_env() as env:
        root = make_artifact(env, "root")
        add_affected(env, root)
        run = analyze(env)
        ChangeImpactRun.objects.filter(id=run.id).update(
            truncated=True, truncated_reason="nodes"
        )
        valid_waiver(env, run)
        ChangeRequest.objects.filter(id=env.cr.id).update(
            truncation_waiver_run_id=uuid4()
        )

        result = evaluate(env)
        assert result[0] == EC_CHANGE_IMPACT_INCOMPLETE


# ---------------------------------------------------------------------------
# Missing / failed / roots
# ---------------------------------------------------------------------------


def test_never_ran_is_missing_never() -> None:
    with gate_env() as env:
        add_affected(env, make_artifact(env, "root"))
        result = evaluate(env)
        assert result[0] == EC_CHANGE_IMPACT_MISSING
        assert _details(result)["reason"] == "never"


def test_only_failed_run_is_missing_failed() -> None:
    with gate_env() as env:
        root = make_artifact(env, "root")
        add_affected(env, root)
        run = analyze(env)
        ChangeImpactRun.objects.filter(id=run.id).update(
            status=ChangeImpactRun.Status.FAILED
        )

        result = evaluate(env)
        assert result[0] == EC_CHANGE_IMPACT_MISSING
        assert _details(result)["reason"] == "failed"


def test_a_later_failed_run_does_not_invalidate_the_completed_one() -> None:
    with gate_env() as env:
        root = make_artifact(env, "root")
        add_affected(env, root)
        analyze(env)
        ChangeImpactRun.objects.create(
            tenant=env.tenant,
            change_request=env.cr,
            workspace_id=env.workspace.id,
            status=ChangeImpactRun.Status.FAILED,
            trigger=ChangeImpactRun.Trigger.MANUAL,
            error="boom",
        )

        assert evaluate(env) is None


def test_root_binding_must_equal_the_change_set() -> None:
    with gate_env() as env:
        root = make_artifact(env, "root")
        other = make_artifact(env, "other")
        add_affected(env, root)
        # An explicit pre-analysis run is not gate-eligible.
        env.engine.analyze(env.cr.id, env.ctx, root_item_ids=[other.id])

        result = evaluate(env)
        assert result[0] == EC_CHANGE_IMPACT_MISSING
        assert _details(result)["reason"] == "roots"


# ---------------------------------------------------------------------------
# Freshness
# ---------------------------------------------------------------------------


def test_content_edit_on_a_frontier_node_is_stale() -> None:
    from persistence.tests.factories import make_requirement

    with gate_env() as env:
        requirement = make_requirement(env.workspace)
        root = make_artifact(env, "root")
        make_link(env, requirement.artifact, root, "derives-from")
        add_affected(env, root)
        analyze(env)
        assert evaluate(env) is None

        requirement.title = "changed after the run"
        requirement.save(update_fields=["title"])

        result = evaluate(env)
        assert result[0] == EC_CHANGE_IMPACT_STALE
        assert _details(result)["reason"] == "fingerprint"


def test_missing_frontier_node_is_stale() -> None:
    from persistence.tests.factories import make_requirement

    with gate_env() as env:
        requirement = make_requirement(env.workspace)
        root = make_artifact(env, "root")
        make_link(env, requirement.artifact, root, "derives-from")
        add_affected(env, root)
        analyze(env)

        Artifact.unscoped.filter(id=requirement.artifact_id).delete()

        result = evaluate(env)
        assert result[0] == EC_CHANGE_IMPACT_STALE


def test_refresh_edge_runs_the_same_freshness_check() -> None:
    from persistence.tests.factories import ctx_for_user, make_requirement, make_user

    with gate_env() as env:
        requirement = make_requirement(env.workspace)
        root = make_artifact(env, "root")
        make_link(env, requirement.artifact, root, "derives-from")
        add_affected(env, root)
        analyze(env)

        requirement.title = "changed before approval"
        requirement.save(update_fields=["title"])

        # A decision edge: act as a different approver, so SoD (correctly
        # checked first) does not mask the freshness verdict.
        approver = ctx_for_user(
            env.tenant,
            make_user(env.tenant),
            workspace=env.workspace,
            roles=("approver", "admin"),
        )
        result = evaluate(
            env,
            to_state="approved",
            transition=transition_dto(gate=False, refresh=True),
            actor=approver,
        )
        assert result[0] == EC_CHANGE_IMPACT_STALE


# ---------------------------------------------------------------------------
# Open blocking findings
# ---------------------------------------------------------------------------


def test_open_blocking_finding_blocks_the_gate() -> None:
    with gate_env() as env:
        root = make_artifact(env, "root")
        add_affected(env, root)
        run = analyze(env)
        ChangeImpactFinding.objects.create(
            tenant=env.tenant,
            run=run,
            artifact_id=str(uuid4()),
            entity_type="Requirement",
            hop_distance=1,
            weight=1,
            severity=ChangeImpactFinding.Severity.BLOCKING,
            origin=ChangeImpactFinding.Origin.DETERMINISTIC,
            via_link_types=["derives-from"],
            chain_count=0,
        )

        result = evaluate(env)
        assert result[0] == EC_CHANGE_IMPACT_OPEN_FINDINGS
        assert _details(result)["count"] == 1


def test_accepted_blocking_finding_does_not_block() -> None:
    with gate_env() as env:
        root = make_artifact(env, "root")
        add_affected(env, root)
        run = analyze(env)
        ChangeImpactFinding.objects.create(
            tenant=env.tenant,
            run=run,
            artifact_id=str(uuid4()),
            entity_type="Requirement",
            hop_distance=1,
            weight=1,
            severity=ChangeImpactFinding.Severity.BLOCKING,
            origin=ChangeImpactFinding.Origin.DETERMINISTIC,
            via_link_types=["derives-from"],
            chain_count=0,
            disposition=ChangeImpactFinding.Disposition.ACCEPTED,
        )

        assert evaluate(env) is None


# ---------------------------------------------------------------------------
# Summary binding
# ---------------------------------------------------------------------------


def test_missing_summary_is_incomplete() -> None:
    with gate_env() as env:
        root = make_artifact(env, "root")
        add_affected(env, root)
        analyze(env, generate=False)

        result = evaluate(env)
        assert result[0] == EC_CHANGE_IMPACT_INCOMPLETE
        assert _details(result)["reason"] == "summary"


def test_summary_bound_to_another_run_is_incomplete() -> None:
    with gate_env() as env:
        root = make_artifact(env, "root")
        add_affected(env, root)
        analyze(env)
        ChangeRequest.objects.filter(id=env.cr.id).update(summary_run_id=uuid4())

        result = evaluate(env)
        assert result[0] == EC_CHANGE_IMPACT_INCOMPLETE
        assert _details(result)["reason"] == "summary"


def test_no_hint_and_no_block_on_standard() -> None:
    with gate_env(tier="standard") as env:
        add_affected(env, make_artifact(env, "root"))
        # No analysis at all — standard must neither block nor hint.
        assert evaluate(env) is None
