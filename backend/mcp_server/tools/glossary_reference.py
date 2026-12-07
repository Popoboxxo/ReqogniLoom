"""Glossary reference maintenance over MCP (``glossary.reference_*``, #2214).

The three REST actions of ``rest_api.views_catalog`` (the ``GlossaryViewSet``'s
``references/*`` actions, ``#1266``) had no MCP twin:

  POST /api/v1/glossary/references/resolve/          → glossary.reference_resolve
  POST /api/v1/glossary/references/insert/           → glossary.reference_insert
  POST /api/v1/glossary/references/upgrade-to-head/  → glossary.reference_upgrade_to_head

All three are thin wrappers over
:class:`application.glossary_reference_service.GlossaryReferenceService`; no
business logic is duplicated (ADR-01).

Read/write classification (evidence, not assumption)
----------------------------------------------------

* ``glossary.reference_resolve`` — **read**. ``GlossaryReferenceService.
  resolve_text`` → ``resolve_references`` → ``reference_mode`` and
  ``_definition_at`` issue ``SELECT`` statements only (``values_list`` /
  ``filter().first()``); the method has no ``save``/``update``/``create`` and
  writes no trace link. Declared in ``read_only`` so a READ_ONLY-scoped API key
  may call it and ``tools/list`` advertises it as a read.
* ``glossary.reference_upgrade_to_head`` — **read**. ``upgrade_text_to_head``
  likewise only reads (``values_list("version")``) and rewrites the *returned
  string*; the stored text is never persisted by this service (the caller saves
  the new text through the ordinary artifact update path, which is gated on its
  own). Also declared in ``read_only``.
* ``glossary.reference_insert`` — **write**. ``insert_reference`` is decorated
  with ``atomic_transaction`` and creates the usage ``TraceLink``
  (``_ensure_reference_link`` → ``TraceLinkService.create_trace_link``). It is
  declared in ``write_tools`` and therefore RBAC-gated like every other write.

Prefix sharing
--------------

The ``glossary`` prefix stays owned by ``GenericCrudToolGroup("glossary",
GlossaryService, item_type="GlossaryTerm")`` — introducing a second prefix for
these three tools would break the documented prefix count, and two groups
cannot both own one prefix in the registry. ``GlossaryReferenceToolGroup``
therefore follows the mechanism ``AdminToolGroup`` uses for ``workspace.*``
(see ``mcp_server/tools/admin.py``): it is registered under the prefix and
FORWARDS every tool name it does not handle to the wrapped generic group. Its
``get_tool_schemas`` concatenates both halves so the published catalogue still
contains the generic CRUD tools.
"""
from __future__ import annotations

from typing import Any

from application.glossary_reference_service import GlossaryReferenceService
from auth_tenancy.context import AuthContext
from link_types.builtin import GLOSSARY_TERM_LEGACY_LINK_TYPE
from mcp_server.protocol_handler import ToolResult
from mcp_server.tools.base import BaseToolGroup, reject_unknown_params, require_uuid
from mcp_server.tools.generic import GenericCrudToolGroup
from traceability.types import LinkType


class GlossaryReferenceToolGroup(BaseToolGroup):
    """``glossary.reference_*`` tools, forwarding the rest of the prefix."""

    _TOOL_MAP = {
        "glossary.reference_resolve": "_handle_reference_resolve",
        "glossary.reference_insert": "_handle_reference_insert",
        "glossary.reference_upgrade_to_head": "_handle_reference_upgrade_to_head",
    }

    _TOOL_SCHEMAS = [
        {
            "name": "glossary.reference_resolve",
            "description": (
                "Resolve every [[glossary:<global_uuid>@<revision>]] reference "
                "token in a text (read-only). Mirrors "
                "POST /api/v1/glossary/references/resolve/: returns the "
                "workspace reference mode, has_drift and one entry per distinct "
                "(global_uuid, revision) token with the definition at the "
                "resolved revision, the head revision and the drift flag. "
                "Nothing is persisted."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "workspace_id": {
                        "type": "string",
                        "description": "Required. UUID of the workspace.",
                    },
                    "text": {
                        "type": "string",
                        "description": (
                            "Text whose reference tokens are resolved; omitted "
                            "or empty answers the mode with no references."
                        ),
                    },
                },
                "required": ["workspace_id"],
            },
        },
        {
            "name": "glossary.reference_insert",
            "description": (
                "Insert a term reference into a text (write). Mirrors "
                "POST /api/v1/glossary/references/insert/: creates the usage "
                f"trace link ({GLOSSARY_TERM_LEGACY_LINK_TYPE!r} when the "
                "workspace catalog still carries it, else "
                f"{LinkType.REFERENCES.value!r}) and returns the token to "
                "insert, pinned to the term's current revision unless the "
                "workspace is in always_head mode. An unknown term answers "
                "NOT_FOUND; a duplicate edge is tolerated (the usage already "
                "exists)."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "workspace_id": {
                        "type": "string",
                        "description": "Required. UUID of the workspace.",
                    },
                    "source_artifact_id": {
                        "type": "string",
                        "description": (
                            "Required. UUID of the artifact whose text receives "
                            "the reference; it becomes the link source."
                        ),
                    },
                    "global_uuid": {
                        "type": "string",
                        "description": (
                            "Required. The term's stable global identity "
                            "(GlossaryTerm.global_uuid / artifact_id)."
                        ),
                    },
                },
                "required": ["workspace_id", "source_artifact_id", "global_uuid"],
            },
        },
        {
            "name": "glossary.reference_upgrade_to_head",
            "description": (
                "Re-pin every version-pinned glossary reference token in a text "
                "to the term's current head (read-only; the stored text is not "
                "written). Mirrors "
                "POST /api/v1/glossary/references/upgrade-to-head/: returns "
                "{text, upgraded}. Bare tokens and tokens whose term is unknown "
                "are left untouched."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "workspace_id": {
                        "type": "string",
                        "description": "Required. UUID of the workspace.",
                    },
                    "text": {
                        "type": "string",
                        "description": (
                            "Text whose pinned reference tokens are rewritten "
                            "to head; omitted or empty answers {text: '', "
                            "upgraded: 0}."
                        ),
                    },
                },
                "required": ["workspace_id"],
            },
        },
    ]

    def __init__(self, generic_group: GenericCrudToolGroup | None = None) -> None:
        # The wrapped generic group owns the CRUD half of the ``glossary``
        # prefix (read/query/create/update/delete/outdate/reactivate). It is
        # injected at registration time so the registry keeps exactly one
        # instance per prefix.
        self._generic = generic_group

    # ------------------------------------------------------------------
    # Dispatcher override — AdminToolGroup's prefix-fallthrough mechanism
    # ------------------------------------------------------------------

    def execute_tool(
        self,
        tool_name: str,
        params: dict[str, Any],
        auth_context: AuthContext,
        api_key: str,
    ) -> ToolResult:
        """Dispatch to a reference handler, or fall through to the generic group."""
        if tool_name in self._TOOL_MAP:
            return super().execute_tool(
                tool_name=tool_name,
                params=params,
                auth_context=auth_context,
                api_key=api_key,
            )
        if self._generic is None:  # defensive: only buildable via registration
            return ToolResult.error(
                "UNKNOWN_TOOL", f"Tool '{tool_name}' not found in the glossary group."
            )
        return self._generic.execute_tool(
            tool_name=tool_name,
            params=params,
            auth_context=auth_context,
            api_key=api_key,
        )

    def get_tool_schemas(self) -> list[dict[str, Any]]:
        """Publish the reference tools plus the wrapped generic CRUD tools.

        The registry builds ``tools/list`` and the manifest from the schemas of
        the group registered under the prefix, so the generic half must be
        concatenated here — otherwise the shared prefix would lose its CRUD
        tools from the catalogue.
        """
        schemas = list(self._TOOL_SCHEMAS)
        if self._generic is not None:
            schemas.extend(self._generic.get_tool_schemas())
        return schemas

    # ---------- Handlers ----------

    def _service(self) -> GlossaryReferenceService:
        return GlossaryReferenceService()

    def _handle_reference_resolve(
        self, *, params: dict[str, Any], auth_context: AuthContext, api_key: str
    ) -> ToolResult:
        """glossary.reference_resolve — resolve tokens in a text (read)."""
        reject_unknown_params(
            params, ["workspace_id", "text"], "glossary.reference_resolve"
        )
        workspace_id = require_uuid(params, "workspace_id")
        text = params.get("text") or ""
        return ToolResult.ok(
            self._service().resolve_text(auth_context, workspace_id, text)
        )

    def _handle_reference_insert(
        self, *, params: dict[str, Any], auth_context: AuthContext, api_key: str
    ) -> ToolResult:
        """glossary.reference_insert — create the usage link and token (write)."""
        reject_unknown_params(
            params,
            ["workspace_id", "source_artifact_id", "global_uuid"],
            "glossary.reference_insert",
        )
        workspace_id = require_uuid(params, "workspace_id")
        source_artifact_id = require_uuid(params, "source_artifact_id")
        global_uuid = require_uuid(params, "global_uuid")
        return ToolResult.ok(
            self._service().insert_reference(
                auth_context, workspace_id, source_artifact_id, global_uuid
            )
        )

    def _handle_reference_upgrade_to_head(
        self, *, params: dict[str, Any], auth_context: AuthContext, api_key: str
    ) -> ToolResult:
        """glossary.reference_upgrade_to_head — rewrite pins to head (read)."""
        reject_unknown_params(
            params, ["workspace_id", "text"], "glossary.reference_upgrade_to_head"
        )
        workspace_id = require_uuid(params, "workspace_id")
        text = params.get("text") or ""
        new_text, upgraded = self._service().upgrade_text_to_head(
            auth_context, workspace_id, text
        )
        return ToolResult.ok({"text": new_text, "upgraded": upgraded})


__all__ = ["GlossaryReferenceToolGroup"]
