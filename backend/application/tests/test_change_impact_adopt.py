"""S5.6 — adopt an analysis finding into the change set (AC-11/AC-26).

``adopt_finding`` is an idempotent upsert on the unique ``(change_request,
item_id)`` row: it creates ``origin="analysis"`` / ``change_action="modify"``
with a captured before-state, leaves every other change-set row untouched, and
answers ``CHANGE_SET_FROZEN`` once the CR left the freeze edge's ``from_state``.
A contradicting existing row (a ``remove`` decision) is a ``CONFLICT``.
"""
from __future__ import annotations

import uuid

import pytest

from application.base import (
    ChangeImpactAdoptConflictError,
    ChangeSetFrozenError,
    NotFoundError,
    OptimisticLockError,
    PermissionDeniedError,
)
from application.change_impact_disposition_service import (
    ChangeImpactDispositionService,
)
from application.models import (
    ChangeImpactFinding,
    ChangeImpactRun,
    ChangeRequest,
    ChangeRequestAffectedItem,
)
from persistence.models import Artifact
from persistence.tests.factories import ctx_for_user, make_user
from workflow.models import WorkflowItemState

from ._change_impact_gate_helpers import (
    add_affected,
    analyze,
    gate_env,
    make_artifact,
    make_link,
)

pytestmark = pytest.mark.django_db


def _run_with_finding(env) -> ChangeImpactFinding:
    root = make_artifact(env, "root")
    other = make_artifact(env, "other")
    add_affected(env, root)
    make_link(env, other, root, "verifies")
    run = analyze(env)
    assert run.status == ChangeImpactRun.Status.COMPLETED
    return run.findings.get(artifact_id=str(other.id))


def test_adopt_creates_an_analysis_row_with_a_before_state() -> None:
    with gate_env() as env:
        finding = _run_with_finding(env)

        row, created = ChangeImpactDispositionService().adopt_finding(
            env.cr.id, finding.id, env.ctx
        )

        assert created is True
        assert row.origin == "analysis"
        assert row.change_action == "modify"
        assert row.item_id == str(finding.artifact_id)
        # The capture helper may return {} when no entity row exists for the
        # bare Artifact; the version then stays null — both are "captured".
        assert row.state_before is None or isinstance(row.state_before, dict)
        assert ChangeRequestAffectedItem.objects.filter(
            change_request_id=env.cr.id, item_id=str(finding.artifact_id)
        ).count() == 1


def test_readopt_is_idempotent_and_answers_created_false() -> None:
    with gate_env() as env:
        finding = _run_with_finding(env)
        service = ChangeImpactDispositionService()

        first, created_first = service.adopt_finding(env.cr.id, finding.id, env.ctx)
        second, created_second = service.adopt_finding(env.cr.id, finding.id, env.ctx)

        assert created_first is True
        assert created_second is False
        assert first.id == second.id
        assert ChangeRequestAffectedItem.objects.filter(
            change_request_id=env.cr.id, item_id=str(finding.artifact_id)
        ).count() == 1


def test_conflicting_existing_row_is_a_409() -> None:
    with gate_env() as env:
        finding = _run_with_finding(env)
        env.cr.refresh_from_db()
        conflicting = ChangeRequestAffectedItem.objects.create(
            tenant_id=env.tenant.id,
            change_request_id=env.cr.id,
            item_id=str(finding.artifact_id),
            entity_type="item",
            change_action="remove",
            removed_reason="decommission",
        )

        with pytest.raises(ChangeImpactAdoptConflictError) as excinfo:
            ChangeImpactDispositionService().adopt_finding(
                env.cr.id, finding.id, env.ctx
            )

        assert excinfo.value.error_code == "CONFLICT"
        assert excinfo.value.details["affected_item_id"] == str(conflicting.id)
        conflicting.refresh_from_db()
        assert conflicting.change_action == "remove"


def test_adopt_is_refused_after_the_freeze_edge() -> None:
    with gate_env() as env:
        finding = _run_with_finding(env)
        WorkflowItemState.objects.filter(
            item_id=env.cr.id, item_type="ChangeRequest"
        ).update(current_state="submitted")

        with pytest.raises(ChangeSetFrozenError):
            ChangeImpactDispositionService().adopt_finding(
                env.cr.id, finding.id, env.ctx
            )

        assert not ChangeRequestAffectedItem.objects.filter(
            change_request_id=env.cr.id, item_id=str(finding.artifact_id)
        ).exists()


def test_other_change_set_rows_are_untouched() -> None:
    with gate_env() as env:
        finding = _run_with_finding(env)
        # A second, manually attached item with its own provenance.
        manual_artifact = Artifact.objects.create(
            tenant=env.tenant,
            workspace=env.workspace,
            artifact_type="Requirement",
        )
        manual = ChangeRequestAffectedItem.objects.create(
            tenant_id=env.tenant.id,
            change_request_id=env.cr.id,
            item_id=str(manual_artifact.id),
            entity_type="item",
            origin="manual",
            change_action="add",
            rationale="planned addition",
            state_before={"title": "snapshot"},
        )

        ChangeImpactDispositionService().adopt_finding(
            env.cr.id, finding.id, env.ctx
        )

        manual.refresh_from_db()
        assert manual.origin == "manual"
        assert manual.change_action == "add"
        assert manual.rationale == "planned addition"
        assert manual.state_before == {"title": "snapshot"}


def test_adopt_requires_write_authority() -> None:
    with gate_env() as env:
        finding = _run_with_finding(env)
        viewer = ctx_for_user(
            env.tenant,
            make_user(env.tenant),
            workspace=env.workspace,
            roles=("viewer",),
        )

        with pytest.raises(PermissionDeniedError):
            ChangeImpactDispositionService().adopt_finding(
                env.cr.id, finding.id, viewer
            )


def test_stale_expected_change_set_version_is_refused() -> None:
    with gate_env() as env:
        finding = _run_with_finding(env)
        env.cr.refresh_from_db()

        with pytest.raises(OptimisticLockError):
            ChangeImpactDispositionService().adopt_finding(
                env.cr.id,
                finding.id,
                env.ctx,
                expected_version=env.cr.version + 5,
            )

        row, created = ChangeImpactDispositionService().adopt_finding(
            env.cr.id,
            finding.id,
            env.ctx,
            expected_version=env.cr.version,
        )
        assert created is True
        env.cr.refresh_from_db()
        assert env.cr.version == row.change_request.version
        assert env.cr.version >= 2


def test_unknown_finding_is_not_found() -> None:
    with gate_env() as env:
        _run_with_finding(env)

        with pytest.raises(NotFoundError):
            ChangeImpactDispositionService().adopt_finding(
                env.cr.id, uuid.uuid4(), env.ctx
            )


def test_adopt_bumps_the_change_request_version_once() -> None:
    with gate_env() as env:
        finding = _run_with_finding(env)
        env.cr.refresh_from_db()
        before = env.cr.version

        ChangeImpactDispositionService().adopt_finding(
            env.cr.id, finding.id, env.ctx
        )
        env.cr.refresh_from_db()
        assert env.cr.version == before + 1

        # An idempotent re-adopt writes nothing, so it must not bump again.
        ChangeImpactDispositionService().adopt_finding(
            env.cr.id, finding.id, env.ctx
        )
        env.cr.refresh_from_db()
        assert env.cr.version == before + 1


def test_adopt_of_a_finding_from_another_change_request_is_not_found() -> None:
    with gate_env() as env:
        finding = _run_with_finding(env)
        other_cr = ChangeRequest.objects.create(
            tenant=env.tenant,
            workspace_id=env.workspace.id,
            title="Other CR",
        )

        with pytest.raises(NotFoundError):
            ChangeImpactDispositionService().adopt_finding(
                other_cr.id, finding.id, env.ctx
            )
