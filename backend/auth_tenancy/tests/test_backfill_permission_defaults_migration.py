"""``auth_tenancy/0006`` backfills permission definitions; its reverse is a no-op.

H-45 (issue #2518): the reverse path used to delete *every*
``GlobalPermissionDefinition`` and ``WorkspacePermissionDefinition`` row. The
forward path backfills with ``get_or_create`` and records no provenance marker,
so a rollback could not tell its own rows from rows that already existed (or
were created later by the application). A rollback must never delete data the
migration did not create, and keeping the backfilled defaults is harmless --
hence the reverse is a documented no-op.

Both directions are exercised through the real ``MigrationExecutor`` so the test
proves the migration as wired (the ``RunPython`` reverse argument), not a
re-implementation of it. Targets are migration *names*, never bare numbers:
appending a migration must not silently retarget this test.
"""
from __future__ import annotations

import uuid

import pytest
from django.db import connection
from django.db.migrations.executor import MigrationExecutor

PRE_TARGET = ("auth_tenancy", "0005_global_default_model")
TARGET = ("auth_tenancy", "0006_backfill_permission_defaults")


def _migrate(target) -> MigrationExecutor:
    """Migrate the database to *target* (rolling other apps back as needed)."""
    executor = MigrationExecutor(connection)
    executor.migrate([target])
    executor.loader.build_graph()
    return executor


def _apps():
    """Registry of the migrations actually applied (matches the live schema).

    ``project_state()`` without nodes describes the newest graph state, not
    what is applied, so the applied keys are passed explicitly. A fresh
    executor is required as well: the loader of one that already ran
    ``migrate()`` still holds the applied set it was built with.
    """
    loader = MigrationExecutor(connection).loader
    return loader.project_state(nodes=list(loader.applied_migrations)).apps


def _make_tenant(apps, label: str):
    Tenant = apps.get_model("persistence", "Tenant")
    slug = f"{label}-{uuid.uuid4().hex[:8]}"
    return Tenant.objects.create(name=slug, slug=slug, is_active=True)


@pytest.mark.django_db(transaction=True)
def test_reverse_keeps_rows_the_migration_did_not_create() -> None:
    """A rollback must not delete unrelated (or even backfilled) definitions."""
    latest = MigrationExecutor(connection).loader.graph.leaf_nodes()
    try:
        _migrate(PRE_TARGET)
        before = _apps()
        Workspace = before.get_model("persistence", "Workspace")

        # Tenant A has a workspace, so the forward path backfills a global and a
        # workspace definition for it.
        tenant_backfilled = _make_tenant(before, "backfilled")
        backfilled_ws = Workspace.objects.create(
            tenant_id=tenant_backfilled.pk, name="WS-backfilled"
        )

        # Tenant B has no workspace yet: the forward path cannot have created a
        # global definition for it (one global per tenant, created per workspace
        # encountered).
        tenant_unrelated = _make_tenant(before, "unrelated")

        _migrate(TARGET)

        after = _apps()
        Global = after.get_model("auth_tenancy", "GlobalPermissionDefinition")
        WorkspacePermissionDefinition = after.get_model(
            "auth_tenancy", "WorkspacePermissionDefinition"
        )
        WorkspaceAfter = after.get_model("persistence", "Workspace")

        # Forward path really backfilled the pair for tenant A.
        assert Global.objects.filter(tenant_id=tenant_backfilled.pk).exists()
        assert WorkspacePermissionDefinition.objects.filter(
            workspace_id=backfilled_ws.pk
        ).exists()

        # Rows 0006 could not have created: a global for a workspace-less
        # tenant and a workspace definition for a workspace created afterwards.
        unrelated_global = Global.objects.create(tenant_id=tenant_unrelated.pk)
        unrelated_ws = WorkspaceAfter.objects.create(
            tenant_id=tenant_unrelated.pk, name="WS-unrelated"
        )
        unrelated_ws_def = WorkspacePermissionDefinition.objects.create(
            tenant_id=tenant_unrelated.pk,
            workspace_id=unrelated_ws.pk,
            permission_json={"viewer": {"read": True}},
            is_customized=True,
        )

        global_count = Global.objects.count()
        workspace_def_count = WorkspacePermissionDefinition.objects.count()

        # Roll the migration back: 0006's reverse runs (and must do nothing).
        _migrate(PRE_TARGET)

        reverted = _apps()
        GlobalReverted = reverted.get_model(
            "auth_tenancy", "GlobalPermissionDefinition"
        )
        WorkspacePermissionDefinitionReverted = reverted.get_model(
            "auth_tenancy", "WorkspacePermissionDefinition"
        )

        # The unrelated rows survive the rollback ...
        assert GlobalReverted.objects.filter(pk=unrelated_global.pk).exists()
        assert WorkspacePermissionDefinitionReverted.objects.filter(
            pk=unrelated_ws_def.pk
        ).exists()
        # ... and so do the rows the forward path itself backfilled: the reverse
        # deletes nothing at all, it does not merely spare foreign rows.
        assert GlobalReverted.objects.filter(
            tenant_id=tenant_backfilled.pk
        ).exists()
        assert WorkspacePermissionDefinitionReverted.objects.filter(
            workspace_id=backfilled_ws.pk
        ).exists()
        assert GlobalReverted.objects.count() == global_count
        assert WorkspacePermissionDefinitionReverted.objects.count() == (
            workspace_def_count
        )
    finally:
        MigrationExecutor(connection).migrate(latest)
