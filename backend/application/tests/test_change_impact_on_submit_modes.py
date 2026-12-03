"""D5 (2026-12-03) — ``change_impact.impact_on_submit``: ``inline`` vs ``async``.

Option B is binding: ``inline`` stays the default and is today's behaviour (the
analysis completes before the transition, the gate re-checks it). ``async`` is an
explicit refresh opt-in — it must **not** create a pending run before the
transition, and it must **not** open the gate:

* with a completed run present, exactly one refresh is enqueued after commit and
  the submit itself is validated against that completed run;
* without one, nothing is enqueued and the gate keeps answering
  ``CHANGE_IMPACT_MISSING``.

The last test pins the hash decision: adding the key (and changing it) must not
mark an existing completed run ``stale``.
"""
from __future__ import annotations

import pytest

from application.base import ChangeImpactMissingError
from application.change_impact_policy import (
    IMPACT_ON_SUBMIT_DEFAULT,
    IMPACT_ON_SUBMIT_KEY,
    TRIGGER_KEY,
    resolved_policy,
)
from application.change_impact_summary import latest_completed_run
from application.change_impact_tasks import run_change_impact_analysis
from application.models import ChangeImpactRun
from application.preference_service import PreferenceService
from application.workflow_facade import WorkflowFacade
from persistence.tests.factories import ctx_for_user, make_user

from ._change_impact_gate_helpers import (
    add_affected,
    analyze,
    gate_env,
    make_artifact,
)

pytestmark = pytest.mark.django_db


@pytest.fixture
def dispatches(monkeypatch) -> list[dict]:
    """Record ``run_change_impact_analysis.delay`` calls instead of running."""
    calls: list[dict] = []
    monkeypatch.setattr(
        run_change_impact_analysis, "delay", lambda **kw: calls.append(kw)
    )
    return calls


def _set_values(env, values: dict) -> None:
    """Write workspace-level policy rows for the calling admin."""
    admin = ctx_for_user(
        env.tenant,
        make_user(env.tenant),
        workspace=env.workspace,
        roles=("admin",),
    )
    PreferenceService().set_level(
        admin,
        scope="workspace",
        workspace_id=env.workspace.id,
        values=values,
    )


def _submit(env):
    return WorkflowFacade().transition(
        env.cr.id,
        "submitted",
        "submit it",
        env.ctx,
        item_type="ChangeRequest",
        workspace_id=env.workspace.id,
    )


def test_default_mode_is_inline_and_runs_before_the_transition() -> None:
    with gate_env() as env:
        add_affected(env, make_artifact(env, "root"))

        default = resolved_policy(
            tenant_id=env.tenant.id, workspace_id=env.workspace.id
        )["effective"][IMPACT_ON_SUBMIT_KEY]
        assert default == IMPACT_ON_SUBMIT_DEFAULT == "inline"

        _set_values(env, {TRIGGER_KEY: "on_submit"})  # mode stays at its default
        assert _submit(env).new_state == "submitted"

        run = latest_completed_run(env.cr.id)
        assert run is not None and run.trigger == "on_submit"


def test_async_enqueues_exactly_one_refresh_after_commit(
    dispatches, django_capture_on_commit_callbacks
) -> None:
    with gate_env() as env:
        add_affected(env, make_artifact(env, "root"))

        # The policy must be in place *before* the run: the policy hash is part
        # of the gate fingerprint, so changing the trigger after the run would
        # legitimately make it stale.
        _set_values(
            env,
            {TRIGGER_KEY: "on_submit", IMPACT_ON_SUBMIT_KEY: "async"},
        )
        completed = analyze(env)
        assert completed.status == ChangeImpactRun.Status.COMPLETED

        with django_capture_on_commit_callbacks(execute=True):
            result = _submit(env)

        # The gate validated the pre-existing completed run; the refresh is a
        # follow-up, not a prerequisite.
        assert result.new_state == "submitted"
        assert latest_completed_run(env.cr.id).id == completed.id
        assert len(dispatches) == 1
        assert dispatches[0]["trigger"] == "on_submit"
        pending = ChangeImpactRun.objects.filter(
            change_request_id=env.cr.id,
            status=ChangeImpactRun.Status.PENDING,
        )
        assert pending.count() == 1
        assert ChangeImpactRun.objects.filter(change_request_id=env.cr.id).count() == 2


def test_async_without_a_completed_run_keeps_the_gate_closed(
    dispatches, django_capture_on_commit_callbacks
) -> None:
    with gate_env() as env:
        add_affected(env, make_artifact(env, "root"))
        _set_values(
            env,
            {TRIGGER_KEY: "on_submit", IMPACT_ON_SUBMIT_KEY: "async"},
        )

        with django_capture_on_commit_callbacks(execute=True):
            with pytest.raises(ChangeImpactMissingError) as excinfo:
                _submit(env)

        assert excinfo.value.error_code == "CHANGE_IMPACT_MISSING"
        assert dispatches == []
        assert ChangeImpactRun.objects.filter(change_request_id=env.cr.id).count() == 0


def test_the_new_key_does_not_stale_an_existing_completed_run() -> None:
    """The hash exclusion keeps a shipped run valid after the key appears."""
    with gate_env() as env:
        add_affected(env, make_artifact(env, "root"))
        run = analyze(env)
        assert env.engine.recheck_gate_fingerprint(run) is True

        # Only the new key changes; the analytical policy (trigger, caps, ...)
        # is untouched, so the fingerprint must still match.
        _set_values(env, {IMPACT_ON_SUBMIT_KEY: "async"})
        assert env.engine.recheck_gate_fingerprint(run) is True

        # And flipping it again changes nothing either.
        _set_values(env, {IMPACT_ON_SUBMIT_KEY: "inline"})
        assert env.engine.recheck_gate_fingerprint(run) is True
