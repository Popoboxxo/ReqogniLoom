"""Schema data for :class:`CrossCuttingToolGroup` (COMP-MC-006).

Extracted from ``cross_cutting.py`` (Option F1) so the published MCP
``inputSchema`` declarations live in a dedicated data module while the
handlers stay in ``cross_cutting.py``. This module never imports
``cross_cutting`` -- the dependency points one way.
"""
from __future__ import annotations

from typing import Any

# R3.2: the batch size is the service's constant, so the advertised MCP schema
# and the enforced limit cannot drift apart.
from application.bulk_update_service import MAX_ENTRIES, MAX_TRANSITION_IDS
from application.search_service import SEARCHABLE_ARTIFACT_TYPES
from mcp_server.tools.artifact_lifecycle import ARTIFACT_LIFECYCLE_SCHEMAS

#: Upper bound for ``workspace.resolve_references``' ``references`` list
#: (issue #17). The natural consumers — a commit-message CI gate, a prompt's
#: ``@REQ-...`` mentions, a small batch of ids — hold a handful of references,
#: and one ``uid__in`` query per entity type is issued per call, so an
#: unbounded list would turn a lookup into a table scan vector. Mirrors the
#: explicit page-size/page bounds the other workspace-scoped read tools
#: enforce (``_MAX_LIMIT = 100`` in SearchService, ``MAX_WORKSPACE_LINKS_-
#: PAGE_SIZE`` for ``traceability.query_links``).
_MAX_RESOLVE_REFERENCES = 50


_TOOL_SCHEMAS: list[dict[str, Any]] = [
    {
        "name": "traceability.query",
        "description": (
            "Return the upstream/downstream TraceLink graph for an artifact. "
            "Pass 'artifact_id' (canonical); 'entity_id' and 'source_id' are "
            "accepted aliases (issue #2731). Both the business-entity id and "
            "the backing artifact id are resolved to the Artifact, so either "
            "spelling of the id works."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "artifact_id": {
                    "type": "string",
                    "description": (
                        "UUID of the artifact (preferred name). A business-entity "
                        "id (e.g. Requirement.id) and a backing Artifact id both "
                        "resolve to the Artifact."
                    ),
                },
                "entity_id": {
                    "type": "string",
                    "description": "Alias for 'artifact_id' (issue #2731).",
                },
                "source_id": {
                    "type": "string",
                    "description": (
                        "Alias for 'artifact_id' (issue #2731); useful when the id "
                        "was copied from a link's 'source_id'."
                    ),
                },
                "direction": {
                    "type": "string",
                    "enum": ["upstream", "downstream", "both"],
                    "description": "Traversal direction (default 'both').",
                },
            },
            "required": [],
            "anyOf": [
                {"required": ["artifact_id"]},
                {"required": ["entity_id"]},
                {"required": ["source_id"]},
            ],
            "examples": [
                {
                    "artifact_id": "00000000-0000-0000-0000-000000000000",
                    "direction": "both",
                },
                {
                    "entity_id": "00000000-0000-0000-0000-000000000000",
                },
            ],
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
            "Execution requires workspace write access: authorized human "
            "REST/UI sessions and supported agent/API-key producer contexts "
            "may trigger it, while suggestion acceptance/rejection remains "
            "human-only. No pgvector/embedding search is performed. The "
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
            "not owned by the polling caller). Status polling is "
            "caller-bound: the dispatch records tenant + dispatching "
            "user_id, and a foreign tenant or different caller receives "
            "the same 'not_found' response as an unknown task_id (ADR-03, "
            "no existence leak). Polling never re-runs the computation or "
            "creates a second job."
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
                "status": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Optional workflow status filter (e.g. ['draft','approved']).",
                },
                "owner_id": {"type": "string", "description": "Optional owner/reporter UUID filter."},
                "created_after": {"type": "string", "description": "Optional ISO datetime lower bound for creation time."},
                "created_before": {"type": "string", "description": "Optional ISO datetime upper bound for creation time."},
                "modified_after": {"type": "string", "description": "Optional ISO datetime lower bound for modified time."},
                "modified_before": {"type": "string", "description": "Optional ISO datetime upper bound for modified time."},
                "has_links": {"type": "boolean", "description": "Optional trace-link presence filter."},
            },
            "required": ["query"],
        },
    },
    {
        "name": "artifact.find_similar",
        "description": (
            "Find similar/possibly duplicate existing artifacts by vector "
            "similarity (generic). Use during authoring/review to detect "
            "near-duplicates before creating or updating an artifact. "
            "Accepts either an existing artifact_id or free text "
            "(title/description/query_text). Returns ranked hits in the same "
            "workspace with relevance_score in [0,1], is_possible_duplicate "
            "flag, and best-effort related_memory decisions when available. "
            "Degrades gracefully when embeddings/index are unavailable "
            "(no fabricated hits)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "workspace_id": {"type": "string", "description": "UUID of the workspace (required)."},
                "artifact_id": {"type": "string", "description": "Existing artifact UUID to compare (edit flow)."},
                "exclude_artifact_id": {"type": "string", "description": "Artifact UUID to exclude from results."},
                "query_text": {"type": "string", "description": "Free-form text to compare."},
                "title": {"type": "string", "description": "Draft title to compare (create flow)."},
                "description": {"type": "string", "description": "Draft description to compare."},
                "artifact_type": {"type": "string", "description": "Optional artifact type filter (e.g. Requirement, TestCase, Risk)."},
                "limit": {"type": "integer", "description": "Max results (default 10, max 50)."},
                "min_score": {"type": "number", "minimum": 0, "maximum": 1, "description": "Relevance floor [0,1] (default 0.35)."},
                "duplicate_threshold": {"type": "number", "minimum": 0, "maximum": 1, "description": "Score at/above which hit is marked possible duplicate (default 0.85)."},
                "include_memory": {"type": "boolean", "description": "Include best-effort related memory decisions (default true)."},
            },
            "required": ["workspace_id"],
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
            "``artifact_id`` is accepted as an alias for ``entity_id`` "
            "(issue #2731) and resolves the entity through its backing "
            "artifact; ``entity_type`` accepts the aliases "
            "``artifact_type``/``type``. "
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
                        "backing artifact_id (use 'artifact_id' for that)."
                    ),
                },
                "artifact_id": {
                    "type": "string",
                    "description": (
                        "Alias for 'entity_id' (issue #2731) carrying the "
                        "BACKING Artifact UUID instead; the handler resolves "
                        "the entity through its artifact relation."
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
                "artifact_type": {
                    "type": "string",
                    "enum": [
                        "Requirement",
                        "ArchitectureElement",
                        "TestCase",
                        "StakeholderNeed",
                    ],
                    "description": (
                        "Alias for 'entity_type' (issue #2731). PascalCase and "
                        "case-sensitive — 'requirement' is rejected."
                    ),
                },
                "type": {
                    "type": "string",
                    "enum": [
                        "Requirement",
                        "ArchitectureElement",
                        "TestCase",
                        "StakeholderNeed",
                    ],
                    "description": (
                        "Alias for 'entity_type' (issue #2731). PascalCase and "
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
            "required": [],
            "allOf": [
                {
                    "anyOf": [
                        {"required": ["entity_id"]},
                        {"required": ["artifact_id"]},
                    ]
                },
                {
                    "anyOf": [
                        {"required": ["entity_type"]},
                        {"required": ["artifact_type"]},
                        {"required": ["type"]},
                    ]
                },
            ],
            "examples": [
                {
                    "entity_id": "00000000-0000-0000-0000-000000000000",
                    "entity_type": "Requirement",
                    "change_description": "Rename the field for clarity",
                },
                {
                    "artifact_id": "00000000-0000-0000-0000-000000000000",
                    "type": "Requirement",
                    "change_description": "Rename the field for clarity",
                },
            ],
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
_TOOL_SCHEMAS = [*_TOOL_SCHEMAS, *ARTIFACT_LIFECYCLE_SCHEMAS]

__all__ = [
    "MAX_ENTRIES",
    "MAX_TRANSITION_IDS",
    "SEARCHABLE_ARTIFACT_TYPES",
    "_MAX_RESOLVE_REFERENCES",
    "_TOOL_SCHEMAS",
]
