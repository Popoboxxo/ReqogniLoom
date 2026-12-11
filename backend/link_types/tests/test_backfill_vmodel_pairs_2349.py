"""#2349 — the widened V-model pairs reach pre-existing link-type rows.

Exercised through the real ``MigrationExecutor`` (names, never numbers) with a
real ``Workspace`` row created *before* the migration runs: a catalog addition
must reach an existing workspace, not only a freshly provisioned one. Pins the
additive merge (order preserved, no duplicates), the global template and the
customized-row guard.
"""
from __future__ import annotations

import uuid

import pytest
from django.db import connection
from django.db.migrations.executor import MigrationExecutor

_APP = "link_types"
_PRE_TARGET = (_APP, "0015_merge_work_item_pairs")
_TARGET = (_APP, "0016_widen_vmodel_link_pairs_2349")

_OLD_DERIVES_PAIRS = [
    {"source_type": "Requirement", "target_type": "Requirement"},
    {"source_type": "Requirement", "target_type": "StakeholderNeed"},
    {"source_type": "StakeholderNeed", "target_type": "StakeholderNeed"},
    {"source_type": "ArchitectureElement", "target_type": "ArchitectureElement"},
]
_OLD_SATISFIES_PAIRS = [
    {"source_type": "Requirement", "target_type": "Goal"},
    {"source_type": "StakeholderNeed", "target_type": "Goal"},
    {"source_type": "Requirement", "target_type": "ArchitectureElement:function"},
]

_DERIVES_EXPECTED = [
    *[(p["source_type"], p["target_type"]) for p in _OLD_DERIVES_PAIRS],
    ("StakeholderNeed", "Requirement"),
]
_SATISFIES_EXPECTED = [
    *[(p["source_type"], p["target_type"]) for p in _OLD_SATISFIES_PAIRS],
    ("Requirement", "ArchitectureElement"),
]


def _pairs(definition: dict) -> list[tuple[str, str]]:
    return [
        (pair["source_type"], pair["target_type"])
        for pair in definition["allowed_pairs"]
    ]


@pytest.mark.django_db(transaction=True)
def test_migration_merges_the_vmodel_pairs() -> None:
    executor = MigrationExecutor(connection)
    latest_target = executor.loader.graph.leaf_nodes()

    try:
        executor.migrate([_PRE_TARGET])
        executor.loader.build_graph()
        historical = executor.loader.project_state([_PRE_TARGET]).apps
        TenantModel = historical.get_model("persistence", "Tenant")
        WorkspaceModel = historical.get_model("persistence", "Workspace")
        GlobalDefinition = historical.get_model(_APP, "GlobalLinkTypeDefinition")
        WorkspaceDefinition = historical.get_model(
            _APP, "WorkspaceLinkTypeDefinition"
        )

        tenant = TenantModel.objects.create(
            name="vmodel-2349", slug=f"vm-mig-{uuid.uuid4().hex[:8]}"
        )
        workspace_row = WorkspaceModel.objects.create(
            tenant_id=tenant.id, name="pre-existing-ws"
        )
        customized_ws = WorkspaceModel.objects.create(
            tenant_id=tenant.id, name="customized-ws"
        )

        old_pairs = {
            "derives-from": _OLD_DERIVES_PAIRS,
            "satisfies": _OLD_SATISFIES_PAIRS,
        }
        for key, pairs in old_pairs.items():
            GlobalDefinition.objects.create(
                tenant_id=tenant.id,
                key=key,
                definition_json={"allowed_pairs": list(pairs)},
            )
            WorkspaceDefinition.objects.create(
                tenant_id=tenant.id,
                workspace_id=workspace_row.id,
                key=key,
                definition_json={"allowed_pairs": list(pairs)},
                is_customized=False,
            )
        # A workspace that tailored ``satisfies`` is a decision, not a gap.
        customized = WorkspaceDefinition.objects.create(
            tenant_id=tenant.id,
            workspace_id=customized_ws.id,
            key="satisfies",
            definition_json={
                "allowed_pairs": [
                    {"source_type": "Requirement", "target_type": "Risk"}
                ]
            },
            is_customized=True,
        )

        executor.migrate([_TARGET])
        executor.loader.build_graph()
        migrated = executor.loader.project_state([_TARGET]).apps
        MigratedGlobal = migrated.get_model(_APP, "GlobalLinkTypeDefinition")
        MigratedWorkspace = migrated.get_model(_APP, "WorkspaceLinkTypeDefinition")

        global_derives = MigratedGlobal.objects.get(
            tenant_id=tenant.id, key="derives-from"
        )
        ws_derives = MigratedWorkspace.objects.get(
            tenant_id=tenant.id, workspace_id=workspace_row.id, key="derives-from"
        )
        for row in (global_derives, ws_derives):
            # Additive: the old pairs keep their order, the new one is appended.
            assert _pairs(row.definition_json) == _DERIVES_EXPECTED

        global_satisfies = MigratedGlobal.objects.get(
            tenant_id=tenant.id, key="satisfies"
        )
        ws_satisfies = MigratedWorkspace.objects.get(
            tenant_id=tenant.id, workspace_id=workspace_row.id, key="satisfies"
        )
        for row in (global_satisfies, ws_satisfies):
            merged = _pairs(row.definition_json)
            assert merged == _SATISFIES_EXPECTED
            # Duplicate-free: the untagged pair is appended exactly once.
            assert merged.count(("Requirement", "ArchitectureElement")) == 1

        untouched = MigratedWorkspace.objects.get(pk=customized.pk)
        assert untouched.is_customized is True
        assert untouched.definition_json == {
            "allowed_pairs": [{"source_type": "Requirement", "target_type": "Risk"}]
        }
    finally:
        # Always restore the schema for every other test in the suite.
        executor = MigrationExecutor(connection)
        executor.migrate(latest_target)
