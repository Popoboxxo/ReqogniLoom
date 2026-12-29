"""P5/P6: snapshot export and import into a new workspace with remapped ids."""
from __future__ import annotations

import pytest

from application.base import ValidationError
from application.workspace_snapshot_service import WorkspaceSnapshotService
from auth_tenancy.models import UserRole
from persistence.models import Requirement, Workspace
from persistence.tests.factories import active_tenant, editor_ctx, make_requirement, make_workspace


@pytest.mark.django_db
def test_snapshot_round_trip_into_new_workspace() -> None:
    with active_tenant() as tenant:
        source = make_workspace(tenant)
        original = make_requirement(source, title="Snapshot Requirement")
        ctx = editor_ctx(tenant, source)
        service = WorkspaceSnapshotService()

        snapshot = service.export_snapshot(ctx=ctx, workspace_id=source.id)
        assert snapshot["format_version"] == "artifact-transfer/v1"
        assert snapshot["checksum"]
        assert any(row["title"] == "Snapshot Requirement" for row in snapshot["entities"]["requirement"])

        dry = service.import_snapshot(
            ctx=ctx, snapshot=snapshot, new_workspace_name="Would-Be Copy", dry_run=True
        )
        assert dry.dry_run is True
        assert dry.created.get("Requirement") == 1
        assert not Workspace.objects.filter(name="Would-Be Copy").exists()

        result = service.import_snapshot(
            ctx=ctx, snapshot=snapshot, new_workspace_name="Snapshot Copy"
        )
        assert result.workspace_id != source.id
        assert result.created.get("Requirement") == 1

        copied = Requirement.objects.filter(artifact__workspace_id=result.workspace_id).first()
        assert copied is not None
        assert copied.title == "Snapshot Requirement"
        assert copied.id != original.id
        assert copied.artifact_id != original.artifact_id


@pytest.mark.django_db
def test_snapshot_import_into_new_workspace_grants_active_admin_role() -> None:
    with active_tenant() as tenant:
        source = make_workspace(tenant)
        ctx = editor_ctx(tenant, source)
        service = WorkspaceSnapshotService()
        snapshot = service.export_snapshot(ctx=ctx, workspace_id=source.id)
        result = service.import_snapshot(
            ctx=ctx, snapshot=snapshot, new_workspace_name="Snapshot Admin Role Copy"
        )

        admin_role = UserRole.objects.get(
            tenant_id=tenant.id,
            workspace_id=result.workspace_id,
            user_id=ctx.user_id,
            role="admin",
            suspended_at__isnull=True,
        )
        assert admin_role.is_active


@pytest.mark.django_db
def test_snapshot_rejects_checksum_mismatch() -> None:
    with active_tenant() as tenant:
        source = make_workspace(tenant)
        ctx = editor_ctx(tenant, source)
        service = WorkspaceSnapshotService()
        snapshot = service.export_snapshot(ctx=ctx, workspace_id=source.id)
        snapshot["checksum"] = "tampered"
        with pytest.raises(ValidationError, match="checksum"):
            service.import_snapshot(
                ctx=ctx, snapshot=snapshot, new_workspace_name="Bad Snapshot"
            )


def _make_architecture(workspace, *, title: str, uid: str, parent=None):
    from persistence.models import ArchitectureElement, Artifact

    artifact = Artifact.objects.create(
        tenant=workspace.tenant, workspace=workspace, artifact_type="ArchitectureElement"
    )
    return ArchitectureElement.objects.create(
        tenant=workspace.tenant,
        artifact=artifact,
        workspace=workspace,
        title=title,
        uid=uid,
        parent=parent,
    )


@pytest.mark.django_db
def test_skipped_existing_row_is_still_remapped_for_dependents() -> None:
    """H-95: a version-guard skip must register old_id -> existing pk.

    Without the id_map entry the child's deferred ``parent_id`` remap falls
    back to the raw source FK and points across workspaces at a row that does
    not exist in the target.
    """
    from persistence.models import ArchitectureElement

    with active_tenant() as tenant:
        source = make_workspace(tenant)
        target = make_workspace(tenant)
        source_parent = _make_architecture(source, title="Parent", uid="ARCH-P")
        _make_architecture(source, title="Child", uid="ARCH-C", parent=source_parent)
        existing_parent = _make_architecture(target, title="Parent", uid="ARCH-P")
        ctx = editor_ctx(tenant, source)
        service = WorkspaceSnapshotService()
        snapshot = service.export_snapshot(ctx=ctx, workspace_id=source.id)

        result = service.import_snapshot(
            ctx=ctx, snapshot=snapshot, target_workspace_id=target.id
        )

        assert result.id_map[str(source_parent.id)] == str(existing_parent.id)
        imported_child = ArchitectureElement.objects.get(
            workspace_id=target.id, uid="ARCH-C"
        )
        assert imported_child.parent_id == existing_parent.id


@pytest.mark.django_db
def test_failed_import_rolls_back_everything(monkeypatch) -> None:
    """H-96: a failure mid-import must leave no partially imported workspace."""
    with active_tenant() as tenant:
        source = make_workspace(tenant)
        make_requirement(source, title="Rolled Back Requirement")
        ctx = editor_ctx(tenant, source)
        service = WorkspaceSnapshotService()
        snapshot = service.export_snapshot(ctx=ctx, workspace_id=source.id)

        def explode(**kwargs):
            raise RuntimeError("relation replay failed")

        monkeypatch.setattr(
            WorkspaceSnapshotService, "_copy_extra_relations", staticmethod(explode)
        )
        with pytest.raises(RuntimeError, match="relation replay failed"):
            service.import_snapshot(
                ctx=ctx, snapshot=snapshot, new_workspace_name="Half Import"
            )

        assert not Workspace.objects.filter(name="Half Import").exists()
        assert Requirement.objects.count() == 1
