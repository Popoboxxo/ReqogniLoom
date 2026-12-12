"""Issue #2329 -- the TestPlan ``references`` pairs and their seed migration.

Two halves:

* the catalog: ``references`` accepts a TestPlan on either end, so a plan can
  link to a TestCase or a Requirement in both directions;
* ``0017_merge_test_plan_pairs``: the additive merge into every global template
  and non-customized workspace copy (a customized row is a tenant decision and
  stays untouched), the duplicate-free/idempotent property, and the reverse
  policy -- it refuses to drop a pair a live TraceLink still relies on.
"""
from __future__ import annotations

import importlib
import uuid

import pytest
from django.db import connection
from django.db.migrations.executor import MigrationExecutor

from link_types.builtin import BUILTIN_LINK_TYPES
from link_types.models import WorkspaceLinkTypeDefinition
from persistence.models import Artifact, TraceLink
from persistence.tenancy import TenantContext

pytestmark = pytest.mark.django_db

# A module name starting with a digit cannot be imported with a normal
# ``from ... import``; it is loaded by name like the other data-migration tests.
_MIGRATION = importlib.import_module("link_types.migrations.0017_merge_test_plan_pairs")
MIGRATION_MERGED_PAIRS = _MIGRATION.MERGED_PAIRS

_LINK_TYPES_APP = "link_types"
_PRE_TARGET = (_LINK_TYPES_APP, "0016_widen_vmodel_link_pairs_2349")
_SEED = (_LINK_TYPES_APP, "0017_merge_test_plan_pairs")

_REFERENCES_PAIRS = {("TestPlan", "*"), ("*", "TestPlan")}


# ---------------------------------------------------------------------------
# Catalog
# ---------------------------------------------------------------------------


def test_references_accepts_test_plan_on_both_ends() -> None:
    pairs = {
        (pair["source_type"], pair["target_type"])
        for pair in BUILTIN_LINK_TYPES["references"]["allowed_pairs"]
    }
    assert _REFERENCES_PAIRS <= pairs


# ---------------------------------------------------------------------------
# Seed migration 0017_merge_test_plan_pairs
# ---------------------------------------------------------------------------

_OLD_REFERENCES_PAIRS = [
    {"source_type": "*", "target_type": "GlossaryTerm"},
    {"source_type": "Document", "target_type": "*"},
]


def _pair_set(pairs: list[dict]) -> set[tuple[str, str]]:
    return {(pair["source_type"], pair["target_type"]) for pair in pairs}


def _pairs(definition: dict) -> list[tuple[str, str]]:
    return [
        (pair["source_type"], pair["target_type"])
        for pair in definition["allowed_pairs"]
    ]


@pytest.mark.django_db(transaction=True)
def test_migration_merges_test_plan_pairs_on_existing_workspace() -> None:
    """0016 -> 0017 merges additively into global + non-customized rows."""
    executor = MigrationExecutor(connection)
    latest_target = executor.loader.graph.leaf_nodes()

    try:
        executor.migrate([_PRE_TARGET])
        executor.loader.build_graph()
        historical = executor.loader.project_state([_PRE_TARGET]).apps
        TenantModel = historical.get_model("persistence", "Tenant")
        WorkspaceModel = historical.get_model("persistence", "Workspace")
        GlobalDefinition = historical.get_model(
            _LINK_TYPES_APP, "GlobalLinkTypeDefinition"
        )
        WorkspaceDefinition = historical.get_model(
            _LINK_TYPES_APP, "WorkspaceLinkTypeDefinition"
        )

        tenant = TenantModel.objects.create(
            name="test-plan-2329", slug=f"test-plan-{uuid.uuid4().hex[:8]}"
        )
        workspace_row = WorkspaceModel.objects.create(
            tenant_id=tenant.id, name="pre-existing-ws"
        )
        customized_ws = WorkspaceModel.objects.create(
            tenant_id=tenant.id, name="customized-ws"
        )

        GlobalDefinition.objects.create(
            tenant_id=tenant.id,
            key="references",
            definition_json={"allowed_pairs": list(_OLD_REFERENCES_PAIRS)},
        )
        WorkspaceDefinition.objects.create(
            tenant_id=tenant.id,
            workspace_id=workspace_row.id,
            key="references",
            definition_json={"allowed_pairs": list(_OLD_REFERENCES_PAIRS)},
            is_customized=False,
        )
        customized = WorkspaceDefinition.objects.create(
            tenant_id=tenant.id,
            workspace_id=customized_ws.id,
            key="references",
            definition_json={"allowed_pairs": list(_OLD_REFERENCES_PAIRS)},
            is_customized=True,
        )

        executor.migrate([_SEED])
        executor.loader.build_graph()
        seeded_apps = executor.loader.project_state([_SEED]).apps
        SeededGlobalDefinition = seeded_apps.get_model(
            _LINK_TYPES_APP, "GlobalLinkTypeDefinition"
        )
        SeededWorkspaceDefinition = seeded_apps.get_model(
            _LINK_TYPES_APP, "WorkspaceLinkTypeDefinition"
        )

        global_row = SeededGlobalDefinition.objects.get(
            tenant_id=tenant.id, key="references"
        )
        assert _pair_set(global_row.definition_json["allowed_pairs"]) == (
            _pair_set(_OLD_REFERENCES_PAIRS) | _REFERENCES_PAIRS
        )
        pairs = _pairs(global_row.definition_json)
        assert len(pairs) == len(set(pairs))

        workspace_row_after = SeededWorkspaceDefinition.objects.get(
            tenant_id=tenant.id, workspace_id=workspace_row.id, key="references"
        )
        assert _REFERENCES_PAIRS <= set(_pairs(workspace_row_after.definition_json))

        untouched = SeededWorkspaceDefinition.objects.get(pk=customized.pk)
        assert untouched.is_customized is True
        assert untouched.definition_json == {
            "allowed_pairs": list(_OLD_REFERENCES_PAIRS)
        }

        # Idempotent: running the merge again adds nothing.
        _MIGRATION.merge_test_plan_pairs(seeded_apps, type(
            "Editor", (), {"connection": connection}
        )())
        again = SeededGlobalDefinition.objects.get(
            tenant_id=tenant.id, key="references"
        )
        assert _pair_set(again.definition_json["allowed_pairs"]) == (
            _pair_set(_OLD_REFERENCES_PAIRS) | _REFERENCES_PAIRS
        )
    finally:
        executor = MigrationExecutor(connection)
        executor.migrate(latest_target)


@pytest.mark.django_db(transaction=True)
def test_reverse_refuses_to_orphan_a_test_plan_link() -> None:
    """Dropping the pairs would leave a references link on a disallowed pair."""
    executor = MigrationExecutor(connection)
    latest_target = executor.loader.graph.leaf_nodes()

    try:
        executor.migrate([_PRE_TARGET])
        executor.loader.build_graph()
        historical = executor.loader.project_state([_PRE_TARGET]).apps
        TenantModel = historical.get_model("persistence", "Tenant")
        WorkspaceModel = historical.get_model("persistence", "Workspace")
        GlobalDefinition = historical.get_model(
            _LINK_TYPES_APP, "GlobalLinkTypeDefinition"
        )
        WorkspaceDefinition = historical.get_model(
            _LINK_TYPES_APP, "WorkspaceLinkTypeDefinition"
        )

        tenant = TenantModel.objects.create(
            name="test-plan-reverse",
            slug=f"test-plan-rev-{uuid.uuid4().hex[:8]}",
        )
        workspace = WorkspaceModel.objects.create(
            tenant_id=tenant.id, name="reverse-ws"
        )
        GlobalDefinition.objects.create(
            tenant_id=tenant.id,
            key="references",
            definition_json={"allowed_pairs": list(_OLD_REFERENCES_PAIRS)},
        )
        WorkspaceDefinition.objects.create(
            tenant_id=tenant.id,
            workspace_id=workspace.id,
            key="references",
            definition_json={"allowed_pairs": list(_OLD_REFERENCES_PAIRS)},
            is_customized=False,
        )

        executor.migrate([_SEED])
        executor.loader.build_graph()

        TenantContext.set_tenant(tenant.id)
        try:
            plan_artifact = Artifact.objects.create(
                tenant_id=tenant.id,
                workspace_id=workspace.id,
                artifact_type="TestPlan",
            )
            requirement_artifact = Artifact.objects.create(
                tenant_id=tenant.id,
                workspace_id=workspace.id,
                artifact_type="Requirement",
            )
            link = TraceLink.objects.create(
                tenant_id=tenant.id,
                source=plan_artifact,
                target=requirement_artifact,
                link_type="references",
            )

            with pytest.raises(RuntimeError, match="1 TraceLink row") as exc:
                executor.migrate([_PRE_TARGET])
            assert "0017_merge_test_plan_pairs" in str(exc.value)
            assert "references" in str(exc.value)

            link.delete()
        finally:
            TenantContext.clear_tenant()

        # A refused migration leaves the transaction state undefined, so the
        # follow-up starts on a freshly opened connection.
        connection.close()
        executor = MigrationExecutor(connection)
        executor.migrate([_PRE_TARGET])
        executor.loader.build_graph()
        RevertedWorkspaceDefinition = executor.loader.project_state(
            [_PRE_TARGET]
        ).apps.get_model(_LINK_TYPES_APP, "WorkspaceLinkTypeDefinition")
        reverted = RevertedWorkspaceDefinition.objects.get(
            tenant_id=tenant.id, workspace_id=workspace.id, key="references"
        )
        assert not (_REFERENCES_PAIRS & set(_pairs(reverted.definition_json)))
    finally:
        connection.close()
        MigrationExecutor(connection).migrate(latest_target)
