"""D-10 — raw ``workspace_id`` foreign keys on the seven plain-UUID entities.

Decision D-10 (user-confirmed 2026-12-04): ``Adr``, ``Risk``, ``Goal``,
``MainGoal``, ``Issue``, ``ChangeRequest`` and ``ChangeImpactRun`` each carry a
plain ``workspace_id`` (``UUIDField``) with no referential integrity. Migration
``persistence/0160_workspace_id_fk_constraints`` adds a real
``FOREIGN KEY (workspace_id) REFERENCES pl_workspace(id)`` as a raw constraint
(staged ``NOT VALID`` -> ``VALIDATE``) without touching the model field, so
``makemigrations`` stays clean.

These tests pin the observable halves of that contract:

* every constraint exists in ``pg_constraint`` as type ``f``, is validated and
  references ``pl_workspace``;
* inserting a row with a random (non-existent) ``workspace_id`` raises
  ``IntegrityError``;
* the reverse/forward cycle drops and restores the constraints;
* the model state matches the migration (no ``makemigrations`` drift).

PostgreSQL-only: the catalog assertions and FK enforcement are skipped on any
other vendor (the project ships PostgreSQL in every environment).
"""

from __future__ import annotations

import uuid
from collections.abc import Callable

import pytest
from django.core.management import call_command
from django.db import IntegrityError, connection, transaction
from django.db.migrations.executor import MigrationExecutor

from persistence.models import (
    Adr,
    Artifact,
    ChangeImpactRun,
    ChangeRequest,
    Goal,
    Issue,
    MainGoal,
    Risk,
    Workspace,
)
from persistence.tests.factories import active_tenant, make_workspace

pytestmark = pytest.mark.django_db(transaction=True)

_APP = "persistence"
_PREV = "0158_change_impact_analysis"
_CURRENT = "0160_workspace_id_fk_constraints"

#: table -> constraint name (mirrors the migration's ``_TABLES``).
_CONSTRAINTS: dict[str, str] = {
    "as_adr": "fk_as_adr_workspace_id",
    "as_risk": "fk_as_risk_workspace_id",
    "as_goal": "fk_as_goal_workspace_id",
    "as_main_goal": "fk_as_main_goal_workspace_id",
    "as_issue": "fk_as_issue_workspace_id",
    "as_change_request": "fk_as_change_request_workspace_id",
    "as_change_impact_run": "fk_as_change_impact_run_workspace_id",
}

#: One model per table above, in the same model-definition order.
_MODELS = (
    "Adr",
    "Risk",
    "Goal",
    "MainGoal",
    "Issue",
    "ChangeRequest",
    "ChangeImpactRun",
)

_IS_POSTGRES = connection.vendor == "postgresql"
_pg_only = pytest.mark.skipif(not _IS_POSTGRES, reason="PostgreSQL-only assertion")


def _constraint_state() -> dict[str, tuple[str, str, bool, str]]:
    """Return ``{conname: (table, contype, convalidated, parent_table)}``."""
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT c.conname, c.conrelid::regclass::text, c.contype, "
            "       c.convalidated, c.confrelid::regclass::text "
            "  FROM pg_constraint c "
            " WHERE c.conname = ANY(%s)",
            [list(_CONSTRAINTS.values())],
        )
        return {row[0]: (row[1], row[2], row[3], row[4]) for row in cursor.fetchall()}


def _artifact(tenant, workspace: Workspace, kind: str) -> Artifact:
    return Artifact.objects.create(
        tenant=tenant,
        workspace=workspace,
        artifact_type=f"{kind}-{uuid.uuid4().hex[:8]}",
    )


def _creators(tenant, workspace: Workspace) -> dict[str, Callable[[uuid.UUID], object]]:
    """Build one ``create(workspace_id)`` callable per model under test.

    A bogus ``workspace_id`` is the only invalid part; every other required
    foreign key points at a real row so the raised ``IntegrityError`` is
    attributable to the workspace FK (not an unrelated parent reference).
    """
    # Valid ChangeRequest for ChangeImpactRun, whose own workspace FK is real.
    valid_cr = ChangeRequest.objects.create(
        tenant=tenant, workspace_id=workspace.id, title="valid CR"
    )

    return {
        "Adr": lambda ws: Adr.objects.create(
            tenant=tenant, workspace_id=ws, title="orphan ADR"
        ),
        "Risk": lambda ws: Risk.objects.create(
            tenant=tenant,
            workspace_id=ws,
            title="orphan risk",
            probability=Risk.Probability.LOW,
            impact=Risk.Impact.LOW,
        ),
        "Issue": lambda ws: Issue.objects.create(
            tenant=tenant, workspace_id=ws, title="orphan issue"
        ),
        "ChangeRequest": lambda ws: ChangeRequest.objects.create(
            tenant=tenant, workspace_id=ws, title="orphan CR"
        ),
        "Goal": lambda ws: Goal.objects.create(
            tenant=tenant,
            artifact=_artifact(tenant, workspace, "Goal"),
            workspace_id=ws,
            lineage_id=uuid.uuid4(),
            sequence_number=1,
            title="orphan goal",
        ),
        "MainGoal": lambda ws: MainGoal.objects.create(
            tenant=tenant,
            artifact=_artifact(tenant, workspace, "MainGoal"),
            workspace_id=ws,
            sequence_number=1,
            content="orphan main goal",
            source="manual",
        ),
        "ChangeImpactRun": lambda ws: ChangeImpactRun.objects.create(
            tenant=tenant,
            workspace_id=ws,
            change_request=valid_cr,
        ),
    }


@_pg_only
def test_constraints_exist_validated_and_reference_pl_workspace() -> None:
    state = _constraint_state()

    assert set(state) == set(_CONSTRAINTS.values()), "a workspace FK is missing"
    for table, name in _CONSTRAINTS.items():
        relname, contype, convalidated, parent = state[name]
        assert relname == table, f"{name} is on {relname}, expected {table}"
        assert contype == "f", f"{name} is not a foreign key"
        assert convalidated is True, f"{name} was never validated"
        assert parent == "pl_workspace", f"{name} references {parent}"


@_pg_only
@pytest.mark.parametrize("model_name", _MODELS)
def test_orphan_workspace_id_is_rejected(model_name: str) -> None:
    with active_tenant() as tenant:
        workspace = make_workspace(tenant)
        create = _creators(tenant, workspace)[model_name]

        with pytest.raises(IntegrityError), transaction.atomic():
            create(uuid.uuid4())


@_pg_only
def test_reverse_drops_constraints_then_forward_restores() -> None:
    executor = MigrationExecutor(connection)
    leaf_targets = executor.loader.graph.leaf_nodes()
    try:
        executor = MigrationExecutor(connection)
        executor.migrate([(_APP, _PREV)])
        assert _constraint_state() == {}, "reverse left a workspace FK behind"

        executor = MigrationExecutor(connection)
        executor.migrate([(_APP, _CURRENT)])
        state = _constraint_state()
        assert set(state) == set(_CONSTRAINTS.values())
        assert all(row[2] for row in state.values()), "restored FK not validated"
    finally:
        executor = MigrationExecutor(connection)
        executor.migrate(leaf_targets)


@pytest.mark.django_db
def test_no_model_state_drift() -> None:
    """The raw-SQL constraints must not require a model/migration change."""
    call_command("makemigrations", "--check", "--dry-run", verbosity=0)
