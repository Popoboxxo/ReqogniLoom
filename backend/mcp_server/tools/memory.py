"""MemoryToolGroup — MCP tool group for AI Long-Term Memory (Spec 2026-08-24, RFC #1002 PR B).

Exposes ``memory.write`` / ``memory.get`` / ``memory.query`` / ``memory.list``
/ ``memory.forget`` / ``memory.digest`` / ``memory.ask`` over the
``MemoryEntryService`` façade (ADR-01: the tools perform no ORM access of their
own). ``memory.query``/``memory.list``/``memory.get``/``memory.digest`` are
read-only (registered in ``_READ_ONLY_TOOL_NAMES``);
``memory.write``/``memory.forget``/``memory.ask`` are writes and are RBAC-gated
(``_WRITE_TOOL_PREFIXES``) in addition to the ``MemoryPolicy`` check the service
performs. ``memory.ask`` is write-gated even though it is a read semantically:
it invokes a generative LLM call (``peer.chat`` on Honcho), so a read_only/
Viewer key must not be able to drive LLM spend -- the same rule as
``interview.grounding_context``.

Scopes: ``user`` (own only), ``workspace`` (any active role to read, Editor+ to
write), ``artifact`` (role in the artifact's workspace). The service resolves
the artifact's workspace and applies the matrix; these handlers only translate
parameters and errors.

Surface added by the Wave-7 memory-MCP stream (#1301/#1302/#1300), each mapped
1:1 onto an existing REST service so no domain logic is duplicated here:

* ``memory.promote`` (#1301) — the MCP twin of
  ``POST /api/v1/memory/entries/<id>/promote/``; delegates to
  ``MemoryEntryService.promote`` (own user memory -> workspace, Editor+ in the
  target workspace).
* ``memory.overview`` / ``memory.projection`` / ``memory.export`` /
  ``memory.delete_workspace`` / ``memory.settings`` (#1302) — the MCP twins of
  the System-Admin REST memory surface. The four ``MemoryAdminService``
  operations re-assert ``System-Admin`` inside the service;
  ``memory.settings`` (whose service deliberately has no ctx check — see
  ``MemorySettingsService``'s docstring) applies the same ``MemoryPolicy``
  System-Admin gate the REST view uses.
* ``memory.remember_interaction`` (#1300, MCP part only) — explicitly triggers
  the consolidation pipeline (``memory.tasks.consolidate_interaction_task``)
  for one interaction, so the LLM extraction + duplicate/contradiction
  three-way logic runs instead of a raw ``memory.write``. The event/projector
  wiring for the automatic path is a separate stream.

These five admin tools and the two remaining writes are fail-closed
write-classified (see ``tool_registry``): a read_only/AUTHOR key must not reach
the tenant-wide admin surface or drive an LLM/embedding call. The admin five
additionally require the ADMIN capability tier (``_GOVERNANCE_TOOL_NAMES``),
mirroring the System-Admin bar REST enforces.

Every response carries ``backend`` and ``degraded`` (F9): a read that returns no
rows while the backend is unhealthy answers ``degraded=true``, so an agent can
tell "nothing remembered" apart from "backend down".

Note on the write gate: the dispatcher's fail-closed RBAC gate requires
``Operation.WRITE`` for ``memory.write``, so a Viewer-scoped key cannot reach it
even for its own user-scoped memory. That is the same narrowing every MCP write
tool applies, and it is deliberate — the REST matrix's "any authenticated user
writes own" is enforced by ``MemoryPolicy`` there.
"""
from __future__ import annotations

import uuid
from collections.abc import Callable
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from application.base import NotFoundError, PermissionDeniedError, ValidationError
from application.memory_admin_service import MemoryAdminService
from application.memory_entry_service import MemoryEntryService
from application.memory_settings_service import MemorySettingsService
from auth_tenancy.context import AuthContext
from mcp_server.protocol_handler import ToolResult
from mcp_server.tools.base import (
    BaseToolGroup,
    ParameterError,
    optional_uuid,
    require_param,
    require_uuid,
)
from memory.backends import (
    VALID_QUERY_SOURCES,
    VALID_REASONING_LEVELS,
    MemoryBackendUnavailableError,
)
from memory.health import envelope, lite_envelope
from memory.policy import MemoryPolicy
from memory.prompts import MAX_INTERACTION_TEXT_CHARS, validate_interaction_text
from memory.ratelimit import MemoryWriteRateLimitExceeded


def _jsonable(value: Any) -> Any:
    """Recursively coerce UUID/datetime/date/Decimal into JSON-safe values.

    The admin memory services (``MemoryAdminService``) return ORM-typed fields
    — ``workspace_id`` UUIDs, ``created_at``/``last_consolidated_at``
    datetimes — that the MCP response encoder (``json.dumps``) cannot
    serialise. Mirrors ``GenericCrudToolGroup._jsonify``; kept local because
    that one is a private staticmethod of an unrelated group.
    """
    if isinstance(value, uuid.UUID):
        return str(value)
    # datetime is a subclass of date -- check it first for full ISO precision.
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, dict):
        return {key: _jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(item) for item in value]
    return value


#: Spec §12 (Loom vs. memory), named verbatim in every ``memory.*`` tool
#: description (F3-T8). Conversation memory ("what was said") is not Loom's
#: explicit work state ("where the work stands", ``work_item.*``/documents).
LOOM_MEMORY_BOUNDARY = (
    "Conversation memory ('what was said', Honcho) is not Loom work state "
    "('where the work stands', work_item.*/documents, explicit and queryable); "
    "Loom work state is not duplicated here."
)


class MemoryToolGroup(BaseToolGroup):
    """MCP tool group for consolidated AI long-term memory."""

    _TOOL_MAP = {
        "memory.write": "_handle_write",
        "memory.entry_update": "_handle_entry_update",
        "memory.get": "_handle_get",
        "memory.query": "_handle_query",
        "memory.list": "_handle_list",
        "memory.forget": "_handle_forget",
        "memory.digest": "_handle_digest",
        "memory.session_summaries": "_handle_session_summaries",
        "memory.ask": "_handle_ask",
        "memory.evidence_ask": "_handle_evidence_ask",
        # Wave-7 memory-MCP stream (#1301/#1302/#1300).
        "memory.promote": "_handle_promote",
        "memory.remember_interaction": "_handle_remember_interaction",
        "memory.overview": "_handle_overview",
        "memory.projection": "_handle_projection",
        "memory.export": "_handle_export",
        "memory.settings": "_handle_settings",
        "memory.delete_workspace": "_handle_delete_workspace",
    }
    _TOOL_SCHEMAS = [
        {
            "name": "memory.write",
            "description": (
                "Persist a memory fact. scope=user writes for the caller, "
                "workspace/artifact require Editor+ in the owning workspace."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "content": {"type": "string"},
                    "scope": {"type": "string", "enum": ["workspace", "user", "artifact"]},
                    "workspace_id": {"type": "string", "format": "uuid"},
                    "artifact_id": {"type": "string", "format": "uuid"},
                    "confidence": {"type": "number", "default": 1.0},
                    "change_reason": {"type": "string"},
                },
                "required": ["content", "scope"],
            },
        },
        {
            "name": "memory.get",
            "description": "Fetch one memory entry with its full provenance.",
            "inputSchema": {
                "type": "object",
                "properties": {"entry_id": {"type": "string"}},
                "required": ["entry_id"],
            },
        },
        {
            "name": "memory.entry_update",
            "description": (
                "Replace one memory entry's content, history-preserving (write). "
                "The old row stays and is marked superseded by a NEW entry in the "
                "SAME scope, so the returned entry_id differs from the one you "
                "sent. A PATCH can never move a fact between scopes: the scope "
                "and owner come from the stored row. "
                + LOOM_MEMORY_BOUNDARY
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "entry_id": {"type": "string"},
                    "content": {"type": "string"},
                    "confidence": {"type": ["number", "null"]},
                    "change_reason": {"type": "string"},
                },
                "required": ["entry_id", "content"],
            },
        },
        {
            "name": "memory.digest",
            "description": (
                "Consolidated digest of one memory scope: the active backend's "
                "prompt-ready summary of what a workspace (or one artifact in "
                "it) remembers right now."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "workspace_id": {"type": "string", "format": "uuid"},
                    "artifact_id": {"type": "string", "format": "uuid"},
                },
                "required": ["workspace_id"],
            },
        },
        {
            "name": "memory.session_summaries",
            "description": (
                "Engine summaries of ONE memory session (read): the session "
                "must belong to this workspace's peer or to the caller's own "
                "user peer, otherwise NOT_FOUND. A backend without a session "
                "surface cannot confirm any session, so it answers NOT_FOUND "
                "as well."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "workspace_id": {"type": "string", "format": "uuid"},
                    "session_id": {"type": "string"},
                },
                "required": ["workspace_id", "session_id"],
            },
        },
        {
            "name": "memory.ask",
            "description": (
                "Answer a natural-language question from one memory scope "
                "(the backend's dialectic surface; workspace, or one artifact "
                "in it). Degrades on backends without a generative engine."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "maxLength": 10000},
                    "workspace_id": {"type": "string", "format": "uuid"},
                    "artifact_id": {"type": "string", "format": "uuid"},
                    "reasoning_level": {
                        "type": "string",
                        # Derived from the backend contract so the MCP surface
                        # and VALID_REASONING_LEVELS cannot drift apart.
                        "enum": list(VALID_REASONING_LEVELS),
                    },
                },
                "required": ["query", "workspace_id"],
            },
        },
        {
            "name": "memory.evidence_ask",
            "description": (
                "Composed evidence answer: memory.ask + semantic artifact search "
                "+ trace links. Returns answer, memory_entries, artifact_hits, "
                "link_paths and explicit no_evidence."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "maxLength": 10000},
                    "workspace_id": {"type": "string", "format": "uuid"},
                    "artifact_id": {"type": "string", "format": "uuid"},
                    "reasoning_level": {
                        "type": "string",
                        "enum": list(VALID_REASONING_LEVELS),
                    },
                },
                "required": ["query", "workspace_id"],
            },
        },
        {
            "name": "memory.query",
            "description": (
                "Semantic search over one or more memory scopes "
                "(workspace, user, artifact). 'source' selects what is "
                "searched: 'facts' (default) the backend's stored/derived "
                "conclusions, 'derived' its message-level (raw messages) "
                "recall, 'all' both. On a backend without a second recall "
                "surface 'derived'/'all' answer an empty list with "
                "degraded=true."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "scope": {"type": "string", "enum": ["workspace", "user", "artifact"]},
                    "scopes": {
                        "type": "array",
                        "items": {"type": "string", "enum": ["workspace", "user", "artifact"]},
                    },
                    "workspace_id": {"type": "string", "format": "uuid"},
                    "artifact_id": {"type": "string", "format": "uuid"},
                    "query": {"type": "string"},
                    "top_k": {"type": "integer", "default": 5},
                    "min_score": {
                        "type": "number",
                        "minimum": 0,
                        "maximum": 1,
                        "description": (
                            "Relevance floor in [0, 1] (#2261). Hits below it are "
                            "dropped instead of padded back up to top_k. Omit to "
                            "use the workspace/tenant memory.search.min_score "
                            "(default 0.25); 0 disables."
                        ),
                    },
                    "source": {
                        "type": "string",
                        # Derived from the backend contract (T-A4-3) so the
                        # MCP surface and VALID_QUERY_SOURCES cannot drift.
                        "enum": list(VALID_QUERY_SOURCES),
                        "default": "facts",
                    },
                },
                "required": ["query"],
            },
        },
        {
            "name": "memory.list",
            "description": "Chronological listing of recent memory entries, no similarity search.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "scope": {"type": "string", "enum": ["workspace", "user", "artifact"]},
                    "workspace_id": {"type": "string", "format": "uuid"},
                    "artifact_id": {"type": "string", "format": "uuid"},
                    "limit": {"type": "integer", "default": 20},
                    "page": {"type": "integer", "default": 1},
                    "page_size": {"type": "integer", "default": 25},
                    "contributor_user_id": {"type": "string", "format": "uuid"},
                },
                "required": [],
            },
        },
        {
            "name": "memory.forget",
            "description": (
                "Delete a memory entry. Requires ownership (own user memory) or "
                "workspace-admin (workspace/artifact memory)."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "entry_id": {"type": "string"},
                    "change_reason": {"type": "string"},
                },
                "required": ["entry_id"],
            },
        },
        {
            "name": "memory.promote",
            "description": (
                "Promote the caller's own user-scoped memory into a workspace "
                "(write). Editor+ in the target workspace; the original entry is "
                "kept and marked superseded_by the new one."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "entry_id": {"type": "string"},
                    "workspace_id": {"type": "string", "format": "uuid"},
                    "change_reason": {"type": "string"},
                },
                "required": ["entry_id", "workspace_id"],
            },
        },
        {
            "name": "memory.remember_interaction",
            "description": (
                "Enqueue the memory consolidation pipeline for one interaction "
                "text (write): an active worker runs LLM fact extraction + "
                "duplicate/contradiction handling, so this is NOT a raw write. "
                "Throttle/capability note: this triggers a guarded LLM "
                "extraction call (per-purpose timeout, tenant daily token "
                "budget with graceful skip + audit on exhaustion) and the "
                "interaction is bounded by MAX_INTERACTION_TEXT_CHARS; "
                "extracted facts are hard-capped in count and size."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "workspace_id": {"type": "string", "format": "uuid"},
                    "interaction_text": {
                        "type": "string",
                        # AI-001: advertised cap; mirrored by the runtime
                        # validate_interaction_text() check in the handler and
                        # the Celery task wrapper.
                        "maxLength": MAX_INTERACTION_TEXT_CHARS,
                    },
                    "artifact_id": {"type": "string", "format": "uuid"},
                    "entity_type": {"type": "string"},
                },
                "required": ["workspace_id", "interaction_text"],
            },
        },
        {
            "name": "memory.overview",
            "description": (
                "System-Admin overview of every workspace's memory in the "
                "active tenant: enabled flag, per-tier entry counts, contributor "
                "count and last consolidation timestamp."
            ),
            "inputSchema": {"type": "object", "properties": {}, "required": []},
        },
        {
            "name": "memory.projection",
            "description": (
                "System-Admin 2D PCA projection + similarity clustering of the "
                "scoped memory embeddings. scope='workspace' needs workspace_id; "
                "scope='global' spans the tenant."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "scope": {"type": "string", "enum": ["workspace", "global"]},
                    "workspace_id": {"type": "string", "format": "uuid"},
                },
                "required": ["scope"],
            },
        },
        {
            "name": "memory.export",
            "description": (
                "System-Admin DSGVO export of the tenant's live memory entries "
                "across both team-owned tiers (JSON shape; the REST twin also "
                "offers CSV)."
            ),
            "inputSchema": {"type": "object", "properties": {}, "required": []},
        },
        {
            "name": "memory.settings",
            "description": (
                "System-Admin view of the deployment-global effective memory "
                "configuration (DB override falling back to env vars per field), "
                "with a <field>_is_override flag per field."
            ),
            "inputSchema": {"type": "object", "properties": {}, "required": []},
        },
        {
            "name": "memory.delete_workspace",
            "description": (
                "System-Admin DSGVO delete of every memory tier a workspace "
                "owns (workspace, its artifacts and its current members' user "
                "memory) through the active backend."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "workspace_id": {"type": "string", "format": "uuid"},
                },
                "required": ["workspace_id"],
            },
        },
    ]

    # F3-T8 (spec §12): the boundary is named verbatim in every tool
    # description, not only in this module's docstring.
    for _schema in _TOOL_SCHEMAS:
        _schema["description"] = (
            f"{_schema['description']} {LOOM_MEMORY_BOUNDARY}"
        )
    del _schema

    # ------------------------------------------------------------------
    # Handlers
    # ------------------------------------------------------------------

    def _handle_write(
        self, *, params: dict[str, Any], auth_context: AuthContext, api_key: str
    ) -> ToolResult:
        """Persist a memory fact (write)."""
        content = require_param(params, "content")
        scope = require_param(params, "scope")
        workspace_id = optional_uuid(params, "workspace_id")
        artifact_id = optional_uuid(params, "artifact_id")
        confidence = params.get("confidence", 1.0)
        return self._service_call(
            lambda: MemoryEntryService().write(
                auth_context,
                content=content,
                scope=scope,
                workspace_id=workspace_id,
                artifact_id=artifact_id,
                confidence=confidence,
                change_reason=params.get("change_reason"),
            )
        )

    def _handle_get(
        self, *, params: dict[str, Any], auth_context: AuthContext, api_key: str
    ) -> ToolResult:
        """Return one entry's full view (read-only)."""
        entry_id = require_param(params, "entry_id")
        return self._service_call(
            lambda: MemoryEntryService().get(auth_context, entry_id=entry_id)
        )

    def _handle_entry_update(
        self, *, params: dict[str, Any], auth_context: AuthContext, api_key: str
    ) -> ToolResult:
        """Replace one entry's content history-preservingly (write, #1291).

        ``MemoryEntryService.update`` writes the corrected content as a NEW
        entry and marks the edited row ``superseded_by`` it, so the response is
        the *new* entry's view. Scope and owner come from the stored row, never
        the body. ``MemoryPolicy`` decides authorisation inside the service
        (owner for user scope, Editor+ in the owning workspace otherwise), and
        the ``memory.write`` rate limiter is charged because the write
        re-embeds the content.
        """
        entry_id = require_param(params, "entry_id")
        content = require_param(params, "content")
        confidence = params.get("confidence")
        if confidence is not None:
            try:
                confidence = float(confidence)
            except (TypeError, ValueError):
                raise ParameterError("'confidence' must be a number.") from None
        return self._service_call(
            lambda: MemoryEntryService().update(
                auth_context,
                entry_id=entry_id,
                content=str(content),
                confidence=confidence,
                change_reason=params.get("change_reason"),
            )
        )

    def _handle_digest(
        self, *, params: dict[str, Any], auth_context: AuthContext, api_key: str
    ) -> ToolResult:
        """Return the active backend's digest for one scope (read-only).

        ``workspace_id`` is required because it is also the scope id when no
        ``artifact_id`` is given; with an ``artifact_id`` the service resolves
        the artifact's owning workspace itself. The response is the digest's
        own fields — ``generated_at`` is serialised to ISO-8601 because the
        service returns a ``datetime``. Besides ``digest``/``generated_at``/
        ``backend``/``degraded`` the answer carries the AP-B5.1 (#1155)
        derivation pair: ``derivation_status`` (one of ``ok``/``none``/
        ``failed``/``unsupported``/``unknown`` — whether the engine's DERIVER
        has produced anything for this scope, machine-distinguishable from
        "the read itself degraded") and ``derived_count`` (exact count only
        when the backend could bound it, else ``null`` — never a fabricated
        total). On pgvector the pair is always ``unsupported``/``null``.
        """
        workspace_id = require_param(params, "workspace_id")
        artifact_id = optional_uuid(params, "artifact_id")

        def _call() -> dict[str, Any]:
            digest = MemoryEntryService().digest(
                auth_context, workspace_id=workspace_id, artifact_id=artifact_id
            )
            return {
                "digest": digest.text,
                "generated_at": digest.generated_at.isoformat(),
                "backend": digest.backend,
                "degraded": digest.degraded,
                "derivation_status": digest.derivation_status,
                "derived_count": digest.derived_count,
            }

        return self._service_call(_call)

    def _handle_session_summaries(
        self, *, params: dict[str, Any], auth_context: AuthContext, api_key: str
    ) -> ToolResult:
        """Engine summaries of one session (read-only, Plan A T-A4-5).

        Same service call and therefore the same body as the REST twin
        ``GET /api/v1/workspaces/<id>/memory/sessions/<session_id>/summaries/``:
        ``{summaries, backend, degraded, detail}``, sorted by ``created_at``
        then ``kind``. ``workspace_id`` is required because it scopes both the
        RBAC gate and the QR-S04 ownership check; a session belonging to
        another workspace/user peer answers ``NOT_FOUND``, never a hint that it
        exists.

        ``session_id`` is coerced to ``str`` before the service sees it (security
        review LOW-1): JSON-RPC has no type enforcement, so ``{"session_id":
        123}`` used to reach ``str.strip()`` and escape as an ``AttributeError``
        (``INTERNAL_ERROR``) from inside the authorisation path. A non-string
        now either misses its required-parameter check
        (``VALIDATION_ERROR``) or simply matches no session (``NOT_FOUND``).
        """
        workspace_id = require_uuid(params, "workspace_id")
        session_id = str(require_param(params, "session_id"))
        return self._service_call(
            lambda: MemoryEntryService().session_summaries(
                auth_context, workspace_id=workspace_id, session_id=session_id
            )
        )

    def _handle_evidence_ask(
        self, *, params: dict[str, Any], auth_context: AuthContext, api_key: str
    ) -> ToolResult:
        """Composed evidence answer (memory + search + trace links) (#2745)."""
        query = require_param(params, "query")
        workspace_id = require_param(params, "workspace_id")
        artifact_id = optional_uuid(params, "artifact_id")
        reasoning_level = params.get("reasoning_level")

        def _call() -> dict[str, Any]:
            from application.search_service import SearchService
            from application.trace_link_service import TraceLinkService
            service = MemoryEntryService()
            answer = service.ask(
                auth_context,
                query=query,
                workspace_id=workspace_id,
                artifact_id=artifact_id,
                reasoning_level=reasoning_level,
            )
            memory_hits = service.search(
                auth_context,
                query=str(query or ""),
                scopes=["workspace", "artifact"] if artifact_id else ["workspace"],
                workspace_id=workspace_id,
                artifact_id=artifact_id,
                top_k=5,
                source="facts",
            )
            artifact_hits: list[dict[str, Any]] = []
            link_paths: list[dict[str, Any]] = []
            degraded_reasons: list[str] = []
            try:
                sr = SearchService().search(
                    query=str(query or ""), ctx=auth_context, workspace_id=workspace_id,
                    page=1, limit=5, mode="hybrid", include_outdated=False,
                )
                artifact_hits = [{
                    "id": h.id, "artifact_type": h.artifact_type, "title": h.title,
                    "relevance_score": h.relevance_score, "status": h.status,
                } for h in sr.results]
                if sr.degraded and sr.degraded_reason:
                    degraded_reasons.append(f"search:{sr.degraded_reason}")
            except Exception as exc:  # noqa: BLE001
                degraded_reasons.append(f"search:{exc.__class__.__name__}")
            try:
                tls = TraceLinkService()
                for hit in artifact_hits[:3]:
                    for link in tls.list_links_for_entity(str(hit["id"]), ctx=auth_context)[:10]:
                        src = str(getattr(link, "source_id", ""))
                        tgt = str(getattr(link, "target_id", ""))
                        ltype = str(getattr(link, "link_type", ""))
                        link_paths.append({"link_id": str(getattr(link, "id", "")), "source_id": src, "target_id": tgt, "link_type": ltype, "path": [src, tgt]})
            except Exception as exc:  # noqa: BLE001
                degraded_reasons.append(f"trace:{exc.__class__.__name__}")
            memory_items = memory_hits.get("items", []) if isinstance(memory_hits, dict) else []
            return {
                "answer": answer.text,
                "generated_at": answer.generated_at.isoformat(),
                "backend": answer.backend,
                "degraded": answer.degraded or bool(degraded_reasons),
                "detail": answer.detail or (";".join(degraded_reasons) if degraded_reasons else ""),
                "memory_entries": memory_items,
                "artifact_ids": [h["id"] for h in artifact_hits],
                "artifact_hits": artifact_hits,
                "link_paths": link_paths,
                "no_evidence": (not memory_items and not artifact_hits and not link_paths),
            }

        return self._service_call(_call)

    def _handle_ask(
        self, *, params: dict[str, Any], auth_context: AuthContext, api_key: str
    ) -> ToolResult:
        """Answer a natural-language question from one scope (LLM-invoking write).

        Mirrors :meth:`_handle_digest`'s scope handling: ``workspace_id`` is
        required (it is also the scope id when no ``artifact_id`` is given;
        with one, the service resolves the artifact's owning workspace).
        Honcho's dialectic engine produces the answer; a backend without one
        (pgvector) returns ``degraded=True`` instead of raising. The response
        mirrors the digest's four keys -- ``answer``/``generated_at``/
        ``backend``/``degraded`` -- plus ``detail``, with ``generated_at``
        serialised to ISO-8601. ``detail`` carries the degradation cause as
        ``engine_error:<ExceptionClassName>`` or
        ``unknown_scope:<ExceptionClassName>`` (never user data) when the answer
        degraded, so a caller can tell a backend outage apart from an unknown
        scope -- and both from "nothing known". The exception class name stays a
        substring for backwards compatibility. On a successful answer ``detail``
        is normally empty; a dialectic backend may set the positive hint
        ``no_relevant_memory`` for a clean-empty answer (``degraded=False``).

        Registered as a WRITE tool (``_WRITE_TOOL_PREFIXES``): the call drives a
        generative LLM, so a read_only/Viewer key must not reach it.
        """
        query = require_param(params, "query")
        workspace_id = require_param(params, "workspace_id")
        artifact_id = optional_uuid(params, "artifact_id")
        reasoning_level = params.get("reasoning_level")

        def _call() -> dict[str, Any]:
            answer = MemoryEntryService().ask(
                auth_context,
                query=query,
                workspace_id=workspace_id,
                artifact_id=artifact_id,
                reasoning_level=reasoning_level,
            )
            return {
                "answer": answer.text,
                "generated_at": answer.generated_at.isoformat(),
                "backend": answer.backend,
                "degraded": answer.degraded,
                "detail": answer.detail,
            }

        return self._service_call(_call)

    def _handle_query(
        self, *, params: dict[str, Any], auth_context: AuthContext, api_key: str
    ) -> ToolResult:
        """Semantic search over one or more scopes (read-only).

        ``source`` (Plan A T-A4-3) is forwarded unchanged; the service validates
        it against ``VALID_QUERY_SOURCES`` and maps an unsupported source to an
        empty, ``degraded=true``, ``detail="unsupported"`` answer.
        """
        query_text = require_param(params, "query")
        scopes = params.get("scopes") or params.get("scope")
        workspace_id = optional_uuid(params, "workspace_id")
        artifact_id = optional_uuid(params, "artifact_id")
        top_k = params.get("top_k", 5)
        return self._service_call(
            lambda: MemoryEntryService().search(
                auth_context,
                query=query_text,
                scopes=scopes,
                workspace_id=workspace_id,
                artifact_id=artifact_id,
                top_k=top_k,
                source=params.get("source") or "facts",
                min_score=params.get("min_score"),
            ),
            entries_key=True,
        )

    def _handle_list(
        self, *, params: dict[str, Any], auth_context: AuthContext, api_key: str
    ) -> ToolResult:
        """Chronological listing of recent entries (read-only)."""
        scope = params.get("scope")
        workspace_id = optional_uuid(params, "workspace_id")
        artifact_id = optional_uuid(params, "artifact_id")
        contributor_user_id = optional_uuid(params, "contributor_user_id")
        page_size = params.get("page_size") or params.get("limit") or 20
        return self._service_call(
            lambda: MemoryEntryService().list(
                auth_context,
                workspace_id=workspace_id,
                scope=scope,
                artifact_id=artifact_id,
                contributor_user_id=contributor_user_id,
                page=params.get("page", 1),
                page_size=page_size,
            ),
            entries_key=True,
        )

    def _handle_forget(
        self, *, params: dict[str, Any], auth_context: AuthContext, api_key: str
    ) -> ToolResult:
        """Delete a memory entry (write).

        ``entry_id`` is a plain String — an external backend id (e.g. a honcho
        nanoid carried in ``backend_ref``) is a legitimate value and must not be
        coerced to a UUID. Ownership/permission is decided by ``MemoryPolicy``
        inside the service.
        """
        entry_id = require_param(params, "entry_id")
        return self._service_call(
            lambda: MemoryEntryService().forget(
                auth_context, entry_id=entry_id, change_reason=params.get("change_reason")
            ),
            # #2038: only the F9 health fields belong on an ordinary write; the
            # large capabilities block lives on memory.overview, not here.
            success={"deleted": True, **lite_envelope()},
        )

    def _handle_promote(
        self, *, params: dict[str, Any], auth_context: AuthContext, api_key: str
    ) -> ToolResult:
        """Promote own user memory into workspace scope (write, #1301).

        The MCP twin of ``POST /api/v1/memory/entries/<id>/promote/``.
        ``workspace_id`` is required (the schema says so; a caller that omits it
        gets a clear ``VALIDATION_ERROR``) even though the service would fall
        back to ``ctx.workspace_id`` — the MCP surface keeps the target explicit.
        Ownership + Editor+ in the target workspace are enforced by
        ``MemoryEntryService.promote`` / ``MemoryPolicy``; the response is the
        promoted entry's view (same shape as ``memory.write``).
        """
        entry_id = require_param(params, "entry_id")
        workspace_id = require_uuid(params, "workspace_id")
        return self._service_call(
            lambda: MemoryEntryService().promote(
                auth_context,
                entry_id=entry_id,
                target_scope="workspace",
                workspace_id=workspace_id,
                change_reason=params.get("change_reason"),
            )
        )

    def _handle_remember_interaction(
        self, *, params: dict[str, Any], auth_context: AuthContext, api_key: str
    ) -> ToolResult:
        """Enqueue the consolidation pipeline for one interaction (write, #1300).

        Unlike ``memory.write`` (a raw single fact), this dispatches
        ``memory.tasks.consolidate_interaction_task`` — the same Celery entry
        point the interview-outbox projector uses — so the LLM extraction plus
        the duplicate/contradiction three-way logic run instead of a blind
        write. The event/projector wiring for the *automatic* path is a separate
        stream; this tool is the explicit trigger.

        The call returns as soon as the task is enqueued (``scheduled`` /
        ``task_id``); the consolidation result is produced worker-side. The
        workspace memory-enabled toggle the projector honours is deliberately
        not re-checked here — same as every other ``memory.write`` surface, the
        toggle gates the automatic projector path, not an explicit call.
        """
        workspace_id = require_uuid(params, "workspace_id")
        interaction_text = require_param(params, "interaction_text")
        # AI-001: enforce the advertised hard cap here, before enqueue, so an
        # unbounded payload never reaches a worker. ValueError -> ParameterError
        # -> JSON-RPC VALIDATION_ERROR via _service_call.
        try:
            interaction_text = validate_interaction_text(interaction_text)
        except ValueError as exc:
            raise ParameterError(str(exc)) from exc
        artifact_id = optional_uuid(params, "artifact_id")
        entity_type = str(params.get("entity_type") or "")

        def _call() -> dict[str, Any]:
            from memory.tasks import consolidate_interaction_task

            result = consolidate_interaction_task.delay(
                tenant_id=str(auth_context.tenant_id),
                workspace_id=str(workspace_id),
                user_id=str(auth_context.user_id),
                interaction_text=interaction_text,
                artifact_id=str(artifact_id) if artifact_id else None,
                entity_type=entity_type,
            )
            # #1300: count the trigger source (fail-open) so "is the pipeline
            # running?" is answerable per source, not only via log-grep.
            try:
                from memory.metrics import increment_consolidation

                increment_consolidation("mcp_remember_interaction")
            except Exception:  # noqa: BLE001, S110 - metrics must never break the write
                pass
            return {"scheduled": True, "task_id": str(result.id)}

        return self._service_call(_call)

    def _handle_overview(
        self, *, params: dict[str, Any], auth_context: AuthContext, api_key: str
    ) -> ToolResult:
        """System-Admin per-workspace memory overview (read, #1302).

        MCP twin of ``GET /api/v1/system/memory/workspaces/``.
        ``MemoryAdminService.list_workspace_overview`` asserts System-Admin
        itself; the handler only JSON-serialises the ORM-typed row fields.

        This is the ONE explicit capabilities/health surface (issue #2038): the
        full :func:`~memory.health.envelope` — including the large
        ``capabilities`` block — is spread here and only here, so an agent can
        discover the active backend's capabilities in a single call instead of
        receiving that blob on every unrelated memory response.
        """
        return self._service_call(
            lambda: {
                "results": _jsonable(
                    MemoryAdminService().list_workspace_overview(auth_context)
                ),
                **envelope(),
            }
        )

    def _handle_projection(
        self, *, params: dict[str, Any], auth_context: AuthContext, api_key: str
    ) -> ToolResult:
        """System-Admin PCA/cluster projection of scoped memory (read, #1302).

        MCP twin of ``GET /api/v1/system/memory/projection/``. Scope vocabulary
        and the ``workspace_id`` requirement for ``scope='workspace'`` are owned
        by ``MemoryAdminService.get_projection`` (System-Admin asserted there),
        so a bad scope is a clear ``VALIDATION_ERROR`` rather than a raw 500.
        """
        scope = require_param(params, "scope")
        workspace_id = optional_uuid(params, "workspace_id")
        return self._service_call(
            lambda: {
                **_jsonable(
                    MemoryAdminService().get_projection(
                        auth_context, scope=scope, workspace_id=workspace_id
                    )
                ),
                **lite_envelope(),
            }
        )

    def _handle_export(
        self, *, params: dict[str, Any], auth_context: AuthContext, api_key: str
    ) -> ToolResult:
        """System-Admin DSGVO export of the tenant's memory entries (#1302).

        MCP twin of ``GET /api/v1/system/memory/entries/export/`` (JSON shape;
        the REST view additionally offers CSV). Delegates to the same
        ``MemoryAdminService.list_entries`` (System-Admin asserted there), capped
        at the shared ``EXPORT_MAX_ROWS`` bound, and reports ``truncated`` when
        the cap bit.
        """
        def _call() -> dict[str, Any]:
            from application.memory_admin_service import EXPORT_MAX_ROWS

            result = MemoryAdminService().list_entries(
                auth_context, scope="global", page=1, page_size=EXPORT_MAX_ROWS
            )
            rows = result["results"]
            return {
                "entries": _jsonable(rows),
                "count": result["count"],
                "truncated": result["count"] > len(rows),
                **lite_envelope(),
            }

        return self._service_call(_call)

    def _handle_settings(
        self, *, params: dict[str, Any], auth_context: AuthContext, api_key: str
    ) -> ToolResult:
        """System-Admin view of the effective memory configuration (#1302).

        MCP twin of ``GET /api/v1/system/memory-settings/``. Unlike the other
        admin tools, ``MemorySettingsService`` has no ctx-based check by design
        (the REST view gates it), so the same ``MemoryPolicy`` System-Admin gate
        the REST twin applies is enforced here. The env-var overlay is reused
        from ``application.memory_settings_service`` so both transports report
        the identical effective configuration instead of drifting.
        """
        def _call() -> dict[str, Any]:
            MemoryPolicy.assert_can_purge(auth_context)
            from application.memory_settings_service import (
                effective_settings_with_env_fallback,
            )

            return effective_settings_with_env_fallback(
                MemorySettingsService().get_effective_settings()
            )

        return self._service_call(_call)

    def _handle_delete_workspace(
        self, *, params: dict[str, Any], auth_context: AuthContext, api_key: str
    ) -> ToolResult:
        """System-Admin DSGVO delete of a workspace's memory (#1302).

        MCP twin of ``DELETE /api/v1/system/memory/workspaces/<id>/``.
        ``MemoryAdminService.delete_workspace_memory`` asserts System-Admin and
        answers ``NotFoundError`` for an unknown workspace; the handler only
        JSON-serialises the UUID in the result.
        """
        workspace_id = require_uuid(params, "workspace_id")
        return self._service_call(
            lambda: {
                **_jsonable(
                    MemoryAdminService().delete_workspace_memory(
                        auth_context, workspace_id
                    )
                ),
                **lite_envelope(),
            }
        )

    # ------------------------------------------------------------------
    # Error translation
    # ------------------------------------------------------------------

    def _service_call(
        self,
        call: Callable[[], Any],
        *,
        entries_key: bool = False,
        success: Any = None,
    ) -> ToolResult:
        """Run one ``MemoryEntryService`` call, translating its exceptions.

        Returns the service payload (or *success* when given) as a successful
        ``ToolResult``. ``MemoryWriteRateLimitExceeded`` maps to the dedicated
        ``RATE_LIMITED`` JSON-RPC error code with the limit/retry-after details;
        ``ParameterError`` propagates so ``execute_tool`` answers
        ``VALIDATION_ERROR``; ``MemoryBackendUnavailableError`` (issue #1823)
        answers ``SERVICE_UNAVAILABLE`` with the same bounded transport detail
        the REST layer publishes.
        """
        try:
            data = call()
        except ParameterError:
            raise
        except MemoryBackendUnavailableError as exc:
            return ToolResult.error("SERVICE_UNAVAILABLE", str(exc))
        except MemoryWriteRateLimitExceeded as exc:
            return ToolResult.error(
                "RATE_LIMITED",
                str(exc),
                details={"limit": exc.limit, "retry_after": exc.retry_after},
            )
        except PermissionDeniedError as exc:
            return ToolResult.error("PERMISSION_DENIED", str(exc))
        except NotFoundError as exc:
            return ToolResult.error("NOT_FOUND", str(exc))
        except ValidationError as exc:
            return ToolResult.error("VALIDATION_ERROR", str(exc))

        if success is not None:
            return ToolResult.ok(success)
        if entries_key and isinstance(data, dict) and "items" in data:
            payload = dict(data)
            payload["entries"] = payload.pop("items")
            return ToolResult.ok(payload)
        if isinstance(data, dict):
            return ToolResult.ok(data)
        return ToolResult.ok({"result": data})


__all__ = ["MemoryToolGroup"]
