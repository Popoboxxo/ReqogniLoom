"""Layer-2 facade over the exchangeable filter language (issue #2224).

The REST surface (``rest_api/filter_views.py`` and the Requirements list
endpoint) must not know a dialect, an AST or an ORM path. This service is the
single entry point they share:

* :meth:`FilterService.dialects` — the registry, for ``GET /filters/dialects/``.
* :meth:`FilterService.capabilities` — the field/operator matrix for one item
  type, derived from the workspace's **resolved attribute definition** (never
  from the model).
* :meth:`FilterService.validate` — parse-only, returns ``{valid, issues}`` for
  live validation in the builder; never raises for a bad expression.
* :meth:`FilterService.compile_expression_q` — parse + compile to a ``Q`` for
  the list services.

Security posture: the expression is untrusted. It is parsed by a closed
recursive-descent parser (no ``eval``), checked against an allow-list of fields
and operators, bounded by length/depth/term limits, and compiled through
:func:`application.table_filter_dsl.compile_filter_node`, which only ever
derives ORM paths for names the attribute definition exposes. Workspace and
item-permission scoping happen *before* the compiled ``Q`` is applied, so a
filter can never widen a caller's visible set.
"""
from __future__ import annotations

from typing import Any
from uuid import UUID

from application.base import ServiceBase
from application.filter_ast import FilterError
from application.filter_dialect import (
    DEFAULT_DIALECT_ID,
    build_capabilities,
    get_dialect,
    list_dialects,
)
from application.filter_values import ActorValueResolver, value_suggestions
from application.permissions import assert_read_permission
from application.table_filter_dsl import compile_filter_node
from application.table_query_service import TableQueryService, clean_item_type
from auth_tenancy.context import AuthContext

__all__ = ["FilterService"]


class FilterService(ServiceBase):
    """Read-only filter capabilities, validation and compilation."""

    def dialects(self) -> list[dict[str, str]]:
        """Return the registered dialects (``id``, ``label``, ``status``)."""
        return list_dialects()

    def capabilities(
        self, ctx: AuthContext, workspace_id: UUID, item_type: str
    ) -> dict[str, Any]:
        """Return the capability document for one item type in one workspace.

        The field list comes from :meth:`TableQueryService.attributes`, i.e. the
        resolved workspace attribute definition with the built-in fallback. A
        hidden or absent attribute is therefore not filterable, regardless of
        what the database model has.

        Each field additionally carries ``values``: the value suggestions the
        editor's completion offers (workflow states, enum options, boolean
        literals and the workspace actor set — see
        :func:`application.filter_values.value_suggestions`). The list is
        advisory and bounded; the parser and the compiler remain the authority,
        so a stale suggestion can never widen what a filter reaches.
        """
        self._set_tenant_context(ctx)
        assert_read_permission(ctx, what="reading filter capabilities")
        item_type = clean_item_type(item_type)
        attributes = TableQueryService().attributes(ctx, workspace_id, item_type)
        caps = build_capabilities(item_type, attributes)
        document = caps.to_dict()
        suggestions = value_suggestions(
            item_type,
            attributes,
            workspace_id=workspace_id,
            resolver=ActorValueResolver.for_context(ctx, workspace_id),
        )
        for entry in document.get("fields", []):
            entry["values"] = suggestions.get(entry.get("name"), [])
        return {
            "item_type": item_type,
            "dialect": DEFAULT_DIALECT_ID,
            "dialects": list_dialects(),
            **document,
        }

    def validate(
        self,
        ctx: AuthContext,
        workspace_id: UUID,
        item_type: str,
        expression: str,
        dialect_id: str | None = None,
    ) -> dict[str, Any]:
        """Parse *expression* and report issues without touching rows.

        Returns ``{"valid": True, "issues": []}`` for a well-formed expression,
        or ``{"valid": False, "issues": [{code, message, position, length}, …]}``.
        An unknown dialect is reported as an issue (``FILTER_UNKNOWN_DIALECT``),
        not raised, so the same endpoint serves a builder that has a stale
        dialect id.
        """
        self._set_tenant_context(ctx)
        assert_read_permission(ctx, what="validating a filter")
        item_type = clean_item_type(item_type)
        attributes = TableQueryService().attributes(ctx, workspace_id, item_type)
        caps = build_capabilities(item_type, attributes)
        try:
            get_dialect(dialect_id).parse(expression, caps)
        except FilterError as exc:
            return exc.to_dict()
        return {"valid": True, "issues": []}

    def compile_expression_q(
        self,
        ctx: AuthContext,
        workspace_id: UUID,
        item_type: str,
        expression: str,
        dialect_id: str | None = None,
    ):
        """Parse *expression* and return the compiled Django ``Q``.

        Raises:
            FilterError: any syntax/allow-list/type/limit rejection, with a
                source position. The REST layer maps it to a structured 400.
        """
        self._set_tenant_context(ctx)
        # H-08 (#2518): this is a read path like capabilities()/validate() and
        # must apply the same positive RBAC gate instead of relying on the
        # calling view's permission class alone.
        assert_read_permission(ctx, what="compiling a filter")
        item_type = clean_item_type(item_type)
        attributes = TableQueryService().attributes(ctx, workspace_id, item_type)
        caps = build_capabilities(item_type, attributes)
        node = get_dialect(dialect_id).parse(expression, caps)
        return compile_filter_node(
            item_type,
            attributes,
            node,
            tenant_id=ctx.tenant_id,
            workspace_id=workspace_id,
            # A typed expression names people by name, not by uuid; the
            # resolver is scoped to this workspace's actor set so it cannot
            # become a tenant-wide user directory (see application.filter_values).
            actor_resolver=ActorValueResolver.for_context(ctx, workspace_id),
        )
