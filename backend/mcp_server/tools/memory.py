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
    alias_param,
    optional_uuid,
    require_alias_param,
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


#: Issue #2731: additive discovery block served by ``memory.overview`` -- the
#: one capabilities surface (issue #2038). It documents the accepted parameter
#: spellings, required combinations and supported modes for the memory/context
#: read tools, so an agent can learn the alias contract without first tripping
#: over a ``-32602`` for a synonym. Purely descriptive: the handlers and
#: ``inputSchema`` declarations remain the source of truth.
MEMORY_CONTEXT_TOOL_CONTRACTS: dict[str, dict[str, Any]] = {
    "memory.ask": {
        "required": ["workspace_id"],
        "required_one_of": [["query", "question"]],
        "aliases": {"query": ["question"]},
        "modes": ["workspace scope (default)", "artifact scope via artifact_id"],
        "notes": (
            "Ask a natural-language question; 'question' is an alias for "
            "'query'. Degrades on backends without a dialectic engine."
        ),
    },
    "memory.query": {
        "required": [],
        "required_one_of": [["query", "question"]],
        "aliases": {"query": ["question"]},
        "modes": [
            "scopes: workspace | user | artifact",
            "source: facts | derived | all",
        ],
        "notes": (
            "Semantic search; 'question' is an alias for 'query' and the "
            "singular 'scope' is accepted for 'scopes'."
        ),
    },
    "memory.digest": {
        "required": ["workspace_id"],
        "required_one_of": [],
        "aliases": {},
        "modes": ["workspace scope (default)", "artifact scope via artifact_id"],
        "notes": "Consolidated digest of one scope.",
    },
    "memory.session_summaries": {
        "required": ["workspace_id"],
        "required_one_of": [["session_id", "session"]],
        "aliases": {"session_id": ["session"]},
        "modes": ["one session of this workspace's peer or the caller's user peer"],
        "notes": "Engine summaries of one session; 'session' is an alias for 'session_id'.",
    },
    "memory.projection": {
        "required": [],
        "required_one_of": [["scope", "workspace_id"]],
        "aliases": {},
        "modes": ["scope=workspace (needs workspace_id)", "scope=global"],
        "notes": (
            "System-Admin projection; passing only 'workspace_id' implies "
            "scope='workspace'."
        ),
    },
    "memory.overview": {
        "required": [],
        "required_one_of": [],
        "aliases": {},
        "modes": ["System-Admin"],
        "notes": "Capabilities/health surface; carries this 'tool_contracts' block.",
    },
    "traceability.query": {
        "required": [],
        "required_one_of": [["artifact_id", "entity_id", "source_id"]],
        "aliases": {"artifact_id": ["entity_id", "source_id"]},
        "modes": ["direction: upstream | downstream | both"],
        "notes": (
            "Accepts the business-entity id or the backing artifact id; both "
            "are resolved to the Artifact."
        ),
    },
    "context.query": {
        "required": ["artifact_id"],
        "required_one_of": [],
        "aliases": {},
        "modes": ["depth 1-20", "include: upstream/downstream/semantic/risks/issues"],
        "notes": "artifact_id is the BACKING Artifact UUID, not the entity id.",
    },
    "context.related": {
        "required": ["artifact_id"],
        "required_one_of": [],
        "aliases": {},
        "modes": ["scope: workspace"],
        "notes": "artifact_id is the BACKING Artifact UUID, not the entity id.",
    },
    "context.change_impact": {
        "required": [],
        "required_one_of": [
            ["entity_id", "artifact_id"],
            ["entity_type", "artifact_type", "type"],
        ],
        "aliases": {
            "entity_id": ["artifact_id"],
            "entity_type": ["artifact_type", "type"],
        },
        "modes": [
            "entity_type: Requirement | ArchitectureElement | TestCase | "
            "StakeholderNeed (PascalCase, case-sensitive)"
        ],
        "notes": (
            "'artifact_id' resolves the entity through its backing artifact; "
            "'entity_id' is the entity's own UUID."
        ),
    },
    "workspace.context_graph_settings": {
        "required": ["workspace_id", "enabled"],
        "required_one_of": [],
        "aliases": {},
        "modes": ["enabled is a JSON boolean (true/false), not a string"],
        "notes": "Admin-only; enabling queues an async context-graph rebuild.",
    },
}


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
        # #2751 derivation/index operations console
        "memory.derivation_health": "_handle_derivation_health",
        "memory.retry_derivation": "_handle_retry_derivation",
        "memory.reconcile_artifact_index": "_handle_reconcile_artifact_index",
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
                "as well. Pass 'session_id' (canonical) or its alias "
                "'session' (issue #2731)."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "workspace_id": {
                        "type": "string",
                        "format": "uuid",
                        "description": "UUID of the workspace that scopes the memory session.",
                    },
                    "session_id": {
                        "type": "string",
                        "description": (
                            "Session identifier to read summaries for (preferred "
                            "name). The session must belong to this workspace's "
                            "peer or to the caller's own user peer."
                        ),
                    },
                    "session": {
                        "type": "string",
                        "description": "Alias for 'session_id' (issue #2731).",
                    },
                },
                "required": ["workspace_id"],
                "anyOf": [
                    {"required": ["session_id"]},
                    {"required": ["session"]},
                ],
                "examples": [
                    {
                        "workspace_id": "00000000-0000-0000-0000-000000000000",
                        "session_id": "s_example_session",
                    },
                    {
                        "workspace_id": "00000000-0000-0000-0000-000000000000",
                        "session": "s_example_session",
                    },
                ],
            },
        },
        {
            "name": "memory.ask",
            "description": (
                "Answer a natural-language question from one memory scope "
                "(the backend's dialectic surface; workspace, or one artifact "
                "in it). Pass 'query' (canonical) or its alias 'question'. "
                "Degrades on backends without a generative engine."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "maxLength": 10000,
                        "description": "The question to ask (preferred name).",
                    },
                    "question": {
                        "type": "string",
                        "maxLength": 10000,
                        "description": "Alias for 'query' (issue #2726).",
                    },
                    "workspace_id": {"type": "string", "format": "uuid"},
                    "artifact_id": {"type": "string", "format": "uuid"},
                    "reasoning_level": {
                        "type": "string",
                        # Derived from the backend contract so the MCP surface
                        # and VALID_REASONING_LEVELS cannot drift apart.
                        "enum": list(VALID_REASONING_LEVELS),
                    },
                },
                "required": ["workspace_id"],
                "anyOf": [
                    {"required": ["query"]},
                    {"required": ["question"]},
                ],
                "examples": [
                    {
                        "workspace_id": "00000000-0000-0000-0000-000000000000",
                        "query": "Why do we prefer REST?",
                        "reasoning_level": "medium",
                    },
                    {
                        "workspace_id": "00000000-0000-0000-0000-000000000000",
                        "question": "Why do we prefer REST?",
                    },
                ],
            },
        },
        {
            "name": "memory.evidence_ask",
            "description": (
                "Composed evidence answer: memory.ask + semantic artifact search "
                "+ context graph. Returns answer, memory_entries, artifact_hits, "
                "link_paths, context, explicit no_evidence/no_reliable_evidence "
                "and deterministic confidence (0..1, #2737)."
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
                "(workspace, user, artifact). Pass 'query' (canonical) or its "
                "alias 'question'. 'source' selects what is "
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
                    "query": {
                        "type": "string",
                        "description": "Search query text (preferred name).",
                    },
                    "question": {
                        "type": "string",
                        "description": "Alias for 'query' (issue #2731).",
                    },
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
                "anyOf": [
                    {"required": ["query"]},
                    {"required": ["question"]},
                ],
                "examples": [
                    {
                        "workspace_id": "00000000-0000-0000-0000-000000000000",
                        "scope": "workspace",
                        "query": "deployment constraints",
                    },
                    {
                        "workspace_id": "00000000-0000-0000-0000-000000000000",
                        "scope": "workspace",
                        "question": "deployment constraints",
                    },
                ],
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
                "count and last consolidation timestamp. This is the capabilities "
                "surface and carries the additive 'tool_contracts' discovery "
                "block (required parameters, accepted aliases and supported "
                "modes for the memory/context tools, issue #2731)."
            ),
            "inputSchema": {"type": "object", "properties": {}, "required": []},
        },
        {
            "name": "memory.projection",
            "description": (
                "System-Admin 2D PCA projection + similarity clustering of the "
                "scoped memory embeddings. scope='workspace' needs workspace_id; "
                "scope='global' spans the tenant. Pass 'scope' explicitly, or "
                "only 'workspace_id' to imply scope='workspace' (issue #2731)."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "scope": {
                        "type": "string",
                        "enum": ["workspace", "global"],
                        "description": (
                            "Projection scope: 'workspace' (requires "
                            "workspace_id) or 'global' (whole tenant). May be "
                            "omitted when 'workspace_id' is supplied."
                        ),
                    },
                    "workspace_id": {
                        "type": "string",
                        "format": "uuid",
                        "description": (
                            "Workspace to project (required for scope='workspace'); "
                            "supplying it without 'scope' implies scope='workspace'."
                        ),
                    },
                },
                "required": [],
                "anyOf": [
                    {"required": ["scope"]},
                    {"required": ["workspace_id"]},
                ],
                "examples": [
                    {
                        "scope": "workspace",
                        "workspace_id": "00000000-0000-0000-0000-000000000000",
                    },
                    {"workspace_id": "00000000-0000-0000-0000-000000000000"},
                    {"scope": "global"},
                ],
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
        {
            "name": "memory.derivation_health",
            "description": (
                "Read memory derivation/index health (System-Admin): consolidation "
                "counters, last success/error, queue/SLO status, artifact index "
                "completeness, and retry capabilities. Unsupported/unknown fields "
                "are explicit (never invented)."
            ),
            "inputSchema": {"type": "object", "properties": {}, "required": []},
        },
        {
            "name": "memory.retry_derivation",
            "description": (
                "Trigger memory derivation/consolidation retry (System-Admin). "
                "Capability-gated: returns accepted:false,status:unsupported when "
                "the active backend has no consolidation capability."
            ),
            "inputSchema": {"type": "object", "properties": {}, "required": []},
        },
        {
            "name": "memory.reconcile_artifact_index",
            "description": (
                "Trigger bounded artifact-index reconcile/reindex (System-Admin, "
                "superuser). dry_run scans only. Non-dry-run enqueues the existing "
                "reconcile task when possible and returns queued/accepted/rejected "
                "with reason; unsupported backends return explicit unsupported."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "dry_run": {"type": "boolean", "default": False},
                    "max_entities": {"type": "integer", "minimum": 1, "maximum": 5000},
                    "workspace_id": {"type": "string", "format": "uuid"},
                    "async_mode": {"type": "boolean", "default": True},
                },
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
        session_id = str(require_alias_param(params, "session_id", "session"))
        return self._service_call(
            lambda: MemoryEntryService().session_summaries(
                auth_context, workspace_id=workspace_id, session_id=session_id
            )
        )

    def _handle_evidence_ask(
        self, *, params: dict[str, Any], auth_context: AuthContext, api_key: str
    ) -> ToolResult:
        """Composed evidence answer (memory + search + context graph) (#2745)."""
        query = require_param(params, "query")
        workspace_id = require_param(params, "workspace_id")
        artifact_id = optional_uuid(params, "artifact_id")
        reasoning_level = params.get("reasoning_level")

        def _call() -> dict[str, Any]:
            from application.evidence_ask_service import compose_evidence_answer

            return compose_evidence_answer(
                auth_context,
                query=query,
                workspace_id=workspace_id,
                artifact_id=artifact_id,
                reasoning_level=reasoning_level,
            )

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
        query = require_alias_param(params, "query", "question")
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
        query_text = require_alias_param(params, "query", "question")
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
                # Issue #2731: additive discovery block; existing keys keep
                # their exact names and shapes.
                "tool_contracts": MEMORY_CONTEXT_TOOL_CONTRACTS,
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

        Issue #2731: ``workspace_id`` without ``scope`` implies
        ``scope='workspace'``; with neither supplied the handler raises a
        ``ParameterError`` naming both accepted spellings.
        """
        scope = alias_param(params, "scope")
        if scope is None:
            if alias_param(params, "workspace_id") is not None:
                # Issue #2731: a caller that names the workspace unambiguously
                # asked for that workspace's projection; infer instead of
                # rejecting a call the handler can resolve without ambiguity.
                scope = "workspace"
            else:
                raise ParameterError(
                    "Required parameter 'scope' is missing or empty (accepted "
                    "values: 'workspace', 'global'; supplying 'workspace_id' "
                    "without 'scope' implies scope='workspace')."
                )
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

    def _handle_derivation_health(
        self, *, params: dict[str, Any], auth_context: AuthContext, api_key: str
    ) -> ToolResult:
        """System-Admin derivation/index health snapshot (#2751)."""
        return self._service_call(lambda: MemoryAdminService().get_derivation_health(auth_context))

    def _handle_retry_derivation(
        self, *, params: dict[str, Any], auth_context: AuthContext, api_key: str
    ) -> ToolResult:
        """System-Admin capability-gated derivation retry (#2751)."""
        return self._service_call(lambda: MemoryAdminService().retry_derivation(auth_context))

    def _handle_reconcile_artifact_index(
        self, *, params: dict[str, Any], auth_context: AuthContext, api_key: str
    ) -> ToolResult:
        """System-Admin bounded artifact-index reconcile trigger (#2751)."""
        from auth_tenancy.admin_gates import is_django_superuser

        if not is_django_superuser(auth_context.user_id):
            return ToolResult(
                success=False,
                error="PERMISSION_DENIED",
                message="Django superuser required",
            )

        dry_run = bool(params.get("dry_run", False))
        max_entities = params.get("max_entities")
        if max_entities is not None:
            try:
                max_entities = int(max_entities)
            except (TypeError, ValueError):
                raise ParameterError("'max_entities' must be an integer.") from None
            if max_entities < 1 or max_entities > 5000:
                raise ParameterError("'max_entities' must be between 1 and 5000.")
        workspace_id = optional_uuid(params, "workspace_id")
        async_mode = bool(params.get("async_mode", True))

        def _call() -> dict[str, Any]:
            from application.artifact_index_reconcile import (
                DEFAULT_MAX_ENTITIES,
                reconcile_artifact_index_task,
                reconcile_index,
            )
            from application.vector_backends import (
                get_vector_backend_plugin,
                resolve_artifact_vector_backend_name,
            )

            backend_name = resolve_artifact_vector_backend_name()
            plugin = get_vector_backend_plugin(backend_name)
            if plugin is None or not plugin.capabilities.indexing_required:
                return {
                    "accepted": False,
                    "status": "unsupported",
                    "reason": "external_index_not_required" if plugin is not None else "unknown_backend",
                    "backend": backend_name,
                    "dry_run": dry_run,
                }

            effective_max = int(max_entities) if max_entities is not None else DEFAULT_MAX_ENTITIES
            if dry_run:
                report = reconcile_index(
                    tenant_id=auth_context.tenant_id,
                    workspace_id=workspace_id,
                    max_entities=effective_max,
                    dry_run=True,
                    actor=f"user:{auth_context.user_id}",
                )
                return {
                    "accepted": True,
                    "status": report.get("status", "dry_run"),
                    "dry_run": True,
                    "backend": backend_name,
                    "report": report,
                }
            if async_mode:
                try:
                    task = reconcile_artifact_index_task.delay(
                        tenant_id=str(auth_context.tenant_id) if auth_context.tenant_id is not None else None,
                        workspace_id=str(workspace_id) if workspace_id is not None else None,
                        max_entities=effective_max,
                    )
                except Exception as exc:  # noqa: BLE001
                    return {
                        "accepted": False,
                        "status": "rejected",
                        "reason": "queue_unavailable",
                        "detail": type(exc).__name__,
                        "backend": backend_name,
                        "dry_run": False,
                    }
                return {
                    "accepted": True,
                    "status": "queued",
                    "task_id": str(getattr(task, "id", "")),
                    "backend": backend_name,
                    "dry_run": False,
                    "max_entities": effective_max,
                }
            report = reconcile_index(
                tenant_id=auth_context.tenant_id,
                workspace_id=workspace_id,
                max_entities=effective_max,
                dry_run=False,
                actor=f"user:{auth_context.user_id}",
            )
            return {
                "accepted": report.get("status") not in {"failed", "locked"},
                "status": report.get("status"),
                "dry_run": False,
                "backend": backend_name,
                "report": report,
            }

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
