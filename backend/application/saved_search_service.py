"""Saved-search persistence for artifact search (#2741).

Minimal capability: save/list/get/delete workspace-scoped artifact search
criteria without introducing a new DB model. Uses the existing ``SavedView``
row with ``item_type='ArtifactSearch'`` and stores search params in the JSON
``filters`` field (bypassing the table-filter DSL validation, which is
artifact-table specific).

Permission model mirrors SavedViewService: private views are owner-only;
workspace views are readable by workspace members and mutable by owner/admin.
"""
from __future__ import annotations

from typing import Any
from uuid import UUID

from application.base import NotFoundError, PermissionDeniedError, ServiceBase, ValidationError
from auth_tenancy.context import AuthContext
from persistence.models import SavedView, Workspace

SAVED_SEARCH_ITEM_TYPE = "ArtifactSearch"
_MAX_NAME_LEN = 255

_ALLOWED_KEYS = {
    "q",
    "query",
    "type_filter",
    "artifact_type",
    "mode",
    "min_score",
    "include_outdated",
    "status_filter",
    "status",
    "owner_id",
    "created_after",
    "created_before",
    "modified_after",
    "modified_before",
    "has_links",
    "limit",
    "page",
}


def _normalize_params(params: Any) -> dict[str, Any]:
    if params is None:
        return {}
    if not isinstance(params, dict):
        raise ValidationError("params must be an object.")
    out: dict[str, Any] = {}
    for key, value in params.items():
        if key not in _ALLOWED_KEYS:
            # ignore unknown keys for forward compat / minimalism
            continue
        out[key] = value
    # normalize alias
    if "query" in out and "q" not in out:
        out["q"] = out.pop("query")
    if "artifact_type" in out and "type_filter" not in out:
        out["type_filter"] = out.pop("artifact_type")
    return out


class SavedSearchService(ServiceBase):
    @staticmethod
    def _workspace(ctx: AuthContext, workspace_id: UUID | str) -> Workspace:
        workspace = Workspace.objects.filter(
            id=workspace_id, tenant_id=ctx.tenant_id, is_active=True
        ).first()
        if workspace is None:
            raise NotFoundError(f"Workspace {workspace_id} not found")
        return workspace

    def _get(self, ctx: AuthContext, workspace_id: UUID, search_id: UUID | str) -> SavedView:
        row = SavedView.objects.filter(
            id=search_id,
            tenant_id=ctx.tenant_id,
            workspace_id=workspace_id,
            item_type=SAVED_SEARCH_ITEM_TYPE,
        ).first()
        if row is None:
            raise NotFoundError(f"Saved search {search_id} not found")
        return row

    @staticmethod
    def _assert_readable(ctx: AuthContext, row: SavedView) -> None:
        if row.visibility == "private" and row.owner_id != ctx.user_id:
            raise NotFoundError(f"Saved search {row.id} not found")

    @staticmethod
    def _assert_mutable(ctx: AuthContext, row: SavedView) -> None:
        if row.owner_id == ctx.user_id:
            return
        if ctx.has_role("admin"):
            return
        raise PermissionDeniedError("Only the owner or a workspace admin may change a saved search")

    def list(self, *, ctx: AuthContext, workspace_id: UUID | str) -> list[dict[str, Any]]:
        self._set_tenant_context(ctx)
        workspace = self._workspace(ctx, workspace_id)
        rows = (
            SavedView.objects.filter(
                tenant_id=ctx.tenant_id,
                workspace_id=workspace.id,
                item_type=SAVED_SEARCH_ITEM_TYPE,
            )
            .order_by("name", "id")
        )
        out = []
        for row in rows:
            if row.visibility == "private" and row.owner_id != ctx.user_id:
                continue
            out.append(self._serialize(row))
        return out

    def create(
        self,
        *,
        ctx: AuthContext,
        workspace_id: UUID | str,
        name: str,
        params: dict[str, Any] | None = None,
        visibility: str = "private",
    ) -> dict[str, Any]:
        self._set_tenant_context(ctx)
        workspace = self._workspace(ctx, workspace_id)
        clean_name = (name or "").strip()
        if not clean_name:
            raise ValidationError("name is required.")
        if len(clean_name) > _MAX_NAME_LEN:
            raise ValidationError(f"name must be at most {_MAX_NAME_LEN} characters.")
        if visibility not in {"private", "workspace"}:
            raise ValidationError("visibility must be 'private' or 'workspace'.")
        exists = SavedView.objects.filter(
            tenant_id=ctx.tenant_id,
            workspace_id=workspace.id,
            item_type=SAVED_SEARCH_ITEM_TYPE,
            owner_id=ctx.user_id,
            name=clean_name,
        ).exists()
        if exists:
            raise ValidationError("A saved search with this name already exists.")
        row = SavedView(
            tenant_id=ctx.tenant_id,
            workspace_id=workspace.id,
            owner_id=ctx.user_id,
            item_type=SAVED_SEARCH_ITEM_TYPE,
            name=clean_name,
            filters=_normalize_params(params),
            columns=[],
            sort=[],
            visibility=visibility,
        )
        row.save()
        return self._serialize(row)

    def get(self, *, ctx: AuthContext, workspace_id: UUID | str, search_id: UUID | str) -> dict[str, Any]:
        self._set_tenant_context(ctx)
        workspace = self._workspace(ctx, workspace_id)
        row = self._get(ctx, workspace.id, search_id)
        self._assert_readable(ctx, row)
        return self._serialize(row)

    def delete(self, *, ctx: AuthContext, workspace_id: UUID | str, search_id: UUID | str) -> None:
        self._set_tenant_context(ctx)
        workspace = self._workspace(ctx, workspace_id)
        row = self._get(ctx, workspace.id, search_id)
        self._assert_mutable(ctx, row)
        row.delete()

    @staticmethod
    def _serialize(row: SavedView) -> dict[str, Any]:
        return {
            "id": str(row.id),
            "workspace_id": str(row.workspace_id),
            "owner_id": str(row.owner_id),
            "name": row.name,
            "params": dict(row.filters or {}),
            "visibility": row.visibility,
            "item_type": row.item_type,
            "created_at": row.created_at.isoformat() if getattr(row, "created_at", None) else None,
            "modified_at": row.modified_at.isoformat() if getattr(row, "modified_at", None) else None,
        }
