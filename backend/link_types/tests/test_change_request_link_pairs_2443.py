"""Issue #2443 -- the ChangeRequest link pairs and their seed migration.

Two halves:

* the catalog: ``references`` accepts a ChangeRequest as source, and
  ``documented-in`` accepts ``ChangeRequest -> Document``, so a CCB record can
  link to the artifacts it changes and to its documentation;
* ``0018_merge_change_request_pairs``: the additive merge into every global
  template and non-customized workspace copy (a customized row is a tenant
  decision and stays untouched), the duplicate-free/idempotent property, and
  the reverse policy -- it refuses to drop a pair a live TraceLink relies on.
"""
from __future__ import annotations

import importlib
import uuid

import pytest
from django.db import connection
from django.db.migrations.executor import MigrationExecutor

from link_types.builtin import BUILTIN_LINK_TYPES
from persistence.models import Artifact, TraceLink
from persistence.tenancy import TenantContext

pytestmark = pytest.mark.django_db

# A module name starting with a digit cannot be imported with a normal
# ``from ... import``; it is loaded by name like the other data-migration tests.
_MIGRATION = importlib.import_module(
    "link_types.migrations.0018_merge_change_request_pairs"
)
MIGRATION_MERGED_PAIRS = _MIGRATION.MERGED_PAIRS

_LINK_TYPES_APP = "link_types"
_PRE_TARGET = (_LINK_TYPES_APP, "0017_merge_test_plan_pairs")
_SEED = (_LINK_TYPES_APP, "0018_merge_change_request_pairs")

_REFERENCES_PAIRS = {("ChangeRequest", "*")}
_DOCUMENTED_IN_PAIRS = {("ChangeRequest", "Document")}


def _pair_set(pairs: list[dict]) -> set[tuple[str, str]]:
    return {(pair["source_type"], pair["target_type"]) for pair in pairs}


def _pairs(definition: dict) -> list[tuple[str, str]]:
    return [
        (pair["source_type"], pair["target_type"])
        for pair in definition["allowed_pairs"]
    ]


# ---------------------------------------------------------------------------
# Catalog
# ---------------------------------------------------------------------------


def test_catalog_accepts_change_request_pairs() -> None:
    references = _pair_set(BUILTIN_LINK_TYPES["references"]["allowed_pairs"])
    documented_in = _pair_set(
        BUILTIN_LINK_TYPES["documented-in"]["allowed_pairs"]
    )

    assert _REFERENCES_PAIRS <= references
    assert _DOCUMENTED_IN_PAIRS <= documented_in


# ---------------------------------------------------------------------------
# Seed migration 0018_merge_change_request_pairs
# ---------------------------------------------------------------------------

_OLD_PAIRS = {
    "references": [
        {"source_type": "*", "target_type": "GlossaryTerm"},
        {"source_type": "Document", "target_type": "*"},
    ],
    "documented-in": [
        {"source_type": "Requirement", "target_type": "Document"},
    ],
}


@pytest.mark.django_db(transaction=True)
def test_migration_merges_change_request_pairs_on_existing_workspace() -> None:
    """0017 -> 0018 merges additively into global + non-customized rows."""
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
            name="change-request-2443", slug=f"change-req-{uuid.uuid4().hex[:8]}"
        )
        workspace_row = WorkspaceModel.objects.create(
            tenant_id=tenant.id, name="pre-existing-ws"
        )
        customized_ws = WorkspaceModel.objects.create(
            tenant_id=tenant.id, name="customized-ws"
        )

        for key, old_pairs in _OLD_PAIRS.items():
            GlobalDefinition.objects.create(
                tenant_id=tenant.id,
                key=key,
                definition_json={"allowed_pairs": list(old_pairs)},
            )
            WorkspaceDefinition.objects.create(
                tenant_id=tenant.id,
                workspace_id=workspace_row.id,
                key=key,
                definition_json={"allowed_pairs": list(old_pairs)},
                is_customized=False,
            )
            WorkspaceDefinition.objects.create(
                tenant_id=tenant.id,
                workspace_id=customized_ws.id,
                key=key,
                definition_json={"allowed_pairs": list(old_pairs)},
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

        for key, wanted in (
            ("references", _REFERENCES_PAIRS),
            ("documented-in", _DOCUMENTED_IN_PAIRS),
        ):
            global_row = SeededGlobalDefinition.objects.get(
                tenant_id=tenant.id, key=key
            )
            assert _pair_set(global_row.definition_json["allowed_pairs"]) == (
                _pair_set(_OLD_PAIRS[key]) | wanted
            )
            pairs = _pairs(global_row.definition_json)
            assert len(pairs) == len(set(pairs))

            workspace_row_after = SeededWorkspaceDefinition.objects.get(
                tenant_id=tenant.id, workspace_id=workspace_row.id, key=key
            )
            assert wanted <= set(_pairs(workspace_row_after.definition_json))

        for customized in SeededWorkspaceDefinition.objects.filter(
            tenant_id=tenant.id, workspace_id=customized_ws.id
        ):
            assert customized.is_customized is True
            assert customized.definition_json == {
                "allowed_pairs": list(_OLD_PAIRS[customized.key])
            }

        # Idempotent: running the merge again adds nothing.
        _MIGRATION.merge_change_request_pairs(
            seeded_apps, type("Editor", (), {"connection": connection})()
        )
        again = SeededGlobalDefinition.objects.get(
            tenant_id=tenant.id, key="references"
        )
        assert _pair_set(again.definition_json["allowed_pairs"]) == (
            _pair_set(_OLD_PAIRS["references"]) | _REFERENCES_PAIRS
        )
    finally:
        executor = MigrationExecutor(connection)
        executor.migrate(latest_target)


@pytest.mark.django_db(transaction=True)
def test_reverse_refuses_to_orphan_a_change_request_link() -> None:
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

        tenant = TenantModel.objects.create(
            name="change-request-reverse",
            slug=f"change-req-rev-{uuid.uuid4().hex[:8]}",
        )
        workspace = WorkspaceModel.objects.create(
            tenant_id=tenant.id, name="reverse-ws"
        )
        GlobalDefinition.objects.create(
            tenant_id=tenant.id,
            key="references",
            definition_json={"allowed_pairs": list(_OLD_PAIRS["references"])},
        )

        executor.migrate([_SEED])
        executor.loader.build_graph()

        TenantContext.set_tenant(tenant.id)
        try:
            change_request = Artifact.objects.create(
                tenant_id=tenant.id,
                workspace_id=workspace.id,
                artifact_type="ChangeRequest",
            )
            requirement = Artifact.objects.create(
                tenant_id=tenant.id,
                workspace_id=workspace.id,
                artifact_type="Requirement",
            )
            link = TraceLink.objects.create(
                tenant_id=tenant.id,
                source=change_request,
                target=requirement,
                link_type="references",
            )

            with pytest.raises(RuntimeError, match="1 TraceLink row") as exc:
                executor.migrate([_PRE_TARGET])
            assert "0018_merge_change_request_pairs" in str(exc.value)
            assert "references" in str(exc.value)

            link.delete()
        finally:
            TenantContext.clear_tenant()
    finally:
        executor = MigrationExecutor(connection)
        executor.migrate(latest_target)
