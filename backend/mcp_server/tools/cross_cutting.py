"""
COMP-MC-006 CrossCuttingToolGroup — 5 cross-cutting MCP tools.

leaf_id : COMP-MC-006
req_id  : REQ-L2-MC-004 (4 cross-cutting Tools),
          REQ-L2-MC-009 (direct ApplicationService access)

Tools implemented:
  traceability.query          — upstream/downstream TraceLink graph for an artifact
  traceability.suggest_links  — SysEng 2.0 N3 (first stage): rank plausible
                                 link targets for SE-Auditor findings that
                                 name a missing trace link (mock LLM by
                                 default). No pgvector/embedding dependency
                                 (UMSETZUNGSPLAN_SYSENG_2.0.md §3.2).
  traceability.create_link    — generic write tool (fix #121): create a
                                 TraceLink between any two artifacts/entities
                                 via TraceLinkService, the same service
                                 ``architecture.link``/``test.link`` already
                                 wrap. Accepts ``source_artifact_id`` /
                                 ``artifact_id`` as aliases for
                                 ``source_id`` / ``target_id`` so a
                                 ``traceability.suggest_links`` suggestion
                                 (``source_artifact_id`` + a ranked
                                 candidate's ``artifact_id``) can be fed in
                                 directly with only ``link_type`` added.
  artifact.search      — full-text search across all artifact types
  artifact.summary     — on-demand AI summary of one artifact plus its visible
                         trace neighbours (#1792); the MCP twin of
                         ``GET /api/v1/artifacts/<id>/summary/``
  artifact.get_tree    — hierarchical artifact structure rooted at an artifact
  workspace.get_context — workspace status summary for AI agent session start
  workspace.list        — list workspaces (id, name, description) visible to
                           the caller's tenant (issue #362)
  context.change_impact — trace-link + hierarchy walk plus LLM-assisted
                          impact ranking for a proposed change

Interface contracts implemented:
  IF-MC-INT-005  — inbound: execute_tool(tool_name, params, auth_context) -> ToolResult
  IF-MC-EXT-OUT-003 — outbound: ApplicationService (ArtifactService, SearchService,
                                                       TraceLinkService, PresetConfigEngine)

Architecture:
  docs/se/L1/Gesamtsystem/L2/McpServerSystem/
    L2_McpServerSystem_Architecture.md  (COMP-MC-006 CrossCuttingToolGroup)
    L2_McpServerSystem_Requirements.md  (REQ-L2-MC-004)
"""
from __future__ import annotations

import json
import logging
from collections.abc import Mapping
from typing import Any
from uuid import UUID

from application import workspace_context_service
from application.ai_language import system_prompt_text
from application.artifact_summary_service import ArtifactSummaryService
from application.base import ProducerContextRequiredError
from application.change_impact_service import (  # R2S-003: Layer 2 façade only
    ChangeImpactService,
    legacy_decomposition_children,
    legacy_get_anchor,
    legacy_resolve_architecture_neighbors,
    legacy_resolve_mirrored_neighbors,
)

# R3.2: the batch size is the service's constant, so the advertised MCP schema
# and the enforced limit cannot drift apart.
from application.bulk_update_service import MAX_ENTRIES, MAX_TRANSITION_IDS
from application.search_service import SEARCHABLE_ARTIFACT_TYPES
from application.services import (
    ArtifactService,
    NotFoundError,
    PermissionDeniedError,
    SearchService,
    TraceLinkService,
    ValidationError,
)
from application.trace_link_service import MAX_WORKSPACE_LINKS_PAGE_SIZE
from application.traceability_suggest_service import (
    SuggestLinksResponseError,
    TraceabilitySuggestService,
)
from application.user_query_service import service_backed_queries_enabled
from auth_tenancy.context import AuthContext
from mcp_server.protocol_handler import ToolResult
from mcp_server.tools.artifact_lifecycle import (
    ARTIFACT_LIFECYCLE_SCHEMAS,
    ARTIFACT_LIFECYCLE_TOOL_MAP,
    ArtifactLifecycleHandlers,
)
from mcp_server.tools.base import (
    BaseToolGroup,
    ParameterError,
    mcp_audit_handoff,
    optional_uuid,
    require_param,
    require_uuid,
    write_mcp_audit,
)
from traceability.audit import AuditScope

logger = logging.getLogger(__name__)

# SysEng 2.0 N3 (traceability.suggest_links) — mirrors AuditToolGroup's
# ``_VALID_AI_REVIEW_SCOPES`` in mcp_server/tools/audit.py (kept local here
# to avoid a cross-tool-group import).
_VALID_SUGGEST_LINKS_SCOPES = frozenset({"document", "project", "global"})

# REQ-L2-MC-004 (Phase 2, Task 1): default token budgets per ``depth`` value
# for ``workspace.get_context``. Overridable per-workspace via
# ``Workspace.ai_prompts["context_token_budgets"]``. ``None`` = unbounded.
# Applying the budget to the actual response payload is Task 3 — this module
# only exposes the read helper for now.
DEFAULT_CONTEXT_TOKEN_BUDGETS: dict[str, int | None] = {
    "summary": 300,
    "normal": 2000,
    "full": None,
}

_VALID_CONTEXT_DEPTHS = frozenset(DEFAULT_CONTEXT_TOKEN_BUDGETS)

#: Upper bound for the 1-based ``page`` of ``traceability.query_links`` (#1098).
#: Keeps ``(page - 1) * page_size`` far inside Postgres' bigint OFFSET ceiling
#: (2**63 - 1) so an absurd page number is a clean VALIDATION_ERROR instead of
#: an overflowing OFFSET surfacing as INTERNAL_ERROR.
_MAX_TRACEABILITY_LINKS_PAGE = 1_000_000

#: Upper bound for ``workspace.resolve_references``' ``references`` list
#: (issue #17). The natural consumers — a commit-message CI gate, a prompt's
#: ``@REQ-...`` mentions, a small batch of ids — hold a handful of references,
#: and one ``uid__in`` query per entity type is issued per call, so an
#: unbounded list would turn a lookup into a table scan vector. Mirrors the
#: explicit page-size/page bounds the other workspace-scoped read tools
#: enforce (``_MAX_LIMIT = 100`` in SearchService, ``MAX_WORKSPACE_LINKS_-
#: PAGE_SIZE`` for ``traceability.query_links``).
_MAX_RESOLVE_REFERENCES = 50


def _get_context_token_budget(workspace: Any, depth: str) -> int | None:
    """Return the token budget for *depth*, honouring per-workspace overrides.

    REQ-L2-MC-004 (Phase 2): ``workspace.ai_prompts["context_token_budgets"]``
    may override any of the ``DEFAULT_CONTEXT_TOKEN_BUDGETS`` entries. Not yet
    applied to the actual response (Task 3) — this is the read helper only.
    """
    overrides = (getattr(workspace, "ai_prompts", None) or {}).get(
        "context_token_budgets", {}
    )
    return overrides.get(depth, DEFAULT_CONTEXT_TOKEN_BUDGETS[depth])


# REQ-L2-MC-004 (Phase 2, Task 6): entity_type -> tenant-scoped model class,
# used by ``context.change_impact`` both to resolve the anchor entity and to
# bulk-resolve its trace-linked neighbours. Deliberately the same four "core"
# types the rest of this module already understands (see ``_entity_counts``/
# ``_entity_lists``) -- Diagram/Adr/etc. neighbours still surface in the
# result (see ``_resolve_change_impact_candidates``), just without a resolved
# title/outdated flag.
_CHANGE_IMPACT_PROMPT_TEMPLATE = (
    'A change is proposed for an artifact: "{change_description}"\n\n'
    "The following entities are linked to it (via TraceLink or "
    "decomposition). For EACH one, assess whether it is genuinely impacted "
    "by this specific change. Return a JSON array of objects, one per "
    "input entity, each with exactly these keys: 'id' (echo the given id "
    "unchanged), 'likely_affected' (bool), 'rationale' (short string).\n\n"
    "How to read the 'relation' field (trace direction, NOT hierarchy level):\n"
    "- 'upstream' means the neighbour points at the anchor; 'downstream' "
    "means the anchor points at the neighbour.\n"
    "- 'refines' links point from the more detailed child to the coarser "
    "parent, so a refining child appears as 'upstream' of its parent.\n"
    "- 'upstream' does NOT mean 'higher-level' or 'more abstract'. Judge "
    "impact from 'link_type' and 'title', never from 'upstream' alone.\n\n"
    "Linked entities: {candidates_json}"
)


def _complete_change_impact(prompt: str, *, context: dict[str, Any]) -> str:
    """LLM completion for ``context.change_impact`` candidate ranking.

    DECISION (Phase 2, Task 6 -- see task-6-report.md): this is a third,
    deliberately minimal, local copy of the ``_complete()`` pattern already
    duplicated by ``AiDerivationService._complete`` (cached, returns a
    ``(text, cache_key)`` tuple)
    and ``TraceabilitySuggestService._complete`` (uncached, returns a
    ``(raw, provider_name, degraded)`` tuple). Those two had already
    diverged in signature/return shape before this task started, so
    extracting a shared helper now would first require picking (or
    parameterizing) a canonical shape -- a larger, riskier refactor of two
    already-shipped services that is out of scope for this read-only leaf
    tool. Mirrors the simpler, uncached ``TraceabilitySuggestService``
    variant, since each call here carries a caller-supplied
    ``change_description`` that makes prompt-hash caching unlikely to ever
    hit. Never raises: on any provider configuration error it degrades to
    the credential-free mock (REQ-L2-AI-002; default provider is ``mock``).
    """
    from django.conf import settings

    from application.ai_derivation_service import MOCK_FALLBACK_MARKER
    from llm_adapter.providers import (
        LlmNotConfiguredError,
        LlmProviderUnknownError,
        MockLlmProvider,
        get_provider,
    )

    provider_name = getattr(settings, "LLM_PROVIDER", "mock")
    try:
        provider = get_provider()
    except (LlmNotConfiguredError, LlmProviderUnknownError) as error:
        logger.warning(
            "context.change_impact: provider %s unavailable, using mock. %s",
            provider_name,
            error,
        )
        result = MockLlmProvider().complete(
            prompt, purpose="context_change_impact", context=context
        )
        # Fallback output is intentionally not cached/marked so downstream
        # parsing can strip the marker (mirrors AiDerivationService._complete).
        return f"{MOCK_FALLBACK_MARKER}{result}"

    # Issue #2333: the provider must run under the resolved request budget,
    # not its 30 s config default -- a context-graph annotation over a large
    # graph legitimately needs longer.
    from llm_adapter.timeouts import resolve_timeout_seconds

    return provider.complete(
        prompt,
        purpose="context_change_impact",
        context=context,
        timeout=resolve_timeout_seconds("context_change_impact"),
    )


def artifact_summary_rate_limited(auth_context: AuthContext) -> bool:
    """Per-caller cap for the paid ``artifact.summary`` (Issue #1792, S3).

    REST applies ``ArtifactSummaryRateThrottle`` (scope ``artifact_summary``,
    ``60/hour`` by default and never unlimited -- see
    ``rest_api.throttling.ArtifactSummaryRateThrottle``). MCP has no DRF
    throttles inside a tool handler, so this mirrors the same scope and cache
    budget through :func:`admin_ops.rate_limits.resolve_rate`: one config for
    both transports instead of a second number that can drift. Mirrors
    ``mcp_server.tools.quality._assess_rate_limited``, whose tool has the same
    "one call may cost one provider call" shape.

    Returns ``True`` when the caller has spent the budget, so the tool answers
    ``RATE_LIMITED`` without touching the service.
    """
    import time

    from django.core.cache import cache
    from rest_framework.throttling import SimpleRateThrottle

    from admin_ops.rate_limits import resolve_rate

    rate = (
        resolve_rate("artifact_summary", tenant_id=auth_context.tenant_id)
        or "60/hour"
    )
    # ``parse_rate`` reads no instance state; instantiating the throttle would
    # resolve the setting a second time and could diverge from the override.
    num_requests, duration = SimpleRateThrottle.parse_rate(None, rate)
    if not num_requests:
        return False
    ident = auth_context.api_key_id or auth_context.user_id
    key = f"throttle:artifact_summary:mcp:{ident}"
    now = time.time()
    history = [stamp for stamp in cache.get(key, []) if stamp > now - duration]
    if len(history) >= num_requests:
        return True
    history.append(now)
    cache.set(key, history, duration)
    return False


def _int_param(params: dict[str, Any], name: str, default: int) -> int:
    """Parse a declared-integer parameter, naming the field on bad input.

    #1966: ``int(params["limit"])`` used to raise a bare ``ValueError`` for
    ``limit="abc"``; neither the group's except-list nor the central exception
    mapper knows that type, so the client saw ``INTERNAL_ERROR``. The dispatcher
    now validates schemas, but a handler can also be called directly (many unit
    tests do), so keep the typed guard here too. A numeric string stays valid —
    the published schema says "integer", and callers have always sent ``"10"``.
    ``bool`` is rejected: it is an ``int`` subclass in Python but never a valid
    JSON integer.
    """
    raw = params.get(name, default)
    if isinstance(raw, bool) or isinstance(raw, float):
        raise ParameterError(f"Parameter '{name}' must be an integer.")
    if isinstance(raw, int):
        return raw
    if isinstance(raw, str):
        try:
            return int(raw.strip())
        except ValueError:
            raise ParameterError(f"Parameter '{name}' must be an integer.") from None
    raise ParameterError(f"Parameter '{name}' must be an integer.")


def _bulk_entries_param(params: dict[str, Any]) -> list[Any]:
    """Return the raw ``entries`` array of ``artifact.bulk_update``.

    Transport-shape only: a missing, empty or non-list ``entries`` value is a
    ``ParameterError`` (→ ``VALIDATION_ERROR``), the same 400 class REST answers
    for a malformed body. The *content* of each entry is not validated here —
    :class:`application.bulk_update_service.BulkUpdateService` owns every rule
    that needs the database, and the typed services own the field values.
    """
    raw = params.get("entries")
    if isinstance(raw, Mapping):
        # A single object is accepted as a one-entry batch, matching
        # ``test.run_report_results`` (REQ-L2-MC-013) — an agent that already
        # has one row does not have to wrap it.
        return [raw]
    if not isinstance(raw, list) or not raw:
        raise ParameterError("'entries' must be a non-empty array.")
    return raw


def _transition_ids_param(params: dict[str, Any]) -> list[UUID]:
    """Return the parsed ``ids`` array of ``artifact.bulk_transition``.

    Transport-shape only, the same split as :func:`_bulk_entries_param`: a
    missing, empty, oversized or non-UUID list is a ``ParameterError`` (→
    ``VALIDATION_ERROR``), while the batch/business rules (duplicates, two
    workspaces, unknown rows, the graph itself) stay in
    :class:`application.bulk_update_service.BulkUpdateService`.
    """
    raw = params.get("ids")
    if isinstance(raw, (str, bytes)) or not isinstance(raw, list) or not raw:
        raise ParameterError("'ids' must be a non-empty array of artifact UUIDs.")
    if len(raw) > MAX_TRANSITION_IDS:
        raise ParameterError(
            f"'ids' must not contain more than {MAX_TRANSITION_IDS} items "
            f"(got {len(raw)})."
        )
    parsed: list[UUID] = []
    for position, value in enumerate(raw):
        if value is None or (isinstance(value, str) and not str(value).strip()):
            raise ParameterError(f"'ids[{position}]' is required.")
        try:
            parsed.append(UUID(str(value)))
        except (ValueError, AttributeError):
            raise ParameterError(
                f"'ids[{position}]' is not a valid UUID: '{value}'"
            ) from None
    return parsed


def _bulk_entry_from_raw(position: int, raw: Any) -> Any:
    """Build one ``BulkEntry`` from a raw MCP entry, or raise ``ParameterError``.

    Deliberately strict about types: ``expected_version`` must be a genuine
    integer (``bool`` is an ``int`` subclass, and ``"1"`` is a string), because
    a coerced value would silently weaken the optimistic-lock compare the whole
    batch exists for.
    """
    from application.bulk_update_service import BulkEntry

    if not isinstance(raw, Mapping):
        raise ParameterError(f"'entries[{position}]' must be an object.")

    artifact_raw = raw.get("artifact_id")
    if artifact_raw is None or (
        isinstance(artifact_raw, str) and not artifact_raw.strip()
    ):
        raise ParameterError(f"'entries[{position}].artifact_id' is required.")
    try:
        artifact_id = UUID(str(artifact_raw))
    except (ValueError, AttributeError):
        raise ParameterError(
            f"'entries[{position}].artifact_id' is not a valid UUID: "
            f"'{artifact_raw}'"
        ) from None

    expected_version = raw.get("expected_version")
    if (
        not isinstance(expected_version, int)
        or isinstance(expected_version, bool)
        or expected_version < 1
    ):
        raise ParameterError(
            f"'entries[{position}].expected_version' must be an integer >= 1."
        )

    fields = raw.get("fields")
    if not isinstance(fields, Mapping):
        raise ParameterError(f"'entries[{position}].fields' must be an object.")

    return BulkEntry(
        artifact_id=artifact_id,
        expected_version=expected_version,
        fields=dict(fields),
    )


class CrossCuttingToolGroup(ArtifactLifecycleHandlers, BaseToolGroup):
    """COMP-MC-006 — Cross-cutting tool group.

    All tools are read-only except the explicit write tools (traceability
    link creation, the batch writes, the visual groups and the generic
    ``artifact.transition``) — REQ-L2-MC-012: read operations create NO audit
    entry, writes are audited by the owning service and the MCP request entry.
    """

    _TOOL_MAP = {
        "traceability.query": "_handle_traceability_query",
        # issue #1098: workspace-wide TraceLink enumeration (the collection
        # sibling of traceability.query, whose artifact_id requirement made the
        # entity addressable but not discoverable over MCP).
        "traceability.query_links": "_handle_traceability_query_links",
        "traceability.suggest_links": "_handle_traceability_suggest_links",
        # #1197: poll the async suggest-links dispatch.
        "traceability.suggest_links_status": "_handle_traceability_suggest_links_status",
        "traceability.create_link": "_handle_traceability_create_link",
        "traceability.bulk_create_link": "_handle_traceability_bulk_create_link",
        "traceability.delete_link": "_handle_traceability_delete_link",
        "artifact.search": "_handle_artifact_search",
        # Issue #1792 (S3): the on-demand artifact summary, the MCP twin of
        # GET /artifacts/<id>/summary/. Same Layer-2 facade, same payload.
        "artifact.summary": "_handle_artifact_summary",
        "artifact.get_tree": "_handle_artifact_get_tree",
        "allocation.query": "_handle_allocation_query",
        "group.create": "_handle_group_create",
        "group.list": "_handle_group_list",
        "group.members": "_handle_group_members",
        "group.add_member": "_handle_group_add_member",
        "group.remove_member": "_handle_group_remove_member",
        "group.move_member": "_handle_group_move_member",
        "artifact.move": "_handle_artifact_move",
        # R3.2 (document view): the batch write the editable document/table view
        # sends. One transaction, all or nothing — the MCP twin of
        # PATCH /api/v1/artifacts/bulk-update/.
        "artifact.bulk_update": "_handle_artifact_bulk_update",
        # Slice 2 (Tabellenansicht): the bulk workflow transition, the MCP twin
        # of POST /api/v1/artifacts/bulk-transition/.
        "artifact.bulk_transition": "_handle_artifact_bulk_transition",
        "workspace.get_context": "_handle_workspace_get_context",
        "workspace.list": "_handle_workspace_list",
        "workspace.resolve_references": "_handle_workspace_resolve_references",
        "workspace.llm_system_prompt": "_handle_llm_system_prompt",
        "context.test_coverage": "_handle_test_coverage",
        # issue #410: workspace-wide V&V status in one call.
        "traceability.coverage": "_handle_workspace_coverage",
        # issue #410: the VCRM (COMP-TE-004) export.
        "traceability.vcrm": "_handle_vcrm",
        "context.change_impact": "_handle_change_impact",
        "context.query": "_handle_context_query",
        "context.related": "_handle_context_related",
    }

    _TOOL_SCHEMAS = [
        {
            "name": "traceability.query",
            "description": "Return the upstream/downstream TraceLink graph for an artifact.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "artifact_id": {"type": "string", "description": "UUID of the artifact."},
                    "direction": {
                        "type": "string",
                        "enum": ["upstream", "downstream", "both"],
                        "description": "Traversal direction (default 'both').",
                    },
                },
                "required": ["artifact_id"],
            },
        },
        {
            "name": "traceability.query_links",
            "description": (
                "Enumerate the TraceLinks of a whole workspace, in creation "
                "order, page by page (issue #1098). Counterpart to "
                "traceability.query, "
                "which requires an artifact_id and only answers 'what links does "
                "this artifact have' — this answers 'list every link in the "
                "workspace', i.e. the MCP form of "
                "GET /api/v1/tracelinks/?workspace_id=. Read-only. Returns real "
                "stored Artifact ids as strings (id, source_id, target_id, "
                "link_type, version, created_at, ...), so a source_id/target_id "
                "can be fed straight back into traceability.query."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "workspace_id": {
                        "type": "string",
                        "description": "UUID of the workspace whose links to list.",
                    },
                    "link_type": {
                        "type": "string",
                        "description": (
                            "Optional TraceLink type filter (e.g. 'verifies'). "
                            "Omit to list every link type. Not an enum: the "
                            "catalog is tenant-/workspace-configurable; call "
                            "link_type.list to discover the valid keys."
                        ),
                    },
                    "page": {
                        "type": "integer",
                        "description": "Page number, 1-based (default 1).",
                    },
                    "page_size": {
                        "type": "integer",
                        "description": "Rows per page, 1..500 (default 25).",
                    },
                },
                "required": ["workspace_id"],
            },
        },
        {
            "name": "traceability.suggest_links",
            "description": (
                "SysEng 2.0 N3 (first stage): run the SE-Auditor for a "
                "workspace, filter findings that name a missing trace link "
                "(TRACE-P1/-P1b/-P2), rank each finding's deterministic "
                "candidate pool via the LLM adapter (mock by default), and "
                "PERSIST the top-ranked candidate as an open 'trace_link' "
                "suggestion (a real, still-unconfirmed M2 proposal TraceLink) "
                "plus a durable inbox receipt a human accepts via "
                "suggestion.accept. One run leaves exactly one open suggestion "
                "per distinct edge; a repeated run dedups on the link edge. "
                "Production is agent/API-key only — a human trigger fails "
                "closed. No pgvector/embedding search is performed. The "
                "synchronous run takes ~94.5 s on a large workspace: pass "
                "'async'=true to dispatch it to a Celery worker and get a "
                "'task_id' instead (poll it via "
                "'traceability.suggest_links_status')."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "workspace_id": {
                        "type": "string",
                        "description": "UUID of the target workspace.",
                    },
                    "scope": {
                        "type": "string",
                        "description": "Optional baseline scope (document|project|global).",
                    },
                    "scope_artifact_id": {
                        "type": "string",
                        "description": "Required when scope=document (subtree root).",
                    },
                    "async": {
                        "type": "boolean",
                        "description": (
                            "Dispatch the run to a Celery worker and return "
                            "'{task_id: str}' immediately (mirrors "
                            "requirement_bundle.export's async branch) rather "
                            "than blocking on the ~95 s synchronous run. Poll "
                            "the task via 'traceability.suggest_links_status'."
                        ),
                    },
                },
                "required": ["workspace_id"],
            },
        },
        {
            "name": "traceability.suggest_links_status",
            "description": (
                "Poll the status of a task_id returned by "
                "traceability.suggest_links with 'async'=true. Read-only. "
                "Response shape: {'task_id': str, 'status': str, 'result': "
                "dict|null, 'error': str|null}. 'status' is one of exactly: "
                "'pending' (queued, not started), 'running' (worker started), "
                "'done' (finished — 'result' carries the same suggestion "
                "payload the synchronous call returns), 'failed' (worker "
                "raised — read 'error'), 'not_found' (unknown, expired, or "
                "another tenant's task_id). A task_id dispatched by a "
                "different tenant is deliberately indistinguishable from an "
                "unknown one — both report status='not_found'. Polling never "
                "re-runs the computation or creates a second job."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "task_id": {
                        "type": "string",
                        "description": (
                            "task_id returned by traceability.suggest_links "
                            "'async'=true. Poll until 'status' leaves "
                            "'pending'/'running'."
                        ),
                    },
                },
                "required": ["task_id"],
            },
        },
        {
            "name": "traceability.create_link",
            "description": (
                "Create a TraceLink between two artifacts/entities (write, "
                "audited). Generic counterpart to architecture.link/"
                "test.link for Need->Requirement, Requirement->Requirement "
                "and any other core-entity pair (fix #121). Compatible with "
                "traceability.suggest_links output: pass a suggestion's "
                "'source_artifact_id' as 'source_id' and a ranked "
                "candidate's 'artifact_id' as 'target_id' (both accepted "
                "as aliases) to accept that suggestion."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "source_id": {
                        "type": "string",
                        "description": "UUID of the link source (alias: source_artifact_id).",
                    },
                    "source_artifact_id": {
                        "type": "string",
                        "description": "Alias for 'source_id' (matches suggest_links output).",
                    },
                    "target_id": {
                        "type": "string",
                        "description": "UUID of the link target (alias: artifact_id).",
                    },
                    "artifact_id": {
                        "type": "string",
                        "description": (
                            "Alias for 'target_id' (matches a suggest_links "
                            "ranked candidate's 'artifact_id')."
                        ),
                    },
                    "link_type": {
                        "type": "string",
                        # Deliberately NOT an enum (spec section 4.1): the
                        # catalog is tenant- and workspace-configurable, so a
                        # published enum would make the tools/list manifest
                        # tenant-specific and break the "manifest built once"
                        # model. Validation happens server-side against the
                        # resolved catalog and the error lists the valid
                        # values; call link_type.list to discover them.
                        "description": (
                            "TraceLink type key. Call link_type.list for the "
                            "values this workspace accepts and their allowed "
                            "source/target artifact types."
                        ),
                    },
                },
                "required": ["link_type"],
            },
        },
        {
            "name": "traceability.bulk_create_link",
            "description": (
                "Allocate several requirements to architecture elements in one "
                "all-or-nothing call (write, audited). Body: items[] of "
                "{requirement_id, element_id}. One failure rolls the whole "
                "batch back; nothing is written. The MCP twin of "
                "POST /api/v1/trace-links/bulk/."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "workspace_id": {
                        "type": "string",
                        "description": (
                            "Required. UUID of the workspace every item must "
                            "belong to; a cross-workspace item is refused."
                        ),
                    },
                    "items": {
                        "type": "array",
                        "minItems": 1,
                        "items": {
                            "type": "object",
                            "properties": {
                                "requirement_id": {"type": "string"},
                                "element_id": {"type": "string"},
                            },
                            "required": ["requirement_id", "element_id"],
                        },
                        "description": "The allocations to create.",
                    },
                },
                "required": ["workspace_id", "items"],
            },
        },
        {
            "name": "traceability.delete_link",
            "description": (
                "Delete one TraceLink by id (write, audited). A link carrying "
                "inline anchors refuses with CONFLICT ANCHORS_PRESENT and the "
                "anchor count in details until the caller repeats the call "
                "with the exact confirm_anchor_count. An AI agent may not "
                "delete a proposed link (PERMISSION_DENIED) — a human has to "
                "confirm or discard it."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "id": {
                        "type": "string",
                        "description": "UUID of the TraceLink to delete.",
                    },
                    "confirm_anchor_count": {
                        "type": "integer",
                        "minimum": 0,
                        "description": (
                            "Exact number of inline anchors the caller accepts "
                            "removing with the link (from the ANCHORS_PRESENT "
                            "refusal)."
                        ),
                    },
                },
                "required": ["id"],
            },
        },
        {
            "name": "artifact.search",
            "description": (
                "Search across all artifact types. Each hit's "
                "relevance_score is an ABSOLUTE relevance in [0, 1] — a real "
                "similarity, not a rank position (issue #2260) — built from "
                "up to three passes: (1) where an embedding exists, an "
                "embedding/cosine semantic pass (the clamped cosine "
                "similarity); (2) a lexical pass that scores a "
                "case-insensitive exact/substring match of the query against "
                "an artifact's title, uid or ID (exact title > exact uid/ID > "
                "title prefix > title substring > ID substring); and (3) a "
                "full-text pass over a PostgreSQL tsvector (ts_rank). A hit "
                "matched by several passes carries the strongest of them. "
                "Reciprocal Rank Fusion still decides the ORDER of the "
                "hybrid result internally, but is never exposed as the score. "
                "similarity_raw additionally publishes the raw cosine "
                "similarity ([-1, 1], unclamped) when the semantic leg scored "
                "the hit, so clients can calibrate their own threshold; it is "
                "null for lexical/full-text-only hits and pins. By default a "
                "semantic relevance floor (SEARCH_DEFAULT_MIN_SCORE, built-in "
                "0.35) is applied so a nonsense query returns an honest empty "
                "list, and outdated (soft-deleted) artifacts are excluded; "
                "pass min_score=0 to disable the floor. total_count counts "
                "only the hits that survive the floor, and pagination is "
                "applied after the filter. Each hit carries the projected "
                "workflow status and an outdated flag; pass "
                "include_outdated=true to also return outdated artifacts."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": (
                            "Search query string. Substring matching on "
                            "title/uid/ID needs at least 2 characters."
                        ),
                    },
                    "workspace_id": {"type": "string", "description": "Optional workspace UUID filter."},
                    "type_filter": {
                        "type": "array",
                        "items": {
                            "type": "string",
                            "enum": sorted(SEARCHABLE_ARTIFACT_TYPES),
                        },
                        "description": (
                            "Optional list of artifact types to include. "
                            "Defaults to all searchable types. MainGoal is "
                            "not searchable (no title, aggregated content)."
                        ),
                    },
                    "mode": {
                        "type": "string",
                        "enum": ["hybrid", "keyword", "vector"],
                        "description": (
                            "Search mode: hybrid (default), keyword (full-text "
                            "+ lexical, no embedding call) or vector (semantic "
                            "only). An unknown value is a VALIDATION_ERROR."
                        ),
                    },
                    "page": {"type": "integer", "description": "Page number (default 1)."},
                    "limit": {"type": "integer", "description": "Page size (default 20)."},
                    "min_score": {
                        "type": "number",
                        "minimum": 0,
                        "maximum": 1,
                        "description": (
                            "Optional relevance floor in [0, 1]. Omitted "
                            "applies the server's semantic floor "
                            "(SEARCH_DEFAULT_MIN_SCORE, built-in 0.35) so a "
                            "nonsense query returns an empty list; pass 0 to "
                            "disable filtering. When > 0, hits whose "
                            "relevance_score is below this value are dropped "
                            "before pagination, and total_count counts only "
                            "the surviving hits. relevance_score is an "
                            "absolute similarity (issue #2260)."
                        ),
                    },
                    "include_summary": {
                        "type": "boolean",
                        "description": (
                            "Default false. When true, the response gains "
                            "ai_summary (string or null) and summary_degraded "
                            "(bool). Triggers one LLM call per request; a "
                            "provider failure degrades instead of failing."
                        ),
                    },
                    "include_outdated": {
                        "type": "boolean",
                        "description": (
                            "Default false. Outdated (soft-deleted) artifacts "
                            "are excluded from results and total_count. Set "
                            "true to include them; such hits carry "
                            'status="outdated" and outdated=true.'
                        ),
                    },
                },
                "required": ["query"],
            },
        },
        {
            "name": "artifact.summary",
            "description": (
                "Return a short AI summary of ONE artifact and the trace "
                "neighbours the caller may read (issue #1792). Read-only, and "
                "the MCP twin of GET /api/v1/artifacts/<artifact_id>/summary/: "
                "identical payload, including the degradation fields. A "
                "switched-off feature, an unavailable provider or an exhausted "
                "budget is NOT an error -- it returns degraded=true with one of "
                "'budget_exhausted', 'provider_unavailable', 'stale' or "
                "'disabled' in degraded_reason. Costs at most one LLM call and "
                "none on a cache hit; the shared 'artifact_summary' rate scope "
                "applies to both transports. Nothing is persisted."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "artifact_id": {
                        "type": "string",
                        "description": "UUID of the backing Artifact to summarise.",
                    },
                    "refresh": {
                        "type": "boolean",
                        "description": (
                            "Regenerate instead of serving the answer cached for "
                            "the same content (default false). Must be a real "
                            "JSON boolean -- the string \"false\" is rejected."
                        ),
                    },
                    "depth": {
                        "type": "integer",
                        "description": (
                            "Trace hops to include: 1 (default) or 2. Values "
                            "outside 1..2 are clamped, not rejected."
                        ),
                    },
                },
                "required": ["artifact_id"],
            },
        },
        {
            "name": "artifact.get_tree",
            "description": "Return the hierarchical artifact structure rooted at an artifact.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "root_id": {"type": "string", "description": "UUID of the root artifact."},
                    "workspace_id": {"type": "string", "description": "UUID of the workspace."},
                },
                "required": ["root_id", "workspace_id"],
            },
        },
        {
            "name": "artifact.move",
            "description": (
                "Reparent and/or reorder a Requirement or ArchitectureElement "
                "(write, audited). ``after_id`` omitted appends at the end, "
                "``null`` inserts first. Only these two artifact types "
                "participate in ordered trees."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "artifact_id": {
                        "type": "string",
                        "description": "UUID of the backing Artifact.",
                    },
                    "parent_id": {
                        "type": ["string", "null"],
                        "description": "New parent Artifact UUID, or null for a root.",
                    },
                    "after_id": {
                        "type": ["string", "null"],
                        "description": (
                            "Insert behind this sibling UUID; omit to append, "
                            "null to insert first."
                        ),
                    },
                },
                "required": ["artifact_id"],
            },
        },
        {
            "name": "artifact.bulk_update",
            "description": (
                "Write several artifacts in ONE transaction (write, audited). "
                "Body {workspace_id, entries: [{artifact_id, expected_version, "
                "fields}]}, 1..100 entries. All or nothing: the first refused "
                "entry rolls every entry back and answers CONFLICT with "
                "errors[] carrying index, artifact_id, code, message and — where "
                "the refusal names one — the offending field. Codes are the REST "
                "ones (CONFLICT, FIELD_FROZEN, WORKFLOW_FROZEN, NOT_FOUND, "
                "WORKSPACE_MISMATCH, UNSUPPORTED_ARTIFACT_TYPE, UNKNOWN_FIELD, "
                "PERMISSION_DENIED, VALIDATION_ERROR). Writable types: Document, "
                "Requirement — the field names each type accepts are its own "
                "update contract. MCP twin of PATCH "
                "/api/v1/artifacts/bulk-update/; returns {updated: "
                "[{artifact_id, version}], errors: []}."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "workspace_id": {
                        "type": "string",
                        "description": (
                            "UUID of the workspace every entry must belong to; an "
                            "artifact of another workspace is refused with "
                            "WORKSPACE_MISMATCH."
                        ),
                    },
                    "entries": {
                        "type": "array",
                        "minItems": 1,
                        "maxItems": MAX_ENTRIES,
                        "description": (
                            "The writes, applied in order. Nothing is written "
                            "unless every entry succeeds."
                        ),
                        "items": {
                            "type": "object",
                            "properties": {
                                "artifact_id": {
                                    "type": "string",
                                    "description": "UUID of the backing Artifact.",
                                },
                                "expected_version": {
                                    "type": "integer",
                                    "minimum": 1,
                                    "description": (
                                        "Caller's last-seen version of the row. A "
                                        "stale value fails this entry with "
                                        "CONFLICT and rolls the batch back."
                                    ),
                                },
                                "fields": {
                                    "type": "object",
                                    "description": (
                                        "Fields to write, e.g. {\"title\": …, "
                                        "\"body\": …}. Names are checked per "
                                        "artifact type; values are validated by "
                                        "that type's own service."
                                    ),
                                },
                            },
                            "required": ["artifact_id", "expected_version", "fields"],
                        },
                    },
                },
                "required": ["workspace_id", "entries"],
            },
        },
        {
            "name": "artifact.bulk_transition",
            "description": (
                "Move several artifacts into ONE workflow state (write, audited). "
                "Body {item_type, ids: [artifact_id], to_state, change_reason}, "
                f"1..{MAX_TRANSITION_IDS} ids. Every id runs through the "
                "workspace's own workflow graph, so the usual per-item gates "
                "apply (allowed roles, change-reason policy, signature gates) — "
                "no status column is ever written directly. PARTIAL SUCCESS is "
                "the contract: rows the graph refuses are listed in failed[] "
                "(index, artifact_id, code, message) and the others still move. "
                "Codes: VALIDATION_ERROR, NOT_FOUND, FORBIDDEN, CONFLICT. The "
                "workspace is derived from the ids (no workspace_id parameter) "
                "and the caller needs a write role there. MCP twin of POST "
                "/api/v1/artifacts/bulk-transition/; returns {transitioned: "
                "[{artifact_id, state}], failed: []}."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "item_type": {
                        "type": "string",
                        "description": (
                            "Artifact type every id must have, e.g. "
                            "\"Requirement\"; the value the table row reports as "
                            "artifact_type."
                        ),
                    },
                    "ids": {
                        "type": "array",
                        "minItems": 1,
                        "maxItems": MAX_TRANSITION_IDS,
                        "items": {
                            "type": "string",
                            "description": "UUID of the backing Artifact.",
                        },
                        "description": (
                            "The rows to move. Missing ids are reported per row "
                            "as NOT_FOUND; ids of two workspaces reject the whole "
                            "request."
                        ),
                    },
                    "to_state": {
                        "type": "string",
                        "description": (
                            "Target state name as declared in the workspace's "
                            "workflow graph."
                        ),
                    },
                    "change_reason": {
                        "type": "string",
                        "minLength": 1,
                        "description": (
                            "Reason recorded on every transition; required."
                        ),
                    },
                },
                "required": ["item_type", "ids", "to_state", "change_reason"],
            },
        },
        {
            "name": "allocation.query",
            "description": (
                "Flat requirement/allocation rows for one workspace (read-only). "
                "Filters: requirement, element, allocated, tier, level, intent."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "workspace_id": {"type": "string"},
                    "requirement": {"type": "string"},
                    "element": {"type": "string"},
                    "allocated": {"type": "boolean"},
                    "tier": {"type": "string"},
                    "level": {"type": "integer"},
                    "intent": {"type": "string"},
                    "page_size": {"type": "integer"},
                    "offset": {"type": "integer"},
                },
                "required": ["workspace_id"],
            },
        },
        {
            "name": "group.create",
            "description": "Create a visual requirement group (write, audited).",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "workspace_id": {"type": "string"},
                    "title": {"type": "string"},
                    "description": {"type": "string"},
                },
                "required": ["workspace_id", "title"],
            },
        },
        {
            "name": "group.list",
            "description": "List the visual groups of a workspace (read-only).",
            "inputSchema": {
                "type": "object",
                "properties": {"workspace_id": {"type": "string"}},
                "required": ["workspace_id"],
            },
        },
        {
            "name": "group.members",
            "description": "List the ordered members of a group (read-only).",
            "inputSchema": {
                "type": "object",
                "properties": {"group_id": {"type": "string"}},
                "required": ["group_id"],
            },
        },
        {
            "name": "group.add_member",
            "description": "Add a requirement to a group, optionally behind after_id (write, audited).",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "group_id": {"type": "string"},
                    "requirement_id": {"type": "string"},
                    "after_id": {"type": "string"},
                },
                "required": ["group_id", "requirement_id"],
            },
        },
        {
            "name": "group.remove_member",
            "description": "Remove a requirement from a group (write, audited).",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "group_id": {"type": "string"},
                    "requirement_id": {"type": "string"},
                },
                "required": ["group_id", "requirement_id"],
            },
        },
        {
            "name": "group.move_member",
            "description": "Reorder a member inside its group (write, audited).",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "group_id": {"type": "string"},
                    "requirement_id": {"type": "string"},
                    "after_id": {"type": "string"},
                },
                "required": ["group_id", "requirement_id"],
            },
        },
        {
            "name": "workspace.get_context",
            "description": (
                "Return a workspace status summary for agent orientation. "
                "Response: result.workspace_context = {tenant_id, user_id, "
                "active_roles (roles resolved for the calling API key), "
                "workspace_id}. If workspace_id is given, additionally: "
                "preset (active rigor preset name), preset_features (dict of "
                "enabled feature flags for the preset), change_reason_policy, "
                "terminology (dev_mode/se_mode label profile), and "
                "open_requirements_count (Requirements with status != "
                "'approved' in the workspace). ``depth`` (summary|normal|full, "
                "default summary) also adds entity counts: requirements, "
                "architecture, tests, risks. ``include_outdated`` (default "
                "false) includes outdated items in those counts. ``role`` is "
                "an optional label echoed back for prompt-shaping by the "
                "caller — it never filters the returned data."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "workspace_id": {
                        "type": "string",
                        "description": "Optional UUID of the workspace to summarise.",
                    },
                    "depth": {
                        "type": "string",
                        "enum": ["summary", "normal", "full"],
                        "description": "Response depth (default 'summary').",
                    },
                    "include_outdated": {
                        "type": "boolean",
                        "description": "Include outdated items in entity counts (default false).",
                    },
                    "role": {
                        "type": "string",
                        "description": "Optional caller role label (documentation only, never filters data).",
                    },
                },
            },
        },
        {
            "name": "workspace.list",
            "description": (
                "List the workspaces visible to the caller's tenant. "
                "Response: result.workspaces = [{id, name, description}], "
                "result.count. Tenant-scoped (issue #362). Closed workspaces "
                "(is_active=false) are excluded unless include_inactive=true. "
                "For a workspace-scoped API key: only the workspaces the key "
                "is issued for and its owner holds a role in."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "include_inactive": {
                        "type": "boolean",
                        "description": "Include closed/inactive workspaces (default false).",
                    },
                },
            },
        },
        {
            "name": "workspace.resolve_references",
            "description": (
                "Resolve a batch of human-readable artifact references — "
                "local uids like 'REQ-L1-007', 'NEED-003', 'ARCH-001' — to "
                "their entities within one workspace (issue #17). Built for "
                "coding agents and CI gates that work with ids from commit "
                "messages, specs and prompts instead of UUIDs: loading the "
                "full context of every REQ a commit names is one call. "
                "Response: result.resolved = {reference: {id, artifact_type, "
                "title, description, status}} — one entry per reference that "
                "matched, keyed by the reference as given — and "
                "result.not_found = [reference, ...] for the rest. Unknown, "
                "malformed, foreign-workspace and foreign-tenant references "
                "are all reported as not_found (they are never a 500 and "
                "never leak existence). Matching is on the entity's local "
                "uid within the given workspace only; a same-named id in "
                "another workspace is not resolvable. At most 50 references "
                "per call. Read-only."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "workspace_id": {
                        "type": "string",
                        "description": "UUID of the workspace to resolve in.",
                    },
                    "references": {
                        "type": "array",
                        "items": {"type": "string"},
                        "maxItems": _MAX_RESOLVE_REFERENCES,
                        "description": (
                            "Local artifact ids to resolve, e.g. "
                            "['REQ-L1-007', 'NEED-003', 'ARCH-001']. At most "
                            f"{_MAX_RESOLVE_REFERENCES} entries per call. "
                            "Matching is exact (case-sensitive) against the "
                            "workspace's uid column."
                        ),
                    },
                },
                "required": ["workspace_id", "references"],
            },
        },
        {
            "name": "workspace.llm_system_prompt",
            "description": (
                "Render a natural-language system prompt for AI-agent session "
                "start, built from the same entity data as "
                "``workspace.get_context`` (active requirements, architecture "
                "elements, test coverage). Response: result.system_prompt "
                "(str). Read-only — does not persist or mutate anything. "
                "``role`` is echoed as a text label only (\"Du bist als "
                "{role} unterwegs\") and never filters the underlying data."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "workspace_id": {
                        "type": "string",
                        "description": "UUID of the workspace to summarise.",
                    },
                    "role": {
                        "type": "string",
                        "description": "Optional caller role label (documentation only, never filters data).",
                    },
                    "include_outdated": {
                        "type": "boolean",
                        "description": "Include outdated items in the underlying entity data (default false).",
                    },
                },
                "required": ["workspace_id"],
            },
        },
        {
            "name": "context.test_coverage",
            "description": (
                "Return the TestCases verifying a single Requirement, plus "
                "coverage gaps, for AI-agent context building. Response: "
                "result.test_cases (list of {id, result}) and result.gaps "
                "(list — the Requirement's own id when it has no verifying "
                "TestCase, else empty). ``include_outdated`` (default false) "
                "includes outdated Requirements/TestCases in the lookup."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "requirement_id": {
                        "type": "string",
                        "description": "UUID of the Requirement to look up coverage for.",
                    },
                    "include_outdated": {
                        "type": "boolean",
                        "description": "Include outdated Requirements/TestCases (default false).",
                    },
                },
                "required": ["requirement_id"],
            },
        },
        {
            "name": "traceability.coverage",
            "description": (
                "Workspace-wide coverage summary (issue #410). ``kind`` selects "
                "the report: 'verification' (default) is the "
                "Requirement-to-TestCase coverage — total / covered / uncovered "
                "counts and the covered percentage for every Requirement in the "
                "workspace, with optional ``artifact_type`` / ``link_type`` "
                "filters and ``include_outdated``. Response: "
                "result.total/result.covered/result.uncovered/"
                "result.percentage. 'validation' (#878) is the StakeholderNeed "
                "counterpart: a need counts as validated when at least one "
                "incoming 'validates' link comes from a live TestCase that "
                "counts as evidence. Response: result.kind='validation' plus "
                "total/covered/percentage/uncovered_need_ids. Answers 'what is "
                "the V&V status of this workspace?' in one call, unlike "
                "``context.test_coverage`` which covers a single Requirement."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "workspace_id": {
                        "type": "string",
                        "description": "UUID of the workspace to compute coverage for.",
                    },
                    "kind": {
                        "type": "string",
                        "enum": ["verification", "validation"],
                        "description": (
                            "Which coverage report to compute: 'verification' "
                            "(default, Requirements via 'verifies') or "
                            "'validation' (#878, StakeholderNeeds via "
                            "'validates'). An unknown value is rejected."
                        ),
                    },
                    "artifact_type": {
                        "type": "string",
                        "description": "Optional artifact type filter (e.g. 'Requirement').",
                    },
                    "link_type": {
                        "type": "string",
                        "description": "Optional link type filter (default 'verifies').",
                    },
                    "include_outdated": {
                        "type": "boolean",
                        "description": "Include outdated Requirements/TestCases (default false).",
                    },
                },
                "required": ["workspace_id"],
            },
        },
        {
            "name": "traceability.vcrm",
            "description": (
                "Export the Verification Cross Reference Matrix (VCRM, "
                "COMP-TE-004, issue #410) for a workspace: requirement x "
                "component x test_case x result x verification_method. "
                "``format=\"json\"`` (default) "
                "returns result.rows/result.row_count; every row additionally "
                "carries ``verification_method`` (the requirement's method, "
                "e.g. Test/Review/Analysis; empty string when unset). "
                "``format=\"csv\"`` "
                "returns result.csv (the mandatory CSV export) plus row_count; "
                "it appends ``verification_method`` as the last column. "
                "``include_outdated`` (default false) excludes outdated "
                "Requirements/TestCases for parity with "
                "``traceability.coverage``; set it to true for the explicit "
                "audit/compliance mode with the legacy all-rows behavior. "
                "VCRM rows carry no ``outdated`` marker (the CSV positional "
                "contract #878 must not break), so filtering is the only way "
                "to handle outdated entries."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "workspace_id": {
                        "type": "string",
                        "description": "UUID of the workspace to export.",
                    },
                    "format": {
                        "type": "string",
                        "description": "Output format: 'json' (default) or 'csv'.",
                    },
                    "include_outdated": {
                        "type": "boolean",
                        "description": (
                            "Include outdated Requirements/TestCases "
                            "(default false; true = legacy all-rows "
                            "audit/compliance mode)."
                        ),
                    },
                },
                "required": ["workspace_id"],
            },
        },
        {
            "name": "context.change_impact",
            "description": (
                "Return entities potentially affected by a proposed change "
                "to a single Requirement/ArchitectureElement/TestCase/"
                "StakeholderNeed, for AI-agent context building. Gathers "
                "upstream+downstream TraceLink neighbours plus (for an "
                "ArchitectureElement anchor) direct decomposition children, "
                "then asks the LLM adapter (mock by default) to annotate "
                "each with a rough affected/rationale verdict against "
                "``change_description``. Response: result.affected_entities "
                "(list of {id, entity_type, title, link_type, relation, "
                "likely_affected, rationale}) and result.change_description "
                "(echoed back). ``include_outdated`` (default false) "
                "excludes outdated neighbours. Read-only/advisory -- "
                "nothing is persisted. "
                "ID SEMANTICS (#1362c): ``entity_id`` is the ENTITY's own id "
                "(e.g. the Requirement row id returned as ``id`` by "
                "requirement.get), NOT the backing artifact id — unlike "
                "context.query/context.related, which take an artifact_id. "
                "``entity_type`` values are PascalCase and case-sensitive "
                "(lowercase values are rejected with VALIDATION_ERROR)."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "entity_id": {
                        "type": "string",
                        "description": (
                            "UUID of the entity being changed — the entity's "
                            "own id (e.g. requirement.get's ``id``), not its "
                            "backing artifact_id."
                        ),
                    },
                    "entity_type": {
                        "type": "string",
                        "enum": [
                            "Requirement",
                            "ArchitectureElement",
                            "TestCase",
                            "StakeholderNeed",
                        ],
                        "description": (
                            "Type of the entity being changed. PascalCase and "
                            "case-sensitive — 'requirement' is rejected."
                        ),
                    },
                    "change_description": {
                        "type": "string",
                        "description": "Natural-language description of the proposed change.",
                    },
                    "include_outdated": {
                        "type": "boolean",
                        "description": "Include outdated neighbours (default false).",
                    },
                },
                "required": ["entity_id", "entity_type"],
            },
        },
        {
            "name": "context.query",
            "description": (
                "Returns context for a single artifact -- for workspace-level "
                "orientation, use workspace.get_context instead. Combines "
                "hard TraceLink edges (upstream/downstream, via the same "
                "traversal traceability.query uses) with soft, "
                "machine-derived semantic edges from the Workspace Context "
                "Graph (Issue #377) -- hard and soft edges are always kept "
                "in separate response fields, never merged. "
                "``stale: true`` means the semantic portion is known-"
                "incomplete (workspace has the feature off, unconfigured, "
                "or its last background refresh failed). "
                "ID SEMANTICS (#1362c): ``artifact_id`` is the BACKING "
                "Artifact's UUID — NOT the entity's own id. Entity read "
                "tools return both (e.g. requirement.get's ``id`` is the "
                "entity id, its ``artifact_id`` is the value this tool "
                "wants); passing the entity id answers 'Artifact <uuid> not "
                "found' although the entity exists."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "artifact_id": {
                        "type": "string",
                        "description": (
                            "UUID of the backing Artifact — take the "
                            "``artifact_id`` field from an entity read tool "
                            "(requirement.get etc.), not the entity's ``id``."
                        ),
                    },
                    "depth": {
                        "type": "integer",
                        "description": "Hard-edge traversal depth, 1-20 (default 2).",
                    },
                    "include": {
                        "type": "array",
                        "items": {
                            "type": "string",
                            "enum": ["upstream", "downstream", "semantic", "risks", "issues"],
                        },
                        "description": "Which sections to compute (default: all).",
                    },
                    "max_nodes": {
                        "type": "integer",
                        "description": "Hard cap per section (default 50, max 200).",
                    },
                },
                "required": ["artifact_id"],
            },
        },
        {
            "name": "context.related",
            "description": (
                "Returns semantically related artifacts for a single "
                "artifact from the Workspace Context Graph (Issue #377) -- "
                "soft, machine-derived edges only, never TraceLinks. For "
                "workspace-level orientation, use workspace.get_context "
                "instead. "
                "ID SEMANTICS (#1362c): ``artifact_id`` is the BACKING "
                "Artifact's UUID — NOT the entity's own id (same contract "
                "as context.query; entity read tools return both)."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "artifact_id": {
                        "type": "string",
                        "description": (
                            "UUID of the backing Artifact — take the "
                            "``artifact_id`` field from an entity read tool "
                            "(requirement.get etc.), not the entity's ``id``."
                        ),
                    },
                    "edge_kinds": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Optional edge_kind filter (e.g. ['shares-term']).",
                    },
                    "min_confidence": {
                        "type": "number",
                        "description": "Minimum confidence 0..1 (default 0.5).",
                    },
                    "scope": {
                        "type": "string",
                        "enum": ["workspace"],
                        "description": (
                            "Only 'workspace' is valid in v1 -- 'tenant' scope is "
                            "explicitly rejected (Folge-Issue D), not silently narrowed."
                        ),
                    },
                    "limit": {
                        "type": "integer",
                        "description": "Max results, default 10, max 50.",
                    },
                },
                "required": ["artifact_id"],
            },
        },
    ]

    # Issue #2233: generic artifact lifecycle tools (transitions read +
    # single transition write, history, versions, diff) for every
    # workflow-backed artifact type. Declared in
    # ``mcp_server.tools.artifact_lifecycle`` and merged here because the
    # ``artifact.`` prefix is owned by this group.
    _TOOL_MAP = {**_TOOL_MAP, **ARTIFACT_LIFECYCLE_TOOL_MAP}
    _TOOL_SCHEMAS = [*_TOOL_SCHEMAS, *ARTIFACT_LIFECYCLE_SCHEMAS]

    def __init__(
        self,
        artifact_service: ArtifactService | None = None,
        search_service: SearchService | None = None,
        trace_service: TraceLinkService | None = None,
        trace_suggest_service: TraceabilitySuggestService | None = None,
        summary_service: ArtifactSummaryService | None = None,
    ) -> None:
        self._artifact_service = artifact_service or ArtifactService()
        self._search_service = search_service or SearchService()
        self._trace_service = trace_service or TraceLinkService()
        self._trace_suggest_service = trace_suggest_service or TraceabilitySuggestService()
        self._summary_service = summary_service or ArtifactSummaryService()
        self._change_impact = ChangeImpactService()

    # ------------------------------------------------------------------
    # traceability.query
    # ------------------------------------------------------------------

    def _handle_traceability_query(
        self, *, params: dict[str, Any], auth_context: AuthContext, api_key: str
    ) -> ToolResult:
        """traceability.query — return upstream/downstream TraceLink graph.

        REQ-L2-MC-004: returns upstream/downstream graph with link-type annotation.

        Fix #264 (Befund B): ``artifact_id`` used to be handed to the
        TraceabilityEngine verbatim. Links are stored between *Artifact* ids,
        while every other tool (including ``traceability.create_link``)
        accepts and returns the user-facing business-entity id — a Requirement
        or TestCase primary key. Querying with the same id that had just been
        linked therefore matched nothing and returned ``count: 0``, making a
        successfully persisted link look lost. The id is now resolved through
        the same service seam ``create_link`` uses, and the response reports
        the real TraceLink rows (own ``id`` plus both endpoints) instead of
        NeighborResult projections, whose missing attributes previously left
        ``id``/``source_id``/``target_id`` silently ``None``.

        An ``artifact_id`` that resolves to no entity now returns NOT_FOUND
        rather than an empty link list, so a typo is no longer indistinguishable
        from an artifact that genuinely has no links.
        """
        artifact_id = require_uuid(params, "artifact_id")
        direction: str = params.get("direction", "both")

        if direction not in ("upstream", "downstream", "both"):
            return ToolResult.error(
                "VALIDATION_ERROR",
                "Parameter 'direction' must be 'upstream', 'downstream', or 'both'.",
            )

        try:
            resolved_id = self._trace_service.resolve_entity_to_artifact_id(
                artifact_id, ctx=auth_context
            )
        except NotFoundError as exc:
            return ToolResult.error("NOT_FOUND", str(exc))

        try:
            links: list[dict[str, Any]] = []

            directions_to_query = (
                ("upstream", "downstream") if direction == "both" else (direction,)
            )

            for dir_val in directions_to_query:
                rows = self._trace_service.list_links_for_entity(
                    entity_id=resolved_id,
                    direction=dir_val,
                    ctx=auth_context,
                )
                for link in rows:
                    links.append({
                        "id": str(link.id),
                        "source_id": str(link.source_id),
                        "target_id": str(link.target_id),
                        "link_type": link.link_type,
                        "direction": dir_val,
                    })

        except Exception:
            logger.exception("traceability.query failed for artifact=%s", artifact_id)
            # #697 (CWE-209): the logged traceback is for the operator; the
            # caller gets the canonical masked message.
            return ToolResult.error("INTERNAL_ERROR", "An internal error occurred.")

        return ToolResult.ok({
            "artifact_id": str(artifact_id),
            # Echoed so a caller that passed a Requirement/TestCase id can
            # correlate the returned Artifact-level endpoints (fix #264).
            "resolved_artifact_id": str(resolved_id),
            "direction": direction,
            "links": links,
            "count": len(links),
        })

    # ------------------------------------------------------------------
    # traceability.query_links (#1098)
    # ------------------------------------------------------------------

    def _handle_traceability_query_links(
        self, *, params: dict[str, Any], auth_context: AuthContext, api_key: str
    ) -> ToolResult:
        """traceability.query_links — enumerate a workspace's TraceLinks (#1098).

        Read-only (no audit entry). The required ``workspace_id`` lets the
        dispatch read-scoping gate narrow the caller's roles to that workspace
        before the query runs (same class as ``traceability.coverage``).
        Pagination mirrors the workspace branch of
        ``GET /api/v1/tracelinks/?workspace_id=`` — ``count`` + ``page`` +
        ``page_size`` + ``max_page_size`` + ``results`` — so an agent can walk
        a large link graph page by page instead of loading all of it at once.
        """
        workspace_id = require_uuid(params, "workspace_id")

        page_raw = params.get("page", 1)
        page_size_raw = params.get("page_size", 25)
        # Genuine Python ints only (BE-R5): ``bool`` is an ``int`` subclass, so
        # "page=true" must not silently mean page 1, and a JSON float such as
        # 1.5 must not be truncated to a valid-looking page.
        if (
            not isinstance(page_raw, int)
            or isinstance(page_raw, bool)
            or not isinstance(page_size_raw, int)
            or isinstance(page_size_raw, bool)
        ):
            return ToolResult.error(
                "VALIDATION_ERROR", "Parameters 'page' and 'page_size' must be integers."
            )
        page = page_raw
        page_size = page_size_raw
        if page < 1 or page > _MAX_TRACEABILITY_LINKS_PAGE:
            return ToolResult.error(
                "VALIDATION_ERROR",
                f"Parameter 'page' must be in 1..{_MAX_TRACEABILITY_LINKS_PAGE}.",
            )
        if page_size < 1 or page_size > MAX_WORKSPACE_LINKS_PAGE_SIZE:
            return ToolResult.error(
                "VALIDATION_ERROR",
                f"Parameter 'page_size' must be in 1..{MAX_WORKSPACE_LINKS_PAGE_SIZE}.",
            )
        link_type = params.get("link_type") or None

        try:
            payload = self._trace_service.list_workspace_links_page(
                workspace_id=workspace_id,
                ctx=auth_context,
                link_type=link_type,
                page=page,
                page_size=page_size,
            )
        except PermissionDeniedError as exc:
            return ToolResult.error("PERMISSION_DENIED", str(exc))
        except NotFoundError as exc:
            return ToolResult.error("NOT_FOUND", str(exc))
        except ValidationError as exc:
            return ToolResult.error("VALIDATION_ERROR", str(exc))
        except Exception:
            logger.exception(
                "traceability.query_links failed for workspace=%s", workspace_id
            )
            # #697 (CWE-209): the logged traceback is for the operator; the
            # caller gets the canonical masked message.
            return ToolResult.error("INTERNAL_ERROR", "An internal error occurred.")

        return ToolResult.ok(payload)

    # ------------------------------------------------------------------
    # traceability.suggest_links — SysEng 2.0 N3 (first stage)
    # ------------------------------------------------------------------

    def _handle_traceability_suggest_links(
        self, *, params: dict[str, Any], auth_context: AuthContext, api_key: str
    ) -> ToolResult:
        """traceability.suggest_links — rank candidate link targets for
        SE-Auditor findings that name a missing trace link (TRACE-P1/-P1b/
        -P2). Deterministic keyword-overlap candidate search + LLM ranking
        — no pgvector/embeddings (UMSETZUNGSPLAN_SYSENG_2.0.md §3.2).

        Required params:
            workspace_id : UUID of the target workspace.
        Optional params:
            scope             : ``"document" | "project" | "global"``.
            scope_artifact_id : required when ``scope == "document"``.
            async             : when truthy, dispatch to a Celery worker and
                                return ``{"task_id": ...}`` immediately (#1197).

        No admin gate — mirrors ``traceability.query``/``audit.ai_review``:
        any authenticated caller with workspace access may run it.
        """
        workspace_id = require_uuid(params, "workspace_id")

        scope = params.get("scope")
        scopes = None
        if scope:
            if scope not in _VALID_SUGGEST_LINKS_SCOPES:
                return ToolResult.error(
                    "VALIDATION_ERROR",
                    f"Parameter 'scope' must be one of "
                    f"{sorted(_VALID_SUGGEST_LINKS_SCOPES)}.",
                )
            scope_artifact_id = params.get("scope_artifact_id") or None
            if scope == "document" and not scope_artifact_id:
                return ToolResult.error(
                    "VALIDATION_ERROR",
                    "Parameter 'scope_artifact_id' is required when scope=document.",
                )
            scopes = [AuditScope(scope, artifact_id=scope_artifact_id)]

        async_param = params.get("async", False)
        if isinstance(async_param, str):
            force_async = async_param.strip().lower() == "true"
        else:
            force_async = bool(async_param)

        try:
            if force_async:
                dispatch = self._trace_suggest_service.suggest_links_async(
                    workspace_id, auth_context, scopes=scopes
                )
                if isinstance(dispatch, dict):  # BROKER_NOT_CONFIGURED
                    return ToolResult.error(
                        "SERVICE_UNAVAILABLE",
                        dispatch.get("error", {}).get(
                            "message", "Async dispatch unavailable."
                        ),
                    )
                return ToolResult.ok({"task_id": dispatch})
            result = self._trace_suggest_service.suggest_links(
                workspace_id, auth_context, scopes=scopes
            )
        except NotFoundError as exc:
            return ToolResult.error("NOT_FOUND", str(exc))
        except PermissionDeniedError as exc:
            return ToolResult.error("PERMISSION_DENIED", str(exc))
        except ProducerContextRequiredError as exc:
            # ADR-019 7(f)/003-01: production now writes a suggestion per run,
            # so only an agent/API-key context may trigger it. A human trigger
            # fails closed with the REST 409 analogue, CODE "CONFLICT".
            return ToolResult.error("CONFLICT", str(exc))
        except SuggestLinksResponseError as exc:
            return ToolResult.error("INTERNAL_ERROR", str(exc))
        except (ValidationError, ValueError) as exc:
            return ToolResult.error("VALIDATION_ERROR", str(exc))

        return ToolResult.ok(result.to_dict())

    # ------------------------------------------------------------------
    # traceability.suggest_links_status (issue #1197)
    # ------------------------------------------------------------------

    def _handle_traceability_suggest_links_status(
        self, *, params: dict[str, Any], auth_context: AuthContext, api_key: str
    ) -> ToolResult:
        """traceability.suggest_links_status — poll an async suggest-links task.

        Read-only. Delegates to
        ``TraceabilitySuggestService.get_suggest_links_status`` so the
        tenant-ownership fence (ADR-03) is enforced in exactly one place; an
        unknown or foreign-tenant ``task_id`` reports ``status="not_found"``.
        """
        task_id = require_param(params, "task_id")
        result = self._trace_suggest_service.get_suggest_links_status(
            task_id, auth_context
        )
        return ToolResult.ok(result)

    # ------------------------------------------------------------------
    # traceability.create_link
    # ------------------------------------------------------------------

    def _handle_traceability_create_link(
        self, *, params: dict[str, Any], auth_context: AuthContext, api_key: str
    ) -> ToolResult:
        """traceability.create_link — generic TraceLink creation (write, audited).

        Fix #121: previously the only MCP tools able to create a TraceLink
        were ``architecture.link`` (Requirement -> ArchElement) and
        ``test.link`` (Test -> Requirement/ArchElement). There was no way to
        create a Need->Requirement or Requirement->Requirement link, and
        ``traceability.suggest_links`` had no accept step — its ranked
        candidates were display-only. This tool wraps the same
        ``TraceLinkService.create_trace_link`` those two tools already use,
        for any source/target pair, and accepts ``source_artifact_id`` /
        ``artifact_id`` as aliases for ``source_id`` / ``target_id`` so a
        ``suggest_links`` suggestion can be passed straight through: its
        ``source_artifact_id`` plus a ``ranked_candidates[i].artifact_id``.
        """
        source_id = optional_uuid(params, "source_id") or optional_uuid(
            params, "source_artifact_id"
        )
        target_id = optional_uuid(params, "target_id") or optional_uuid(
            params, "artifact_id"
        )
        link_type = require_param(params, "link_type")

        if source_id is None:
            return ToolResult.error(
                "VALIDATION_ERROR",
                "Parameter 'source_id' (or 'source_artifact_id') is required.",
            )
        if target_id is None:
            return ToolResult.error(
                "VALIDATION_ERROR",
                "Parameter 'target_id' (or 'artifact_id') is required.",
            )

        # Task 21 (traceability-semantik): the fixed-set pre-check that used
        # to live here (`link_type not in MANUAL_LINK_TYPES`) was removed —
        # it silently rejected tenant-invented custom link types before they
        # ever reached the real, workspace-aware validation below.
        # create_trace_link's catalog check (unknown/inactive/not-manual/
        # disallowed-pair) is the sole validation authority now; it already
        # raises ValidationError, caught right here.
        try:
            # Codeberg #313: suppress create_trace_link's single internal
            # _audit() call for the same TraceLink — write_mcp_audit below
            # is the sole entry.
            with mcp_audit_handoff():
                trace_link = self._trace_service.create_trace_link(
                    source_id=source_id,
                    target_id=target_id,
                    link_type=link_type,
                    ctx=auth_context,
                )
        except NotFoundError as exc:
            return ToolResult.error("NOT_FOUND", str(exc))
        except ValidationError as exc:
            return ToolResult.error("VALIDATION_ERROR", str(exc))
        except PermissionDeniedError as exc:
            return ToolResult.error("PERMISSION_DENIED", str(exc))

        trace_link_id = str(trace_link.id) if hasattr(trace_link, "id") else str(source_id)

        # Fix #264: the endpoints the caller passed are business-entity ids;
        # the persisted link stores the backing Artifact ids. Report both so
        # the reported success is verifiable against traceability.query
        # instead of having to be taken on faith (Befund B).
        resolved_source_id = str(getattr(trace_link, "source_id", source_id))
        resolved_target_id = str(getattr(trace_link, "target_id", target_id))

        write_mcp_audit(
            ctx=auth_context,
            operation="create",
            entity_type="TraceLink",
            entity_id=UUID(trace_link_id),
            tool_name="traceability.create_link",
            api_key=api_key,
            details={
                "source_id": str(source_id),
                "target_id": str(target_id),
                "link_type": link_type,
            },
        )
        return ToolResult.ok({
            "trace_link": {
                "id": trace_link_id,
                "source_id": str(source_id),
                "target_id": str(target_id),
                "link_type": link_type,
                # Artifact-level endpoints as actually persisted (fix #264).
                "source_artifact_id": resolved_source_id,
                "target_artifact_id": resolved_target_id,
            }
        })

    def _handle_traceability_bulk_create_link(
        self, *, params: dict[str, Any], auth_context: AuthContext, api_key: str
    ) -> ToolResult:
        """traceability.bulk_create_link — all-or-nothing allocation (P3.5).

        Mirrors ``TraceLinkViewSet.bulk``: the same ``TraceLinkService
        .allocate`` per item, all in one transaction, so one failure leaves
        nothing behind. ``workspace_id`` is required and every item is checked
        against it *before* the first write — the REST route relies on the
        view set's workspace fence, which a workspace-less MCP call would not
        have.
        """
        from django.db import transaction

        from application.workspace_lookup import resolve_owning_workspace_id

        workspace_id = require_uuid(params, "workspace_id")
        items = params.get("items")
        if not isinstance(items, list) or not items:
            return ToolResult.error(
                "VALIDATION_ERROR",
                "Body must be {'items': [{requirement_id, element_id}]}.",
            )

        parsed: list[tuple[UUID, UUID]] = []
        for index, item in enumerate(items):
            if not isinstance(item, dict):
                return ToolResult.error(
                    "VALIDATION_ERROR", f"items[{index}] must be an object."
                )
            try:
                requirement_id = UUID(str(item["requirement_id"]))
                element_id = UUID(str(item["element_id"]))
            except (KeyError, TypeError, ValueError):
                return ToolResult.error(
                    "VALIDATION_ERROR",
                    f"items[{index}] needs well-formed requirement_id and "
                    "element_id UUIDs.",
                )
            for key, entity_id in (
                ("requirement", requirement_id),
                ("architecture", element_id),
            ):
                owner = resolve_owning_workspace_id(key, entity_id)
                if owner is None:
                    return ToolResult.error(
                        "NOT_FOUND",
                        f"{key} {entity_id} not found (items[{index}]).",
                    )
                if str(owner) != str(workspace_id):
                    return ToolResult.error(
                        "VALIDATION_ERROR",
                        f"items[{index}] {key} belongs to workspace {owner}, "
                        f"not {workspace_id}.",
                    )
            parsed.append((requirement_id, element_id))

        results: list[dict[str, Any]] = []
        try:
            with transaction.atomic():
                for requirement_id, element_id in parsed:
                    link = self._trace_service.allocate(
                        requirement_id=requirement_id,
                        architecture_element_id=element_id,
                        ctx=auth_context,
                    )
                    results.append(
                        {
                            "requirement_id": str(requirement_id),
                            "element_id": str(element_id),
                            "trace_link_id": str(getattr(link, "id", "")),
                        }
                    )
        except (ValidationError, NotFoundError, PermissionDeniedError) as exc:
            return ToolResult.error(
                "VALIDATION_ERROR"
                if isinstance(exc, ValidationError)
                else (
                    "NOT_FOUND"
                    if isinstance(exc, NotFoundError)
                    else "PERMISSION_DENIED"
                ),
                str(exc),
            )

        write_mcp_audit(
            ctx=auth_context,
            operation="create",
            entity_type="TraceLink",
            entity_id=workspace_id,
            tool_name="traceability.bulk_create_link",
            api_key=api_key,
            details={"count": len(results)},
        )
        return ToolResult.ok({"items": results, "count": len(results)})

    def _handle_traceability_delete_link(
        self, *, params: dict[str, Any], auth_context: AuthContext, api_key: str
    ) -> ToolResult:
        """traceability.delete_link — delete one link (I-3 anchor confirmation)."""
        from application.base import AnchorsPresentError
        from application.trace_link_service import AgentSelfConfirmError

        link_id = require_uuid(params, "id")
        raw_count = params.get("confirm_anchor_count")
        confirm_anchor_count: int | None = None
        if raw_count is not None:
            if isinstance(raw_count, bool):
                return ToolResult.error(
                    "VALIDATION_ERROR", "'confirm_anchor_count' must be an integer."
                )
            try:
                confirm_anchor_count = int(raw_count)
            except (TypeError, ValueError):
                return ToolResult.error(
                    "VALIDATION_ERROR", "'confirm_anchor_count' must be an integer."
                )
            if confirm_anchor_count < 0:
                return ToolResult.error(
                    "VALIDATION_ERROR",
                    "'confirm_anchor_count' must be zero or greater.",
                )
        try:
            self._trace_service.delete_trace_link(
                link_id, auth_context, confirm_anchor_count=confirm_anchor_count
            )
        except AnchorsPresentError as exc:
            return ToolResult.error(
                "CONFLICT",
                str(exc),
                details={"count": getattr(exc, "count", None)},
            )
        except AgentSelfConfirmError as exc:
            return ToolResult.error("PERMISSION_DENIED", str(exc))
        except NotFoundError as exc:
            return ToolResult.error("NOT_FOUND", str(exc))
        except PermissionDeniedError as exc:
            return ToolResult.error("PERMISSION_DENIED", str(exc))
        write_mcp_audit(
            ctx=auth_context,
            operation="delete",
            entity_type="TraceLink",
            entity_id=link_id,
            tool_name="traceability.delete_link",
            api_key=api_key,
        )
        return ToolResult.ok({"id": str(link_id), "deleted": True})

    # ------------------------------------------------------------------
    # artifact.search
    # ------------------------------------------------------------------

    def _handle_artifact_search(
        self, *, params: dict[str, Any], auth_context: AuthContext, api_key: str
    ) -> ToolResult:
        """artifact.search — full-text search across all artifact types.

        REQ-L2-MC-004: mixed result list across all artifact types.

        Systemaudit 2026-08-29 §6.5 follow-up: ``workspace_id`` is optional
        here, and omitting it used to reach
        ``SearchService.search(scope="workspace", workspace_id=None)`` — which
        its own docstring describes as "the whole tenant with no RBAC
        narrowing". That made this tool a second instance of the audit's
        cross-workspace read finding, and one the dispatcher gate could not
        catch: with no workspace named and no target object to resolve, there
        was nothing for it to gate on.

        The fix keeps the "search everything I can see" intent but sources
        "everything" from the caller's roles: without an explicit workspace we
        request ``scope="tenant"``, which routes through
        ``AuthorizationService.accessible_workspace_ids()`` and therefore spans
        exactly the workspaces the caller holds an active role in. With an
        explicit ``workspace_id`` the behaviour is unchanged — the dispatcher
        gate has already checked membership in that one workspace.

        Issue #1170: accepts an optional ``min_score`` (in [0, 1]) that is
        threaded into :meth:`SearchService.search`, which drops hits below it
        *after* ranking and *before* computing ``total_count`` — so the
        reported count reflects the filtered set rather than the whole corpus.

        Issue #2260: an OMITTED ``min_score`` is forwarded as ``None`` so the
        service applies its configured semantic floor
        (``SEARCH_DEFAULT_MIN_SCORE``, built-in 0.35) — a nonsense query now
        answers an honest empty list instead of a page of nearest-neighbour
        noise. ``min_score=0`` still means "no filtering". ``relevance_score``
        is an absolute similarity, and each row additionally carries
        ``similarity_raw`` (the unclamped cosine, null for hits the semantic
        leg did not score).

        P6 / D13: outdated (soft-deleted) artifacts are excluded by default.
        ``include_outdated=true`` restores them; every result row carries the
        projected workflow ``status`` and an ``outdated`` boolean, so an
        outdated hit is identifiable in the payload.
        """
        query_str = require_param(params, "query")
        workspace_id = optional_uuid(params, "workspace_id")
        type_filter_raw = params.get("type_filter")
        type_filter: list[str] | None = (
            type_filter_raw if isinstance(type_filter_raw, list) else None
        )
        page: int = _int_param(params, "page", 1)
        limit: int = _int_param(params, "limit", 20)
        mode = str(params.get("mode", "hybrid")).strip().lower()
        # Issue #2260: absent -> None (the service applies its configured
        # semantic floor); an explicit value, including 0, is honoured as sent.
        min_score_raw = params.get("min_score")
        min_score: float | None = None
        if min_score_raw is not None:
            # BE-R5 (F3): ``bool`` is an ``int`` subclass, so ``float(True)``
            # would silently mean ``1.0`` — reject explicitly, mirroring the
            # page/page_size guard above.
            if isinstance(min_score_raw, bool):
                raise ParameterError("Parameter 'min_score' must be a number in [0, 1].")
            try:
                min_score = float(min_score_raw)
            except (TypeError, ValueError):
                # F4: do not echo the arbitrary caller value back in the message.
                raise ParameterError(
                    "Parameter 'min_score' must be a number in [0, 1]."
                ) from None
            if min_score < 0.0 or min_score > 1.0:
                raise ParameterError("Parameter 'min_score' must be in [0, 1].")

        # Issue #18 (scope A): an optional AI summary of the returned hits.
        # Strict boolean, same rule as ``min_score`` above -- a truthy string
        # must not silently switch on an LLM call.
        include_summary_raw = params.get("include_summary", False)
        if not isinstance(include_summary_raw, bool):
            raise ParameterError("Parameter 'include_summary' must be a boolean.")
        include_summary = include_summary_raw

        # P6 / D13: strict boolean, same rule as ``include_summary`` above.
        include_outdated_raw = params.get("include_outdated", False)
        if not isinstance(include_outdated_raw, bool):
            raise ParameterError("Parameter 'include_outdated' must be a boolean.")
        include_outdated = include_outdated_raw

        try:
            result = self._search_service.search(
                query=str(query_str),
                ctx=auth_context,
                workspace_id=workspace_id,
                type_filter=type_filter,
                page=page,
                limit=limit,
                scope="workspace" if workspace_id is not None else "tenant",
                min_score=min_score,
                mode=mode,
                include_outdated=include_outdated,
            )
        except ValidationError as exc:
            return ToolResult.error("VALIDATION_ERROR", str(exc))
        except PermissionDeniedError as exc:
            return ToolResult.error("PERMISSION_DENIED", str(exc))
        except Exception:
            logger.exception("artifact.search failed for query=%r", query_str)
            # #697 (CWE-209): mask the unmapped cause toward the caller.
            return ToolResult.error("INTERNAL_ERROR", "An internal error occurred.")

        payload: dict[str, Any] = {
            "results": [
                {
                    "id": hit.id,
                    "artifact_type": hit.artifact_type,
                    "title": hit.title,
                    "description": hit.description,
                    "relevance_score": hit.relevance_score,
                    # Issue #2260: additive, unclamped cosine similarity for
                    # client-side threshold calibration; null where no
                    # semantic leg scored the hit.
                    "similarity_raw": hit.similarity_raw,
                    "workspace_id": hit.workspace_id,
                    # P6 / D13: additive lifecycle projection.
                    "status": hit.status,
                    "outdated": hit.outdated,
                    # REQ-L2-AS-037 / Epic #934 WS1: surface the backing
                    # Artifact's extended attributes (spec section 9).
                    "custom_fields": dict(hit.custom_fields or {}),
                }
                for hit in result.results
            ],
            "total_count": result.total_count,
            "page": result.page,
            "limit": result.limit,
            "mode": mode,
            # Issue #2103: the pass that actually served the request.
            "mode_used": getattr(result, "mode_used", mode),
            # T-A2-7: additive output fields (NOT in the inputSchema, so the
            # tool manifest is unchanged). A Qdrant outage degrades to pgvector
            # and reports it here instead of failing the call.
            "vector_backend": result.vector_backend,
            "degraded": result.degraded,
            "degraded_reason": result.degraded_reason,
        }
        if include_summary:
            # Issue #18: additive, opt-in only. A provider failure degrades to
            # ``ai_summary=None`` with ``summary_degraded=True`` -- the search
            # itself still succeeds.
            from application.search_summary_service import SearchSummaryService

            summary = SearchSummaryService().summarize(
                query=str(query_str), hits=result.results, ctx=auth_context
            )
            payload["ai_summary"] = summary.text
            payload["summary_degraded"] = summary.degraded
        return ToolResult.ok(payload)

    # ------------------------------------------------------------------
    # artifact.summary
    # ------------------------------------------------------------------

    def _handle_artifact_summary(
        self, *, params: dict[str, Any], auth_context: AuthContext, api_key: str
    ) -> ToolResult:
        """artifact.summary — AI summary of one artifact plus visible neighbours.

        Issue #1792 / S3: the MCP twin of
        ``GET /api/v1/artifacts/<artifact_id>/summary/``. One Layer-2 facade
        (:class:`~application.artifact_summary_service.ArtifactSummaryService`),
        the same ``as_payload()`` wire shape, so the two channels cannot drift
        apart. Read-only: nothing is persisted, so there is no audit entry
        (REQ-L2-MC-012). A caller without a role in the artifact's workspace is
        denied by the dispatch gate before this handler runs
        (``workspace_scope._TOOL_TARGETS`` maps ``artifact_id`` → the owning
        workspace), and the service repeats the item-level check.

        Two caller-facing contract points:

        * ``refresh`` is a *strict* boolean. ``"false"`` is a caller error, not
          a false-y string that would silently buy an LLM call — the same rule
          ``artifact.search`` applies to ``include_summary``.
        * ``depth`` is clamped to ``1..2`` by the service (``0`` behaves like
          1, ``7`` like 2), exactly as in REST; only a non-integer is an error.

        A degraded answer is still a success: the four enum reasons travel in
        ``degraded_reason`` so "feature off" stays distinguishable from "no
        neighbours" (spec §5.6, §9/E11).
        """
        artifact_id = require_uuid(params, "artifact_id")

        refresh_raw = params.get("refresh", False)
        if not isinstance(refresh_raw, bool):
            raise ParameterError("Parameter 'refresh' must be a boolean.")

        depth_raw = params.get("depth")
        # ``bool`` is an ``int`` subclass -- ``True`` must not silently mean
        # depth 1 (same guard as ``artifact.search``'s ``min_score``). Floats
        # are rejected too: the schema declares an integer, and truncating 1.9
        # to 1 would be a quiet behaviour change.
        if isinstance(depth_raw, (bool, float)):
            raise ParameterError("Parameter 'depth' must be an integer.")
        if depth_raw is None:
            depth: int | None = None
        else:
            try:
                depth = int(str(depth_raw).strip())
            except (TypeError, ValueError):
                raise ParameterError(
                    "Parameter 'depth' must be an integer."
                ) from None

        if artifact_summary_rate_limited(auth_context):
            return ToolResult.error(
                "RATE_LIMITED",
                "artifact.summary is rate limited; the same artifact_summary "
                "scope applies to REST and MCP.",
            )

        try:
            result = self._summary_service.summarize_artifact(
                artifact_id,
                auth_context,
                refresh=refresh_raw,
                depth=depth,
            )
        except NotFoundError as exc:
            return ToolResult.error("NOT_FOUND", str(exc))
        except PermissionDeniedError as exc:
            return ToolResult.error("PERMISSION_DENIED", str(exc))
        except ValidationError as exc:
            return ToolResult.error("VALIDATION_ERROR", str(exc))
        except Exception:
            logger.exception("artifact.summary failed for artifact=%s", artifact_id)
            # #697 (CWE-209): mask the unmapped cause toward the caller.
            return ToolResult.error("INTERNAL_ERROR", "An internal error occurred.")

        return ToolResult.ok(result.as_payload())

    # ------------------------------------------------------------------
    # artifact.get_tree
    # ------------------------------------------------------------------

    def _handle_artifact_get_tree(
        self, *, params: dict[str, Any], auth_context: AuthContext, api_key: str
    ) -> ToolResult:
        """artifact.get_tree — hierarchical artifact structure from root.

        REQ-L2-MC-004: returns hierarchical artifact structure.
        """
        root_id = require_uuid(params, "root_id")
        workspace_id = optional_uuid(params, "workspace_id")

        if not workspace_id:
            return ToolResult.error(
                "VALIDATION_ERROR",
                "Parameter 'workspace_id' is required for artifact.get_tree.",
            )

        try:
            tree = self._artifact_service.get_tree(
                root_id=root_id,
                workspace_id=workspace_id,
                ctx=auth_context,
            )
        except NotFoundError as exc:
            return ToolResult.error("NOT_FOUND", str(exc))
        except PermissionDeniedError as exc:
            return ToolResult.error("PERMISSION_DENIED", str(exc))
        except Exception:
            logger.exception("artifact.get_tree failed for root=%s", root_id)
            # #697 (CWE-209): mask the unmapped cause toward the caller.
            return ToolResult.error("INTERNAL_ERROR", "An internal error occurred.")

        return ToolResult.ok({
            "root_id": str(root_id),
            "tree": tree.as_dict() if hasattr(tree, "as_dict") else str(tree),
        })

    # ------------------------------------------------------------------
    # artifact.move
    # ------------------------------------------------------------------

    def _handle_artifact_move(
        self, *, params: dict[str, Any], auth_context: AuthContext, api_key: str
    ) -> ToolResult:
        """artifact.move — reparent/reorder an ordered artifact (write, audited)."""
        from application.artifact_service import UNSET

        artifact_id = require_uuid(params, "artifact_id")
        parent_raw = params.get("parent_id")
        parent_id = None if parent_raw in (None, "") else optional_uuid(params, "parent_id")

        if "after_id" in params:
            after_raw = params.get("after_id")
            after_id: Any = None if after_raw in (None, "") else optional_uuid(
                params, "after_id"
            )
        else:
            after_id = UNSET

        try:
            with mcp_audit_handoff():
                artifact = self._artifact_service.move(
                    artifact_id=artifact_id,
                    new_parent_id=parent_id,
                    after_id=after_id,
                    ctx=auth_context,
                )
        except NotFoundError as exc:
            return ToolResult.error("NOT_FOUND", str(exc))
        except ValidationError as exc:
            return ToolResult.error("VALIDATION_ERROR", str(exc))
        except PermissionDeniedError as exc:
            return ToolResult.error("PERMISSION_DENIED", str(exc))

        write_mcp_audit(
            ctx=auth_context,
            operation="reordered",
            entity_type="Artifact",
            entity_id=artifact.id,
            tool_name="artifact.move",
            api_key=api_key,
            details={
                "parent_id": str(artifact.parent_id) if artifact.parent_id else None,
                "after_id": str(after_id) if after_id not in (UNSET, None) else None,
            },
        )
        return ToolResult.ok({
            "artifact": {
                "id": str(artifact.id),
                "artifact_type": artifact.artifact_type,
                "parent_id": str(artifact.parent_id) if artifact.parent_id else None,
                "sort_key": artifact.sort_key,
            }
        })

    # ------------------------------------------------------------------
    # artifact.bulk_update (R3.2)
    # ------------------------------------------------------------------

    def _handle_artifact_bulk_update(
        self, *, params: dict[str, Any], auth_context: AuthContext, api_key: str
    ) -> ToolResult:
        """artifact.bulk_update — write several artifacts in one transaction.

        All or nothing (R3): the service rolls the batch back on the first
        refusal. A refusal is reported as ``CONFLICT`` with the *same* per-entry
        ``errors[]`` payload REST answers with a 409, so an agent can tell WHICH
        entry it has to re-read instead of retrying the whole page blindly.

        The typed services write one audit entry per artifact on their own; the
        handoff suppresses those duplicates and this handler writes the MCP
        entry per artifact instead (Codeberg #313 pattern), so the trail names
        the tool and the client without doubling every row.
        """
        from application.bulk_update_service import BulkUpdateService

        workspace_id = require_uuid(params, "workspace_id")
        entries = [
            _bulk_entry_from_raw(position, raw)
            for position, raw in enumerate(_bulk_entries_param(params))
        ]

        try:
            with mcp_audit_handoff():
                result = BulkUpdateService().apply(
                    workspace_id, entries, auth_context
                )
        except ValidationError as exc:
            # Empty list / more than MAX_ENTRIES / not a batch: the same 400
            # class REST answers, i.e. a request defect rather than a conflict.
            return ToolResult.error("VALIDATION_ERROR", str(exc))
        except PermissionDeniedError as exc:
            return ToolResult.error("PERMISSION_DENIED", str(exc))

        if result.errors:
            return ToolResult.error(
                "CONFLICT",
                result.errors[0]["message"],
                details=result.to_dict(),
            )

        for row in result.updated:
            write_mcp_audit(
                ctx=auth_context,
                operation="update",
                entity_type="Artifact",
                entity_id=UUID(row["artifact_id"]),
                tool_name="artifact.bulk_update",
                api_key=api_key,
                details={
                    "version": row["version"],
                    "batch_size": len(result.updated),
                },
            )

        return ToolResult.ok(result.to_dict())

    # ------------------------------------------------------------------
    # artifact.bulk_transition (Tabellenansicht slice 2)
    # ------------------------------------------------------------------

    def _handle_artifact_bulk_transition(
        self, *, params: dict[str, Any], auth_context: AuthContext, api_key: str
    ) -> ToolResult:
        """artifact.bulk_transition — move several rows into one workflow state.

        Partial success by contract (spec §3.2), so a refusal is *not* a tool
        error: the tool answers ``ok`` with the ``failed[]`` list and the caller
        decides what to retry. Only a request defect (bad ids, blank reason, two
        workspaces) or a missing workspace write role is an error result — the
        same split REST uses (400/403 vs 200-with-failures).

        Audit: the workflow facade writes the transition history and the service
        writes one audit row per transitioned item through the handoff, so this
        handler adds the request-level MCP entry once (Codeberg #313 pattern).
        """
        from application.bulk_update_service import BulkUpdateService

        item_type = str(require_param(params, "item_type")).strip()
        to_state = str(require_param(params, "to_state")).strip()
        change_reason = str(require_param(params, "change_reason")).strip()
        ids = _transition_ids_param(params)

        try:
            with mcp_audit_handoff():
                result = BulkUpdateService().bulk_transition(
                    auth_context,
                    item_type,
                    ids,
                    to_state,
                    change_reason,
                )
        except ValidationError as exc:
            return ToolResult.error("VALIDATION_ERROR", str(exc))
        except PermissionDeniedError as exc:
            return ToolResult.error("PERMISSION_DENIED", str(exc))

        write_mcp_audit(
            ctx=auth_context,
            operation="transition",
            entity_type=item_type,
            # One request-level entry: the entity ids are the batch, not a row.
            entity_id=ids[0],
            tool_name="artifact.bulk_transition",
            api_key=api_key,
            details={
                "to_state": to_state,
                "requested": len(ids),
                "transitioned": len(result.transitioned),
                "failed": len(result.failed),
            },
        )
        return ToolResult.ok(result.to_dict())

    # ------------------------------------------------------------------
    # allocation.query / group.*
    # ------------------------------------------------------------------

    def _handle_allocation_query(
        self, *, params: dict[str, Any], auth_context: AuthContext, api_key: str
    ) -> ToolResult:
        from application.allocation_query_service import AllocationQueryService

        workspace_id = require_uuid(params, "workspace_id")
        try:
            payload = AllocationQueryService().list(
                workspace_id,
                auth_context,
                requirement=optional_uuid(params, "requirement"),
                element=optional_uuid(params, "element"),
                allocated=params.get("allocated"),
                tier=params.get("tier"),
                level=params.get("level"),
                intent=params.get("intent"),
                limit=int(params.get("page_size") or 200),
                offset=int(params.get("offset") or 0),
            )
        except NotFoundError as exc:
            return ToolResult.error("NOT_FOUND", str(exc))
        except ValidationError as exc:
            return ToolResult.error("VALIDATION_ERROR", str(exc))
        except PermissionDeniedError as exc:
            return ToolResult.error("PERMISSION_DENIED", str(exc))
        return ToolResult.ok(payload)

    def _group_service(self):
        from application.group_service import GroupService

        return GroupService()

    def _handle_group_create(
        self, *, params: dict[str, Any], auth_context: AuthContext, api_key: str
    ) -> ToolResult:
        workspace_id = require_uuid(params, "workspace_id")
        title = require_param(params, "title")
        try:
            group = self._group_service().create(
                workspace_id, str(title), auth_context,
                description=str(params.get("description") or ""),
            )
        except NotFoundError as exc:
            return ToolResult.error("NOT_FOUND", str(exc))
        except ValidationError as exc:
            return ToolResult.error("VALIDATION_ERROR", str(exc))
        except PermissionDeniedError as exc:
            return ToolResult.error("PERMISSION_DENIED", str(exc))
        write_mcp_audit(
            ctx=auth_context, operation="create", entity_type="Artifact",
            entity_id=group.id, tool_name="group.create", api_key=api_key,
        )
        return ToolResult.ok({"group": {"id": str(group.id), "title": title}})

    def _handle_group_list(
        self, *, params: dict[str, Any], auth_context: AuthContext, api_key: str
    ) -> ToolResult:
        workspace_id = require_uuid(params, "workspace_id")
        groups = self._group_service().list_groups(workspace_id, auth_context)
        return ToolResult.ok({
            "groups": [
                {
                    "id": str(group.id),
                    "title": (group.custom_fields or {}).get("title", ""),
                    "description": (group.custom_fields or {}).get("description", ""),
                }
                for group in groups
            ]
        })

    def _handle_group_members(
        self, *, params: dict[str, Any], auth_context: AuthContext, api_key: str
    ) -> ToolResult:
        group_id = require_uuid(params, "group_id")
        try:
            members = self._group_service().members(group_id, auth_context)
        except NotFoundError as exc:
            return ToolResult.error("NOT_FOUND", str(exc))
        return ToolResult.ok({"members": members})

    def _handle_group_add_member(
        self, *, params: dict[str, Any], auth_context: AuthContext, api_key: str
    ) -> ToolResult:
        group_id = require_uuid(params, "group_id")
        requirement_id = require_uuid(params, "requirement_id")
        try:
            link = self._group_service().add_member(
                group_id, requirement_id, auth_context,
                after_id=optional_uuid(params, "after_id"),
            )
        except NotFoundError as exc:
            return ToolResult.error("NOT_FOUND", str(exc))
        except ValidationError as exc:
            return ToolResult.error("VALIDATION_ERROR", str(exc))
        except PermissionDeniedError as exc:
            return ToolResult.error("PERMISSION_DENIED", str(exc))
        write_mcp_audit(
            ctx=auth_context, operation="create", entity_type="TraceLink",
            entity_id=link.id, tool_name="group.add_member", api_key=api_key,
        )
        return ToolResult.ok({"trace_link_id": str(link.id), "sort_key": link.sort_key})

    def _handle_group_remove_member(
        self, *, params: dict[str, Any], auth_context: AuthContext, api_key: str
    ) -> ToolResult:
        group_id = require_uuid(params, "group_id")
        requirement_id = require_uuid(params, "requirement_id")
        try:
            self._group_service().remove_member(group_id, requirement_id, auth_context)
        except NotFoundError as exc:
            return ToolResult.error("NOT_FOUND", str(exc))
        except ValidationError as exc:
            return ToolResult.error("VALIDATION_ERROR", str(exc))
        except PermissionDeniedError as exc:
            return ToolResult.error("PERMISSION_DENIED", str(exc))
        write_mcp_audit(
            ctx=auth_context, operation="delete", entity_type="TraceLink",
            entity_id=group_id, tool_name="group.remove_member", api_key=api_key,
        )
        return ToolResult.ok({"removed": True})

    def _handle_group_move_member(
        self, *, params: dict[str, Any], auth_context: AuthContext, api_key: str
    ) -> ToolResult:
        group_id = require_uuid(params, "group_id")
        requirement_id = require_uuid(params, "requirement_id")
        try:
            link = self._group_service().move_member(
                group_id, requirement_id, auth_context,
                after_id=optional_uuid(params, "after_id"),
            )
        except NotFoundError as exc:
            return ToolResult.error("NOT_FOUND", str(exc))
        except ValidationError as exc:
            return ToolResult.error("VALIDATION_ERROR", str(exc))
        except PermissionDeniedError as exc:
            return ToolResult.error("PERMISSION_DENIED", str(exc))
        write_mcp_audit(
            ctx=auth_context, operation="update", entity_type="TraceLink",
            entity_id=link.id, tool_name="group.move_member", api_key=api_key,
        )
        return ToolResult.ok({"trace_link_id": str(link.id), "sort_key": link.sort_key})

    # ------------------------------------------------------------------
    # workspace.get_context
    # ------------------------------------------------------------------

    def _handle_workspace_get_context(
        self, *, params: dict[str, Any], auth_context: AuthContext, api_key: str
    ) -> ToolResult:
        """workspace.get_context — full workspace status summary for agent orientation.

        REQ-L2-MC-004: returns preset, terminology, coverage summary, open requirements.

        Phase 2 (Task 1): ``depth`` (summary|normal|full) additionally returns
        per-entity-type counts (requirements/architecture/tests/risks).
        ``include_outdated`` controls whether outdated items are folded into
        those counts. ``role`` is a label only — it is echoed back verbatim
        and MUST NOT change which data is returned (no per-role filtering).
        """
        workspace_id_str = params.get("workspace_id")
        depth = params.get("depth") or "summary"
        if depth not in _VALID_CONTEXT_DEPTHS:
            return ToolResult.error(
                "VALIDATION_ERROR",
                f"Parameter 'depth' must be one of {sorted(_VALID_CONTEXT_DEPTHS)}.",
            )
        include_outdated = bool(params.get("include_outdated", False))
        role = params.get("role") or ""

        context_data: dict[str, Any] = self._context_caller_data(auth_context, role)

        if workspace_id_str:
            workspace_id = str(workspace_id_str)
            context_data.update(
                self._context_workspace_data(
                    workspace_id=workspace_id,
                    depth=depth,
                    include_outdated=include_outdated,
                    tenant_id=auth_context.tenant_id,
                )
            )
            # REQ-L2-MC-004 (Phase 2, Task 3): apply the per-depth token
            # budget as the final step, honouring per-workspace overrides
            # (Workspace.ai_prompts["context_token_budgets"]).
            # ADR-01 (#124): lookup moved to application.workspace_context_service.
            budget = _get_context_token_budget(
                self._load_context_budget_workspace(
                    workspace_id, auth_context.tenant_id
                ),
                depth,
            )
            context_data = self._truncate_to_budget(context_data, budget)

        context_data["workspace_id"] = workspace_id_str

        return ToolResult.ok({"workspace_context": context_data})

    def _context_caller_data(
        self, auth_context: AuthContext, role: str
    ) -> dict[str, Any]:
        """Return the caller-identity section of the workspace context payload.

        REQ-L2-MC-004 (Phase 2, Task 1): ``role`` is a label only
        (documentation/prompt-shaping) — it never filters or alters the entity
        counts/preset/terminology data.
        """
        context_data: dict[str, Any] = {
            "tenant_id": str(auth_context.tenant_id),
            "user_id": str(auth_context.user_id),
            "active_roles": list(auth_context.active_roles),
        }
        if role:
            context_data["role"] = role
        return context_data

    def _context_workspace_data(
        self,
        *,
        workspace_id: str,
        depth: str,
        include_outdated: bool,
        tenant_id: UUID,
    ) -> dict[str, Any]:
        """Collect the per-workspace sections of the context payload.

        REQ-L2-MC-004 (Phase 2, Tasks 1-3): preset/terminology, open
        requirement count, entity counts (always), item lists
        (``depth in ("normal", "full")``) and recent changes
        (``depth == "full"``). Every section degrades independently — one
        failing query never removes the others from the response.
        """
        context_data: dict[str, Any] = {}

        try:
            from presets.services import get_preset, get_terminology

            preset_rules = get_preset(workspace_id)
            context_data["preset"] = preset_rules.preset
            context_data["preset_features"] = preset_rules.features
            context_data["change_reason_policy"] = preset_rules.change_reason
        except Exception:  # noqa: BLE001 — context enrichment best-effort; logged at debug
            logger.debug("Could not load preset for workspace=%s", workspace_id)
            context_data["preset"] = "unknown"

        try:
            from presets.services import get_terminology

            terminology = get_terminology(workspace_id)
            context_data["terminology"] = terminology
        except Exception:  # noqa: BLE001 — context enrichment best-effort; logged at debug
            logger.debug("Could not load terminology for workspace=%s", workspace_id)

        # Count open requirements (status != 'approved').
        # ADR-01 (#124): query moved to application.workspace_context_service;
        # it applies the same REQ-006 rule that outdated requirements only
        # count as "open" when the caller explicitly asked for them.
        try:
            context_data["open_requirements_count"] = (
                workspace_context_service.count_open_requirements(
                    workspace_id=UUID(workspace_id),
                    tenant_id=tenant_id,
                    include_outdated=include_outdated,
                )
            )
        except Exception:  # noqa: BLE001 — context enrichment best-effort; logged at debug
            logger.debug("Could not count open requirements")

        try:
            context_data.update(
                self._entity_counts(
                    workspace_id=UUID(workspace_id),
                    tenant_id=tenant_id,
                    include_outdated=include_outdated,
                )
            )
        except Exception:
            logger.exception(
                "Could not compute entity counts for workspace=%s", workspace_id
            )

        if depth in ("normal", "full"):
            try:
                context_data.update(
                    self._entity_lists(
                        workspace_id=UUID(workspace_id),
                        tenant_id=tenant_id,
                        include_outdated=include_outdated,
                    )
                )
            except Exception:
                logger.exception(
                    "Could not compute entity lists for workspace=%s", workspace_id
                )

        if depth == "full":
            try:
                context_data["recent_changes"] = self._recent_changes(
                    workspace_id=UUID(workspace_id),
                    tenant_id=tenant_id,
                )
            except Exception:
                logger.exception(
                    "Could not compute recent_changes for workspace=%s", workspace_id
                )

        return context_data

    def _load_context_budget_workspace(
        self, workspace_id: str, tenant_id: UUID
    ) -> Any:
        """Return the Workspace row for the token-budget lookup, or None.

        ADR-01 (#124): the lookup itself moved to
        ``application.workspace_context_service``; the tolerance for an
        unavailable row (``None`` -> ``DEFAULT_CONTEXT_TOKEN_BUDGETS``) is part
        of the ``workspace.get_context`` contract.
        """
        try:
            return workspace_context_service.get_workspace(
                workspace_id=UUID(workspace_id),
                tenant_id=tenant_id,
            )
        except Exception:  # noqa: BLE001 — context enrichment best-effort; logged at debug
            logger.debug(
                "Could not load workspace for token-budget lookup workspace=%s",
                workspace_id,
            )
            return None

    # ------------------------------------------------------------------
    # workspace.list (Issue #362)
    # ------------------------------------------------------------------

    def _handle_workspace_list(
        self, *, params: dict[str, Any], auth_context: AuthContext, api_key: str
    ) -> ToolResult:
        """workspace.list — list the workspaces visible to the caller's tenant.

        Issue #362: read-only tenant-scoped listing tool, distinct from
        ``workspace.get_context`` (single-workspace status summary) and the
        admin-only lifecycle tools (``workspace.close``/``reactivate``/
        ``delete``). Reuses ``WorkspaceService.list_workspaces``, the same
        tenant-scoped query the REST API's WorkspaceViewSet is backed by,
        rather than re-implementing the query here.

        Closed workspaces (``is_active=False``) are excluded by default;
        pass ``include_inactive=true`` to include them.
        """
        from application.workspace_service import WorkspaceService

        include_inactive = bool(params.get("include_inactive", False))

        workspaces_qs = WorkspaceService().list_workspaces(auth_context)
        if not include_inactive:
            workspaces_qs = workspaces_qs.filter(is_active=True)

        workspaces = [
            {
                "id": str(workspace.id),
                "name": workspace.name,
                "description": workspace.description,
            }
            for workspace in workspaces_qs
        ]

        return ToolResult.ok({"workspaces": workspaces, "count": len(workspaces)})

    # ------------------------------------------------------------------
    # workspace.resolve_references (issue #17)
    # ------------------------------------------------------------------

    def _handle_workspace_resolve_references(
        self, *, params: dict[str, Any], auth_context: AuthContext, api_key: str
    ) -> ToolResult:
        """workspace.resolve_references — batch-resolve local uid references.

        Issue #17: coding agents (Claude Code, Cursor) and CI gates hold
        human-readable ids from commit messages and prompts, not UUIDs.
        This is the one-call lookup: a list of references, the entities
        that matched, and the ones that did not.

        Resolves strictly within the given workspace: the dispatcher gate
        has already narrowed the caller's roles to it (``workspace_id``
        is required in the schema, same class as
        ``traceability.query_links``), and the resolver service adds the
        tenant fence, so an id from another workspace or tenant lands in
        ``not_found`` instead of leaking. Unknown or malformed ids are
        data, not protocol errors: they go to ``not_found`` too.

        Validation follows the sibling workspace tools:
        ``references`` must be a list of at most
        ``_MAX_RESOLVE_REFERENCES`` strings.
        """
        workspace_id = require_uuid(params, "workspace_id")

        references_raw = params.get("references")
        if not isinstance(references_raw, list):
            raise ParameterError(
                "Parameter 'references' must be a list of artifact id strings."
            )
        if len(references_raw) > _MAX_RESOLVE_REFERENCES:
            raise ParameterError(
                f"Parameter 'references' accepts at most "
                f"{_MAX_RESOLVE_REFERENCES} entries, got {len(references_raw)}."
            )
        if any(not isinstance(entry, str) for entry in references_raw):
            raise ParameterError(
                "Every entry of 'references' must be a string artifact id."
            )

        from application.reference_resolver_service import ReferenceResolverService

        try:
            payload = ReferenceResolverService().resolve_references(
                workspace_id=workspace_id,
                references=list(references_raw),
                ctx=auth_context,
            )
        except NotFoundError as exc:
            return ToolResult.error("NOT_FOUND", str(exc))
        except PermissionDeniedError as exc:
            return ToolResult.error("PERMISSION_DENIED", str(exc))
        except ValidationError as exc:
            return ToolResult.error("VALIDATION_ERROR", str(exc))
        except Exception:
            logger.exception(
                "workspace.resolve_references failed for workspace=%s", workspace_id
            )
            # #697 (CWE-209): the logged traceback is for the operator; the
            # caller gets the canonical masked message.
            return ToolResult.error("INTERNAL_ERROR", "An internal error occurred.")

        return ToolResult.ok(payload)

    # ------------------------------------------------------------------
    # workspace.llm_system_prompt
    # ------------------------------------------------------------------

    def _handle_llm_system_prompt(
        self, *, params: dict[str, Any], auth_context: AuthContext, api_key: str
    ) -> ToolResult:
        """workspace.llm_system_prompt — render a natural-language system
        prompt for AI-agent session start.

        REQ-L2-MC-004 (Phase 2, Task 4): reuses ``_entity_counts``/
        ``_entity_lists`` (Tasks 1-2) rather than querying separately.
        Read-only — no audit entry (see class docstring).
        """
        workspace_id = require_uuid(params, "workspace_id")
        role = params.get("role", "")
        include_outdated = bool(params.get("include_outdated", False))

        # ADR-01 (#124): WorkspaceService.get_workspace sets the tenant context
        # and resolves through the tenant-scoped manager, so it is equivalent to
        # the previous explicit ``id=..., tenant_id=...`` filter — including the
        # "not found" message, which it raises verbatim as NotFoundError.
        from application.workspace_service import WorkspaceService

        try:
            workspace = WorkspaceService().get_workspace(workspace_id, auth_context)
        except NotFoundError:
            return ToolResult.error("NOT_FOUND", f"Workspace {workspace_id} not found")

        counts = self._entity_counts(
            workspace_id=workspace_id, tenant_id=auth_context.tenant_id, include_outdated=include_outdated
        )
        lists = self._entity_lists(
            workspace_id=workspace_id, tenant_id=auth_context.tenant_id, include_outdated=include_outdated
        )

        # TODO(future phase): once WorkspaceGoal exists, prepend the approved
        # goal here as the prompt's first sentence, per the design spec's
        # Phase 0.4/2.2 intent. Deliberately NOT implemented now — WorkspaceGoal
        # was descoped from Phase 0.

        # Issue #1997/#2030: the prompt used to be hardcoded German regardless
        # of the workspace language. Render its scaffolding from the S7 single
        # source of truth (explicit ai_language -> content language -> English).
        text = system_prompt_text(workspace_id)
        lines = [text["working_on"].format(project=workspace.name)]
        if role:
            lines.append(text["role"].format(role=role))
        lines.append("")
        lines.append(text["active_requirements"])
        for req in lists["requirements_list"][:20]:  # cap list length defensively regardless of token-budget truncation
            lines.append(f"- [{req.get('level', '?')}] {req['title']} (status: {req['status']})")
        lines.append("")
        lines.append(text["architecture"])
        for ae in lists["architecture_list"][:20]:
            lines.append(f"- {ae['name']} (type: {ae.get('type', '?')}, status: {ae['status']})")
        lines.append("")
        lines.append(
            f"{text['test_coverage']}\n{counts['tests']['pass']} pass, {counts['tests']['fail']} fail"
        )

        prompt_text = "\n".join(lines)
        budget = _get_context_token_budget(workspace, "normal")
        if budget is not None and len(prompt_text) // 4 > budget:
            prompt_text = prompt_text[: budget * 4] + "\n... (truncated)"

        return ToolResult.ok({"system_prompt": prompt_text})

    # ------------------------------------------------------------------
    # context.test_coverage
    # ------------------------------------------------------------------

    def _handle_test_coverage(
        self, *, params: dict[str, Any], auth_context: AuthContext, api_key: str
    ) -> ToolResult:
        """context.test_coverage — TestCases verifying a Requirement + gaps.

        REQ-L2-MC-004 (Phase 2, Task 5). Read-only — no audit entry (see
        class docstring). ``include_outdated`` is forwarded to
        ``CoverageCalculator.get_coverage_data`` (default false: outdated
        Requirements/TestCases are excluded).
        """
        req_id_str = params.get("requirement_id")
        if not req_id_str:
            return ToolResult.error("VALIDATION_ERROR", "requirement_id is required")
        include_outdated = bool(params.get("include_outdated", False))

        # ADR-01 (#124): resolved via RequirementService, which sets the tenant
        # context and select_related("artifact") just like the previous inline
        # query. Outdated requirements resolve here on purpose — the old inline
        # query had no status filter either, so coverage_gaps could always be
        # asked about a soft-deleted Requirement. Since GH-443
        # ``get_requirement`` no longer hides them, so no extra flag is needed.
        from application.requirement_service import RequirementService

        try:
            requirement = RequirementService().get_requirement(
                UUID(str(req_id_str)), auth_context
            )
        except (NotFoundError, ValueError):
            return ToolResult.error("NOT_FOUND", f"Requirement {req_id_str} not found")

        from traceability.coverage_calculator import CoverageCalculator

        calc = CoverageCalculator()
        data = calc.get_coverage_data(
            requirement.artifact.workspace_id, include_outdated=include_outdated
        )
        entry = next(
            (e for e in data.entries if e.requirement_id == str(requirement.id)), None
        )

        if entry is None:
            return ToolResult.ok({"test_cases": [], "gaps": [str(requirement.id)]})
        return ToolResult.ok({
            "test_cases": entry.test_cases,
            "gaps": [] if entry.test_cases else [str(requirement.id)],
        })

    # ------------------------------------------------------------------
    # traceability.coverage
    # ------------------------------------------------------------------

    def _handle_workspace_coverage(
        self, *, params: dict[str, Any], auth_context: AuthContext, api_key: str
    ) -> ToolResult:
        """traceability.coverage — workspace-wide coverage summary (issue #410).

        Read-only (no audit entry). Wraps COMP-TE-003 ``CoverageCalculator``;
        ``workspace_id`` is required so the dispatch read-scoping gate narrows
        the caller's roles to that workspace before the query runs.

        #878 (Plan B B2-T2): ``kind`` selects the report. ``"verification"``
        (default) is the historical Requirement coverage — its payload stays
        byte-identical. ``"validation"`` reports StakeholderNeed validation
        coverage instead.
        """
        # ``kind`` is normalised the way ``traceability.vcrm`` normalises
        # ``format``: an explicit JSON ``null`` means "not set" (default
        # ``"verification"``) rather than an invalid value, and a string is
        # lowercased. Omitted / ``"verification"`` / ``None`` all reach the
        # identical verification path below.
        kind = params.get("kind")
        if kind is None:
            kind = "verification"
        elif isinstance(kind, str):
            kind = kind.lower()
        if not isinstance(kind, str) or kind not in ("verification", "validation"):
            return ToolResult.error(
                "VALIDATION_ERROR",
                "Parameter 'kind' must be one of: 'verification', 'validation'.",
            )

        workspace_id = require_uuid(params, "workspace_id")
        artifact_type = params.get("artifact_type")
        link_type = params.get("link_type")
        include_outdated = bool(params.get("include_outdated", False))

        from se_metrics.services import coverage_target_ratio
        from traceability.coverage_calculator import CoverageCalculator
        from traceability.exceptions import InvalidFilterError

        calculator = CoverageCalculator()
        try:
            if kind == "validation":
                validation = calculator.validation_coverage(
                    workspace_id, include_outdated=include_outdated
                )
                return ToolResult.ok(
                    {
                        "kind": "validation",
                        "total": validation.total,
                        "covered": validation.covered,
                        "percentage": validation.percentage,
                        "uncovered_need_ids": validation.uncovered,
                    }
                )
            report = calculator.coverage(
                workspace_id,
                artifact_type=artifact_type,
                link_type=link_type,
                include_outdated=include_outdated,
                # #2331: same target resolution as the REST coverage report, so
                # the two transports cannot disagree about the traffic light.
                target_ratio=coverage_target_ratio(str(workspace_id)),
            )
        except InvalidFilterError as exc:
            return ToolResult.error("VALIDATION_ERROR", str(exc))
        return ToolResult.ok(report.to_dict())

    # ------------------------------------------------------------------
    # traceability.vcrm
    # ------------------------------------------------------------------

    def _handle_vcrm(
        self, *, params: dict[str, Any], auth_context: AuthContext, api_key: str
    ) -> ToolResult:
        """traceability.vcrm — VCRM export for a workspace (issue #410).

        Read-only. ``format="json"`` (default) returns the matrix rows;
        ``format="csv"`` returns the mandatory CSV export as a string.
        #1977: ``include_outdated`` defaults to false (coverage parity);
        true selects the legacy all-rows audit/compliance mode and is
        forwarded to both export paths.
        """
        workspace_id = require_uuid(params, "workspace_id")
        fmt = str(params.get("format", "json")).lower()
        if fmt not in ("json", "csv"):
            return ToolResult.error(
                "VALIDATION_ERROR", "Parameter 'format' must be 'json' or 'csv'."
            )
        include_outdated = bool(params.get("include_outdated", False))

        from traceability.vcrm_report_generator import VCRMReportGenerator

        generator = VCRMReportGenerator()
        try:
            if fmt == "csv":
                csv_text = generator.export_vcrm_csv(
                    workspace_id, include_outdated=include_outdated
                )
                # Data rows = every line after the header row.
                row_count = max(len(csv_text.splitlines()) - 1, 0)
                return ToolResult.ok(
                    {"format": "csv", "row_count": row_count, "csv": csv_text}
                )
            matrix = generator.generate_vcrm(
                workspace_id, include_outdated=include_outdated
            )
        except NotFoundError as exc:
            return ToolResult.error("NOT_FOUND", str(exc))

        payload = matrix.to_dict()
        payload["row_count"] = len(matrix.rows)
        return ToolResult.ok(payload)

    # ------------------------------------------------------------------
    # context.change_impact
    # ------------------------------------------------------------------

    #: entity_type -> model class, for anchor resolution in
    #: ``_handle_change_impact``/``_resolve_change_impact_candidates``.
    _CHANGE_IMPACT_ENTITY_TYPES = (
        "Requirement",
        "ArchitectureElement",
        "TestCase",
        "StakeholderNeed",
    )

    def _handle_change_impact(
        self, *, params: dict[str, Any], auth_context: AuthContext, api_key: str
    ) -> ToolResult:
        """context.change_impact — entities potentially affected by a change.

        REQ-L2-MC-004 (Phase 2, Task 6). Read-only — no audit entry (see
        class docstring). Gathers upstream+downstream TraceLink neighbours
        of the given entity, plus (for an ArchitectureElement anchor) its
        direct decomposition children — that hierarchy is a plain FK tree
        (``ArchitectureElement.parent``/``children``), NOT expressed via
        TraceLinks. The synthesized neighbour below is labelled 'decomposes'
        so its link_type names a type that still exists; this is a distinct
        source from the real ArchitectureElement/ArchitectureElement
        'decomposes' TraceLinks that DO exist now — ``icd.traceability_
        connector.TraceabilityConnector.link_to_architecture`` writes one
        per ICD (the migrated retired-realizes key,
        link_types.builtin.LEGACY_LINK_TYPE_MAPPING), source
        ArchitectureElement -> target ArchitectureElement, representing the
        ICD contract between them. Those ICD links are real TraceLinks, so
        the upstream+downstream trace walk above already picks them up
        alongside true decomposition hierarchy — an accepted consequence of
        the retired-realizes -> 'decomposes' mapping (Task 17), not
        something this handler special-cases.
        The LLM adapter (mock by default) then annotates each candidate with
        a rough affected/rationale verdict against ``change_description``;
        that step degrades gracefully (never raises) so an LLM outage still
        returns the raw candidate list with a neutral default annotation.
        """
        entity_id_str = params.get("entity_id")
        entity_type = params.get("entity_type")
        change_description = params.get("change_description", "") or ""
        include_outdated = bool(params.get("include_outdated", False))

        if not entity_id_str or not entity_type:
            return ToolResult.error(
                "VALIDATION_ERROR", "entity_id and entity_type are required"
            )
        try:
            entity_id = UUID(str(entity_id_str))
        except (ValueError, AttributeError):
            return ToolResult.error(
                "VALIDATION_ERROR", f"'{entity_id_str}' is not a valid UUID"
            )

        if entity_type not in self._CHANGE_IMPACT_ENTITY_TYPES:
            return ToolResult.error(
                "VALIDATION_ERROR",
                f"Parameter 'entity_type' must be one of "
                f"{sorted(self._CHANGE_IMPACT_ENTITY_TYPES)}.",
            )

        # R2S-003: the persistence query and the TenantContext arming now
        # live in Layer 2 (application.change_impact_service). Both flag
        # paths use the same tenant-scoped query; a missing anchor keeps the
        # exact former NOT_FOUND mapping.
        if service_backed_queries_enabled():
            entity = self._change_impact.get_anchor(
                entity_type, entity_id, tenant_id=auth_context.tenant_id
            )
        else:
            entity = legacy_get_anchor(
                entity_type, entity_id, tenant_id=auth_context.tenant_id
            )
        if entity is None:
            return ToolResult.error(
                "NOT_FOUND", f"{entity_type} {entity_id} not found"
            )

        raw_neighbors = self._gather_change_impact_neighbors(
            entity, entity_type, tenant_id=auth_context.tenant_id
        )

        candidates = self._resolve_change_impact_candidates(
            raw_neighbors, tenant_id=auth_context.tenant_id
        )

        if not include_outdated:
            candidates = [c for c in candidates if not c["outdated"]]

        affected_entities = self._rank_change_impact_candidates(
            candidates, change_description
        )

        return ToolResult.ok({
            "affected_entities": affected_entities,
            "change_description": change_description,
        })

    def _gather_change_impact_neighbors(
        self, entity: Any, entity_type: str, *, tenant_id: UUID
    ) -> list[dict[str, Any]]:
        """Collect the raw neighbour set of an anchor entity.

        REQ-L2-MC-004 (Phase 2, Task 6): upstream+downstream TraceLink
        neighbours, plus (for an ArchitectureElement anchor) its direct
        decomposition children — that hierarchy is a plain FK tree
        (``ArchitectureElement.parent``/``children``), NOT expressed via
        TraceLinks. The synthesized child below is labelled 'decomposes' so its
        link_type names a type that still exists; this is a distinct source
        from the real ArchitectureElement/ArchitectureElement 'decomposes'
        TraceLinks that DO exist now — ``icd.traceability_
        connector.TraceabilityConnector.link_to_architecture`` writes one
        per ICD (the migrated retired-realizes key,
        link_types.builtin.LEGACY_LINK_TYPE_MAPPING), source
        ArchitectureElement -> target ArchitectureElement, representing the
        ICD contract between them. Those ICD links are real TraceLinks, so
        the upstream+downstream trace walk here already picks them up
        alongside true decomposition hierarchy — an accepted consequence of
        the retired-realizes -> 'decomposes' mapping (Task 17), not
        something this handler special-cases.
        """
        from link_types.catalog import normalize_artifact_type
        from traceability.services import query as te_query

        raw_neighbors: list[dict[str, Any]] = []
        for direction in ("upstream", "downstream"):
            for neighbor in te_query(
                artifact_id=entity.artifact_id, direction=direction, transitive=False
            ):
                raw_neighbors.append({
                    "artifact_id": neighbor.entity_id,
                    # neighbor.entity_type is the raw Artifact.artifact_type
                    # column, which for TestCase carries a "TestCase:<type>"
                    # sub-type suffix (see traceability.types.normalize_
                    # artifact_type) -- normalize it so grouping/lookup below
                    # matches the plain entity-type keys the rest of this
                    # module uses ("TestCase", not "TestCase:Unit").
                    "entity_type": normalize_artifact_type(neighbor.entity_type),
                    "link_type": neighbor.link_type,
                    "relation": direction,
                })

        if entity_type == "ArchitectureElement":
            # R2S-003: FK-children query moved to Layer 2; both flag paths
            # produce the identical synthetic ``decomposes`` neighbour DTOs.
            if service_backed_queries_enabled():
                child_neighbors = self._change_impact.decomposition_children(
                    entity.id, tenant_id=tenant_id
                )
            else:
                child_neighbors = legacy_decomposition_children(
                    entity.id, tenant_id=tenant_id
                )
            raw_neighbors.extend(child_neighbors)

        return raw_neighbors

    def _resolve_change_impact_candidates(
        self, raw_neighbors: list[dict[str, Any]], *, tenant_id: UUID
    ) -> list[dict[str, Any]]:
        """Bulk-resolve each raw neighbour's business id/title/outdated flag.

        ``raw_neighbors`` entries carry an Artifact id (``artifact_id``) —
        the TraceLink graph's native identifier (see
        ``traceability.query_engine.QueryEngine``) — which is resolved here
        to the caller-facing business-entity id (Requirement/ArchitectureElement/
        TestCase/StakeholderNeed .id), mirroring
        ``CoverageCalculator.get_coverage_data``'s ``artifact_id -> id`` map.

        Datenmodell-Konsolidierung Phase 1: every neighbour type is resolved
        the same way now — through ``WorkflowItemState``
        (``workflow.services.outdated_item_ids``), falling back to the (now
        write-once, frozen-at-creation) ``status`` column only for
        Requirement/TestCase/StakeholderNeed rows never wired into one
        (ArchitectureElement never had a ``status`` column, so it needs no
        fallback). Neighbour types this tool does not resolve business
        ids/titles for (e.g. Adr, Diagram) are still surfaced — with the raw
        artifact id as ``id``, ``title=None`` and ``outdated=False`` — so the
        trace graph is never silently truncated.
        """
        by_type: dict[str, list[dict[str, Any]]] = {}
        for neighbor in raw_neighbors:
            by_type.setdefault(neighbor["entity_type"], []).append(neighbor)

        resolved: list[dict[str, Any]] = []

        # R2S-003: mirrored-type resolution queries moved to Layer 2. The
        # tuple preserves the former dict insertion order (Requirement,
        # TestCase, StakeholderNeed) so the emitted list order is unchanged.
        for type_name in ("Requirement", "TestCase", "StakeholderNeed"):
            neighbors = by_type.pop(type_name, [])
            if not neighbors:
                continue
            if service_backed_queries_enabled():
                resolved.extend(
                    self._change_impact.resolve_mirrored_neighbors(
                        neighbors, type_name
                    )
                )
            else:
                resolved.extend(
                    legacy_resolve_mirrored_neighbors(neighbors, type_name)
                )

        arch_neighbors = by_type.pop("ArchitectureElement", [])
        if arch_neighbors:
            if service_backed_queries_enabled():
                resolved.extend(
                    self._change_impact.resolve_architecture_neighbors(
                        arch_neighbors, tenant_id=tenant_id
                    )
                )
            else:
                resolved.extend(
                    legacy_resolve_architecture_neighbors(
                        arch_neighbors, tenant_id=tenant_id
                    )
                )

        for type_name, neighbors in by_type.items():
            for neighbor in neighbors:
                resolved.append({
                    "id": str(neighbor["artifact_id"]),
                    "entity_type": type_name,
                    "title": None,
                    "link_type": neighbor["link_type"],
                    "relation": neighbor["relation"],
                    "outdated": False,
                })

        return resolved

    # R2S-003: ``_resolve_mirrored_change_impact_neighbors`` and
    # ``_resolve_architecture_change_impact_neighbors`` moved to Layer 2
    # (application.change_impact_service). Their former persistence queries
    # and DTO assembly are now owned by that service; the two flag paths
    # above call it directly.

    def _rank_change_impact_candidates(
        self, candidates: list[dict[str, Any]], change_description: str
    ) -> list[dict[str, Any]]:
        """LLM-assisted ranking/annotation of trace-linked candidates.

        Never raises — any provider/parse failure falls back to the
        unannotated candidate list (``likely_affected=True``, empty
        ``rationale``) so this read-only tool always returns the real trace
        graph even if the LLM step is degraded or misconfigured.
        """
        if not candidates:
            return []

        from application.ai_derivation_service import AiDerivationService

        prompt = _CHANGE_IMPACT_PROMPT_TEMPLATE.format(
            change_description=change_description or "(no description given)",
            candidates_json=json.dumps([
                {
                    "id": c["id"],
                    "entity_type": c["entity_type"],
                    "title": c["title"],
                    "link_type": c["link_type"],
                    "relation": c["relation"],
                }
                for c in candidates
            ]),
        )
        context = {"candidates": [{"id": c["id"]} for c in candidates]}

        annotations: dict[str, dict[str, Any]] = {}
        try:
            raw = _complete_change_impact(prompt, context=context)
            parsed = AiDerivationService._parse_json_list(raw)
            annotations = {
                entry["id"]: entry
                for entry in parsed
                if isinstance(entry, dict) and entry.get("id")
            }
        except Exception:
            logger.warning(
                "context.change_impact: LLM ranking failed/unparseable, "
                "returning unannotated candidates.",
                exc_info=True,
            )

        return [
            {
                "id": c["id"],
                "entity_type": c["entity_type"],
                "title": c["title"],
                "link_type": c["link_type"],
                "relation": c["relation"],
                "likely_affected": annotations.get(c["id"], {}).get(
                    "likely_affected", True
                ),
                "rationale": annotations.get(c["id"], {}).get("rationale", ""),
            }
            for c in candidates
        ]

    def _recent_changes(
        self, *, workspace_id: UUID, tenant_id: UUID, limit: int = 10
    ) -> list[dict[str, Any]]:
        """Return the most recent workflow transitions across all item types.

        REQ-L2-MC-004 (Phase 2, Task 3): ``depth=full`` field. ADR-01 (#124):
        the queries now live in ``application.workspace_context_service``; this
        stays as a thin adapter so the tool's call sites are unchanged.
        """
        return workspace_context_service.recent_changes(
            workspace_id=workspace_id, tenant_id=tenant_id, limit=limit
        )

    def _truncate_to_budget(
        self, context_data: dict[str, Any], budget: int | None
    ) -> dict[str, Any]:
        """Soft-truncate *context_data* under *budget* tokens — never raises.

        REQ-L2-MC-004 (Phase 2, Task 3): rough token estimate (1 token ~= 4
        chars of the JSON-serialized payload). If over budget, drop the
        most expensive list-shaped keys first, re-checking after each drop,
        until under budget or nothing left to drop.
        """
        import json

        if budget is None:
            return context_data

        serialized = json.dumps(context_data, default=str)
        if len(serialized) // 4 <= budget:
            return context_data

        trimmed = dict(context_data)
        for list_key in ("tests_list", "architecture_list", "requirements_list", "recent_changes"):
            if len(json.dumps(trimmed, default=str)) // 4 <= budget:
                break
            trimmed.pop(list_key, None)
        return trimmed

    def _entity_counts(
        self, *, workspace_id: UUID, tenant_id: UUID, include_outdated: bool
    ) -> dict[str, Any]:
        """Return per-entity-type counts for ``workspace.get_context`` depth.

        REQ-L2-MC-004 (Phase 2, Task 1). ADR-01 (#124): the aggregation itself
        now lives in ``application.workspace_context_service``; this stays as a
        thin adapter so the tool's call sites are unchanged.
        """
        return workspace_context_service.entity_counts(
            workspace_id=workspace_id,
            tenant_id=tenant_id,
            include_outdated=include_outdated,
        )

    def _entity_lists(
        self, *, workspace_id: UUID, tenant_id: UUID, include_outdated: bool
    ) -> dict[str, Any]:
        """Return lightweight per-item lists for ``depth in ("normal", "full")``.

        REQ-L2-MC-004 (Phase 2, Task 2). ADR-01 (#124): the aggregation itself
        now lives in ``application.workspace_context_service``; this stays as a
        thin adapter so the tool's call sites are unchanged.
        """
        return workspace_context_service.entity_lists(
            workspace_id=workspace_id,
            tenant_id=tenant_id,
            include_outdated=include_outdated,
        )

    # ------------------------------------------------------------------
    # context.query / context.related (Issue #377, context_graph Task 7)
    #
    # Both read-only -- neither is in tool_registry.py's
    # _WRITE_TOOL_PREFIXES, no editor role required, no write_mcp_audit call
    # (matches context.test_coverage/context.change_impact above, per this
    # class's own docstring convention for read-only tools).
    # ------------------------------------------------------------------

    def _handle_context_query(
        self, *, params: dict[str, Any], auth_context: AuthContext, api_key: str
    ) -> ToolResult:
        from application.base import NotFoundError, ValidationError
        from application.context_service import get_context

        artifact_id = require_uuid(params, "artifact_id")
        depth = int(params.get("depth", 2) or 2)
        include = params.get("include")
        max_nodes = int(params.get("max_nodes", 50) or 50)

        try:
            result = get_context(
                artifact_id, auth_context, depth=depth, include=include, max_nodes=max_nodes
            )
        except NotFoundError as exc:
            return ToolResult.error("NOT_FOUND", str(exc))
        except ValidationError as exc:
            return ToolResult.error("VALIDATION_ERROR", str(exc))

        return ToolResult.ok({
            "artifact": result.artifact,
            "upstream": [n.__dict__ for n in result.upstream],
            "downstream": [n.__dict__ for n in result.downstream],
            "semantic": [s.__dict__ for s in result.semantic],
            "open_risks": [
                {**r, "id": str(r["id"])} for r in result.open_risks
            ],
            "open_issues": [
                {**i, "id": str(i["id"])} for i in result.open_issues
            ],
            "stale": result.stale,
            "generated_at": result.generated_at,
            "truncated": result.truncated,
        })

    def _handle_context_related(
        self, *, params: dict[str, Any], auth_context: AuthContext, api_key: str
    ) -> ToolResult:
        from application.base import NotFoundError, ValidationError
        from application.context_service import get_related

        artifact_id = require_uuid(params, "artifact_id")
        edge_kinds = params.get("edge_kinds")
        min_confidence = float(params.get("min_confidence", 0.5) or 0.5)
        scope = params.get("scope", "workspace") or "workspace"
        limit = int(params.get("limit", 10) or 10)

        try:
            result = get_related(
                artifact_id,
                auth_context,
                edge_kinds=edge_kinds,
                min_confidence=min_confidence,
                limit=limit,
                scope=scope,
            )
        except NotFoundError as exc:
            return ToolResult.error("NOT_FOUND", str(exc))
        except ValidationError as exc:
            # Covers UnsupportedScopeError (subclass) -- scope='tenant' is
            # rejected with a clear error, never silently coerced to
            # 'workspace' (§11.8-adjacent decision, see the schema
            # description above).
            return ToolResult.error("VALIDATION_ERROR", str(exc))

        return ToolResult.ok({
            "related": [r.__dict__ for r in result.related],
            "scope": result.scope,
            "truncated": result.truncated,
        })


__all__ = ["CrossCuttingToolGroup"]
