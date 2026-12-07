"""MCP tool group for saved table views (``saved_view.*``, slice 3, #2214).

The MCP counterpart of ``rest_api.saved_view_views`` — five tools over
:class:`application.saved_view_service.SavedViewService`:

  saved_view.list    — own views plus the workspace-wide views of others (read)
  saved_view.apply   — run a stored view, return the paginated rows (read)
  saved_view.create  — create a view owned by the caller (write)
  saved_view.update  — partial update; stale ``expected_version`` is a 409 (write)
  saved_view.delete  — hard-delete a view (write)

Why writes exist (#2214)
------------------------

The group shipped read-only (slice 3, Task 3.4 of the Tabellenansicht plan): the
write path was a UI act, its owner a human. That left an agent able to *apply*
a view it could never *curate* — a filter that stopped compiling, a column that
vanished from the definition, a name that no longer says what the view means.
The three write tools close that gap for views the agent itself reuses. They
mirror REST exactly and add no authority of their own: the service decides
(owner or workspace admin, write role, duplicate name, the filter DSL), and
``visibility=workspace`` is the *only* cross-user surface — a workspace view of
another user is readable, everything else stays per-user.

Properties that are load-bearing
--------------------------------

* **Reads stay reads.** ``saved_view.list``/``saved_view.apply`` are listed in
  ``tool_registry._READ_ONLY_TOOL_NAMES``; a read-only API key may call them and
  nothing is persisted (applying a view runs a SELECT). The three writes are in
  ``write_tools`` and are therefore RBAC- and tier-gated like every other write.
* **The workspace is a fence, not a hint.** Every tool requires ``workspace_id``
  because that is what the dispatcher scopes the caller's roles to. A view that
  lives in a *different* workspace than the one the call names answers
  ``NOT_FOUND`` — otherwise the roles resolved for workspace A would authorise
  reading or mutating a view of workspace B. ``apply`` re-checks it in the handler
  (the service answers object-derived facts only); ``update``/``delete`` pass it
  to the service, which fences before it mutates (the same optional kwarg
  ``apply`` already had).
* **REST semantics, not new ones.** ``update`` rejects unknown body fields like
  the REST PATCH does; a stale ``expected_version`` is ``CONFLICT`` (409), a
  caller who is neither owner nor workspace admin gets ``PERMISSION_DENIED``
  (403), and another user's *private* view is ``NOT_FOUND`` (404).
* **Delete is a hard delete** (the service removes the row); it is not a
  workflow soft-delete, so the result carries no workflow state.

No ORM access here (ADR-01): every call goes through
:class:`application.saved_view_service.SavedViewService`. Payloads are JSON
primitives only (``str()`` UUIDs, ``.isoformat()``).
"""
from __future__ import annotations

from typing import Any

from application.base import NotFoundError, OptimisticLockError, ValidationError
from application.saved_view_service import SavedViewService
from auth_tenancy.context import AuthContext
from mcp_server.protocol_handler import ToolResult
from mcp_server.tools.base import (
    BaseToolGroup,
    reject_unknown_params,
    require_uuid,
)
from persistence.errors import PermissionDeniedError

#: Default/maximum page size of ``saved_view.apply`` (mirrors StandardPagination).
DEFAULT_PAGE_SIZE = 50
MAX_PAGE_SIZE = 100

#: Fields ``saved_view.update`` accepts from the caller (REST PATCH's allow-list).
_UPDATE_FIELDS = ("name", "columns", "filters", "sort", "visibility")


def _service_error(exc: Exception) -> ToolResult:
    """Map a service exception to the MCP error vocabulary used elsewhere."""
    if isinstance(exc, NotFoundError):
        return ToolResult.error("NOT_FOUND", str(exc))
    if isinstance(exc, PermissionDeniedError):
        return ToolResult.error("PERMISSION_DENIED", str(exc))
    if isinstance(exc, OptimisticLockError):
        return ToolResult.error("CONFLICT", str(exc))
    if isinstance(exc, ValidationError):
        code = getattr(exc, "error_code", None) or "VALIDATION_ERROR"
        return ToolResult.error(code, str(exc))
    return ToolResult.error("INTERNAL_ERROR", "An internal error occurred.")


def _positive_int(params: dict[str, Any], name: str, default: int) -> int:
    """Return a validated positive integer parameter (''/None -> *default*)."""
    raw = params.get(name)
    if raw is None or raw == "":
        return default
    try:
        value = int(raw)
    except (TypeError, ValueError) as exc:
        raise ValidationError(f"'{name}' must be an integer") from exc
    if value < 1:
        raise ValidationError(f"'{name}' must be >= 1")
    return value


class SavedViewToolGroup(BaseToolGroup):
    """MCP tool group for the ``saved_view.*`` namespace (slice 3 + #2214)."""

    _TOOL_MAP = {
        "saved_view.list": "_handle_list",
        "saved_view.apply": "_handle_apply",
        "saved_view.create": "_handle_create",
        "saved_view.update": "_handle_update",
        "saved_view.delete": "_handle_delete",
    }

    _TOOL_SCHEMAS = [
        {
            "name": "saved_view.list",
            "description": (
                "List the saved table views a workspace offers: the caller's own "
                "views plus every workspace-wide view of other users. A private "
                "view of another user is never listed (read-only)."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "workspace_id": {
                        "type": "string",
                        "description": "Required. UUID of the workspace.",
                    },
                    "item_type": {
                        "type": "string",
                        "description": (
                            "Optional. Restrict to one artifact type, e.g. "
                            "'Requirement'."
                        ),
                    },
                },
                "required": ["workspace_id"],
            },
        },
        {
            "name": "saved_view.apply",
            "description": (
                "Run a saved table view and return its rows (read-only): "
                "{results: [{id, artifact_id, item_type, version, values, "
                "locked}], count, page, page_size, warnings}. The stored filter "
                "DSL is applied server-side; if it no longer compiles (attribute "
                "removed) the answer is an empty []result plus a warnings entry, "
                "never an error."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "view_id": {
                        "type": "string",
                        "description": "Required. UUID of the saved view.",
                    },
                    "workspace_id": {
                        "type": "string",
                        "description": (
                            "Required. UUID of the workspace the view belongs to; "
                            "a view of another workspace answers NOT_FOUND."
                        ),
                    },
                    "page": {
                        "type": "integer",
                        "description": "Optional. 1-based page number (default 1).",
                    },
                    "page_size": {
                        "type": "integer",
                        "description": (
                            "Optional. Rows per page (default 50, maximum 100)."
                        ),
                    },
                },
                "required": ["view_id", "workspace_id"],
            },
        },
        {
            "name": "saved_view.create",
            "description": (
                "Create a saved table view owned by the caller (write). Mirrors "
                "POST /api/v1/saved-views/: the filters and sort documents are "
                "validated against the attribute definition, a duplicate name "
                "for this owner is refused and visibility defaults to 'private' "
                "('workspace' is the only cross-user surface). Returns the "
                "created view with version 1."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "workspace_id": {
                        "type": "string",
                        "description": "Required. UUID of the workspace.",
                    },
                    "item_type": {
                        "type": "string",
                        "description": (
                            "Required. Artifact type of the table, e.g. "
                            "'Requirement'."
                        ),
                    },
                    "name": {
                        "type": "string",
                        "description": "Required. View name (max 255 characters).",
                    },
                    "columns": {
                        "type": "array",
                        "description": (
                            "Optional. Ordered column descriptors "
                            "[{field, order}]."
                        ),
                    },
                    "filters": {
                        "type": "object",
                        "description": (
                            "Optional. Filter DSL document: "
                            "{'<field>': constraint | [constraint]}."
                        ),
                    },
                    "sort": {
                        "type": "array",
                        "description": "Optional. Sort document [{field, dir}].",
                    },
                    "visibility": {
                        "type": "string",
                        "enum": ["private", "workspace"],
                        "description": (
                            "Optional. 'private' (default, owner only) or "
                            "'workspace' (readable by every member)."
                        ),
                    },
                },
                "required": ["workspace_id", "item_type", "name"],
            },
        },
        {
            "name": "saved_view.update",
            "description": (
                "Partially update a saved table view (write; owner or workspace "
                "admin only). Mirrors PATCH /api/v1/saved-views/{id}/: omitted "
                "fields keep their value, an unknown body field is a "
                "VALIDATION_ERROR, a stale expected_version answers CONFLICT "
                "(409) and a view of another workspace answers NOT_FOUND."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "view_id": {
                        "type": "string",
                        "description": "Required. UUID of the saved view.",
                    },
                    "workspace_id": {
                        "type": "string",
                        "description": (
                            "Required. UUID of the workspace the view belongs to; "
                            "a view of another workspace answers NOT_FOUND."
                        ),
                    },
                    "name": {
                        "type": "string",
                        "description": "Optional. New view name.",
                    },
                    "columns": {
                        "type": "array",
                        "description": "Optional. New ordered column descriptors.",
                    },
                    "filters": {
                        "type": "object",
                        "description": "Optional. New filter DSL document.",
                    },
                    "sort": {
                        "type": "array",
                        "description": "Optional. New sort document.",
                    },
                    "visibility": {
                        "type": "string",
                        "enum": ["private", "workspace"],
                        "description": "Optional. New visibility.",
                    },
                    "expected_version": {
                        "type": "integer",
                        "description": (
                            "Optional. Last-seen version; a stale value answers "
                            "CONFLICT."
                        ),
                    },
                },
                "required": ["view_id", "workspace_id"],
            },
        },
        {
            "name": "saved_view.delete",
            "description": (
                "Delete a saved table view (write; owner or workspace admin "
                "only). Mirrors DELETE /api/v1/saved-views/{id}/: the row is "
                "removed (a hard delete, not a workflow soft-delete) and a view "
                "of another workspace answers NOT_FOUND. Returns "
                "{deleted: true, id}."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "view_id": {
                        "type": "string",
                        "description": "Required. UUID of the saved view.",
                    },
                    "workspace_id": {
                        "type": "string",
                        "description": (
                            "Required. UUID of the workspace the view belongs to; "
                            "a view of another workspace answers NOT_FOUND."
                        ),
                    },
                },
                "required": ["view_id", "workspace_id"],
            },
        },
    ]

    def _svc(self) -> SavedViewService:
        return SavedViewService()

    # ---------- Handlers ----------

    def _handle_list(
        self, *, params: dict[str, Any], auth_context: AuthContext, api_key: str
    ) -> ToolResult:
        try:
            reject_unknown_params(
                params, ["workspace_id", "item_type"], "saved_view.list"
            )
            workspace_id = require_uuid(params, "workspace_id")
            item_type = params.get("item_type") or None
            views = self._svc().list(auth_context, workspace_id, item_type)
        except ValueError as exc:
            # ``ParameterError`` (unknown/missing/malformed parameter) and the
            # service's ``ValidationError`` are both ``ValueError`` subclasses.
            return ToolResult.error("VALIDATION_ERROR", str(exc))
        except PermissionDeniedError as exc:  # pragma: no cover - read path
            return _service_error(exc)
        except NotFoundError as exc:
            return _service_error(exc)
        except Exception:  # noqa: BLE001 — masked, logged server-side
            return ToolResult.error("INTERNAL_ERROR", "An internal error occurred.")
        return ToolResult.ok(
            {
                "views": [view.as_payload() for view in views],
                "count": len(views),
            }
        )

    def _handle_apply(
        self, *, params: dict[str, Any], auth_context: AuthContext, api_key: str
    ) -> ToolResult:
        try:
            reject_unknown_params(
                params,
                ["view_id", "workspace_id", "page", "page_size"],
                "saved_view.apply",
            )
            view_id = require_uuid(params, "view_id")
            workspace_id = require_uuid(params, "workspace_id")
            page = _positive_int(params, "page", 1)
            page_size = min(_positive_int(params, "page_size", DEFAULT_PAGE_SIZE), MAX_PAGE_SIZE)
            result = self._svc().apply(auth_context, view_id)
        except ValueError as exc:
            return ToolResult.error("VALIDATION_ERROR", str(exc))
        except PermissionDeniedError as exc:  # pragma: no cover - read path
            return _service_error(exc)
        except NotFoundError as exc:
            return _service_error(exc)
        except Exception:  # noqa: BLE001 — masked, logged server-side
            return ToolResult.error("INTERNAL_ERROR", "An internal error occurred.")

        # The workspace parameter is the authorization fence. A view living in
        # another workspace answers exactly like a missing one (no existence
        # leak, and no cross-workspace read through roles resolved for A).
        if str(result.view.workspace_id) != str(workspace_id):
            return ToolResult.error(
                "NOT_FOUND", f"Saved view {view_id} not found"
            )

        # BE-10: ``result.rows`` is a lazy window. The slice below runs exactly
        # one LIMIT/OFFSET query; ``result.count`` is the COUNT(*) the service
        # already computed. The response keys are unchanged.
        offset = (page - 1) * page_size
        rows = result.rows[offset : offset + page_size]
        return ToolResult.ok(
            {
                "results": rows,
                "count": result.count,
                "page": page,
                "page_size": page_size,
                "warnings": result.warnings,
            }
        )

    def _handle_create(
        self, *, params: dict[str, Any], auth_context: AuthContext, api_key: str
    ) -> ToolResult:
        """saved_view.create — create a view owned by the caller (write)."""
        reject_unknown_params(
            params,
            [
                "workspace_id",
                "item_type",
                "name",
                "columns",
                "filters",
                "sort",
                "visibility",
            ],
            "saved_view.create",
        )
        workspace_id = require_uuid(params, "workspace_id")
        view = self._svc().create(
            auth_context,
            workspace_id=workspace_id,
            item_type=params.get("item_type"),
            name=params.get("name"),
            columns=params.get("columns"),
            filters=params.get("filters"),
            sort=params.get("sort"),
            visibility=params.get("visibility", "private"),
        )
        return ToolResult.ok(view.as_payload())

    def _handle_update(
        self, *, params: dict[str, Any], auth_context: AuthContext, api_key: str
    ) -> ToolResult:
        """saved_view.update — partial update (owner or workspace admin)."""
        reject_unknown_params(
            params,
            ["view_id", "workspace_id", *_UPDATE_FIELDS, "expected_version"],
            "saved_view.update",
        )
        view_id = require_uuid(params, "view_id")
        workspace_id = require_uuid(params, "workspace_id")
        # Omitted fields stay untouched: the service's ``_UNSET`` default is
        # what makes the update partial, so only the keys actually sent go in.
        changes = {key: params[key] for key in _UPDATE_FIELDS if key in params}
        expected_version = params.get("expected_version")
        if expected_version is not None:
            try:
                expected_version = int(expected_version)
            except (TypeError, ValueError) as exc:
                raise ValidationError("'expected_version' must be an integer") from exc
        view = self._svc().update(
            auth_context,
            view_id,
            expected_version=expected_version,
            workspace_id=workspace_id,
            **changes,
        )
        return ToolResult.ok(view.as_payload())

    def _handle_delete(
        self, *, params: dict[str, Any], auth_context: AuthContext, api_key: str
    ) -> ToolResult:
        """saved_view.delete — hard-delete a view (owner or workspace admin)."""
        reject_unknown_params(
            params, ["view_id", "workspace_id"], "saved_view.delete"
        )
        view_id = require_uuid(params, "view_id")
        workspace_id = require_uuid(params, "workspace_id")
        self._svc().delete(auth_context, view_id, workspace_id=workspace_id)
        return ToolResult.ok({"deleted": True, "id": str(view_id)})
