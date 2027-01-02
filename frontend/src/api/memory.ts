/**
 * ARCH-L1-001 ReactFrontend — Unified AI memory API (RFC #1002, PR D).
 *
 * Wraps the full REST surface introduced/unified by RFC #1002 PRs A–C
 * (`backend/memory/memory_rest.py`, wired in `backend/rest_api/urls.py`):
 *
 *   GET|POST /workspaces/{ws}/memory/entries/     list / create (workspace scope)
 *   GET      /workspaces/{ws}/memory/search/      semantic search
 *   POST     /workspaces/{ws}/memory/ask/         natural-language question (#1155 A1)
 *   GET      /workspaces/{ws}/memory/digest/      consolidated digest (F6)
 *   GET|DELETE /memory/entries/{entry_id}/        detail / forget
 *   POST     /memory/entries/{entry_id}/promote/  user -> workspace promote
 *   GET|POST /artifacts/{artifact_id}/memory/     artifact-scoped list / create
 *   GET      /artifacts/{artifact_id}/memory/digest/  artifact digest (F6)
 *   GET|DELETE /memory/me/                        own user-scoped overview / purge
 *   GET      /system/memory/workspaces/           System-Admin workspace overview
 *   DELETE   /system/memory/workspaces/{ws}/      System-Admin workspace purge
 *   GET      /system/memory/entries/              System-Admin entry list
 *   GET      /system/memory/projection/           System-Admin PCA projection
 *   GET      /system/memory/entries/export/       System-Admin DSGVO export
 *   GET      /admin/health/                       shared health snapshot (memory row)
 *
 * Every entry/list/search response carries the ``backend`` + ``degraded``
 * envelope (RFC #1002 F9), so "the backend is down" is distinguishable from
 * "nothing is remembered" — this client preserves both fields on every type
 * that can carry them.
 *
 * Write path note: the REST surface has no user-scope create endpoint.
 * `POST /workspaces/{ws}/memory/entries/` always writes workspace scope and
 * `POST /artifacts/{id}/memory/` always writes artifact scope (see the two
 * views' `MemoryEntryService().write(...)` calls in `memory_rest.py`); user-
 * scope rows are written by agents/MCP. The UI therefore offers Team and
 * Artefakt in the add-fact dialog.
 *
 * Ask path note (RFC #1002 #1155 Aspekt 1): `POST /workspaces/{ws}/memory/ask/`
 * is the natural-language surface. It is WRITE-gated on the REST side even
 * though it only reads, because it drives the backend's generative engine;
 * sending `artifact_id` retargets the question to that artifact's scope (the
 * service resolves the owning workspace itself), so the workspace path segment
 * is required either way. The answer carries the same F9 envelope as the other
 * reads — `degraded` + `detail` mean "the engine could not answer", which is
 * deliberately not the same state as an empty `answer`.
 */

import { apiClient } from "./client";
import type { UUID } from "../types";

// ---------------------------------------------------------------------------
// Types
// ---------------------------------------------------------------------------

/** The three memory tiers (backend `MemoryEntryService.VALID_SCOPES`). */
export type MemoryScope = "user" | "workspace" | "artifact";

/** Scope vocabulary of the System-Admin visualization surface. */
export type SystemMemoryVizScope = "workspace" | "global";

export type MemoryOwnerType = "workspace" | "user";

/** Canonical view of one consolidated memory entry (`MemoryEntryView`). */
export interface MemoryEntry {
  entry_id: string;
  content: string;
  scope: MemoryScope;
  workspace_id: string | null;
  user_id: string | null;
  artifact_id: string | null;
  entity_type: string;
  contributor_user_id: string | null;
  source_event_id: string | null;
  source_session_id: string | null;
  confidence: number;
  language: string;
  /** #2736: Honcho conclusion level (explicit/deductive/inductive/contradiction) */
  memory_level?: string | null;
  created_at: string | null;
  superseded_by: string | null;
  backend: string;
  degraded: boolean;
}

/** Shared `backend` + `degraded` envelope (RFC #1002 F9). */
export interface MemoryEnvelope {
  backend: string;
  degraded: boolean;
}

export interface MemoryEntryPage extends MemoryEnvelope {
  items: MemoryEntry[];
  total: number;
  page: number;
  page_size: number;
}

export interface MemorySearchResult extends MemoryEnvelope {
  items: MemoryEntry[];
  query: string;
  scopes: MemoryScope[];
  /** #2730: shared retrieval relevance contract. */
  min_score_applied?: number;
  no_reliable_match?: boolean;
  partial_index?: boolean;
  score_scale?: string;
}

export interface MemorySessionSummary {
  kind: "short" | "long";
  text: string;
  created_at: string | null;
}

export interface MemorySessionSummaries extends MemoryEnvelope {
  summaries: MemorySessionSummary[];
  detail?: string;
}

/**
 * Consolidated digest of one memory scope (RFC #1002 F6 / Phase 3).
 *
 * Unlike the entry/search envelopes this is not paginated: the LLM-written
 * `digest` is a single Markdown-ish text block, `generated_at` is its
 * ISO-8601 creation timestamp and `backend` names the provider that produced
 * it (`"honcho"` | `"pgvector"`). An empty `digest` means "nothing summarized
 * yet", which is a normal state, not an error.
 */
export interface MemoryDigest {
  digest: string;
  generated_at: string;
  backend: string;
  degraded: boolean;
}

/**
 * Reasoning levels `ask` accepts — the exact vocabulary of the backend's
 * `memory.backends.VALID_REASONING_LEVELS` (re-exported through
 * `application/memory_entry_service.py`), which itself mirrors `honcho-ai`'s
 * `peer.chat(reasoning_level=...)`. `undefined` means "let the backend decide",
 * so the UI offers one explicit default entry alongside these five.
 */
export type MemoryReasoningLevel = "minimal" | "low" | "medium" | "high" | "max";

/** All reasoning levels in ascending order. Mirrors `VALID_REASONING_LEVELS`. */
export const MEMORY_REASONING_LEVELS: readonly MemoryReasoningLevel[] = [
  "minimal",
  "low",
  "medium",
  "high",
  "max",
];

/**
 * Derivation states of the backend's `VALID_DERIVATION_STATUSES` (AP-B5.1,
 * #1155): "derived output exists" vs. "nothing derived yet" vs. "derivation
 * demonstrably failed" vs. "this backend cannot derive" vs. "cannot tell".
 * The same F9 discipline applied to the deriver rather than the store.
 */
export type MemoryDerivationStatus = "ok" | "none" | "failed" | "unsupported" | "unknown";

/** Caller-facing `ask` options: `query` is mandatory, the rest narrows scope/effort. */
export interface MemoryAskQuery {
  /** The free-text question; must not be blank (the backend rejects an empty one). */
  query: string;
  /** Ask one artifact's memory instead of the workspace's. */
  artifactId?: UUID;
  /** How much reasoning the engine may spend; omitted means the backend default. */
  reasoningLevel?: MemoryReasoningLevel;
}

/**
 * Ask body as the REST endpoint wants it (snake_case on the wire). Built by
 * {@link memoryApi.ask} from the camelCase {@link MemoryAskQuery}, so callers
 * never hand-write the wire names.
 */
export interface MemoryAskPayload {
  query: string;
  artifact_id?: UUID;
  reasoning_level?: MemoryReasoningLevel;
}

/**
 * Natural-language answer of one scope's memory (RFC #1002 #1155 Aspekt 1).
 *
 * Field-for-field the digest's sibling: `answer` is the engine-written body,
 * `generated_at` its ISO-8601 timestamp, `backend` the provider that produced
 * it. F9 keeps the two "no content" states apart — `degraded === true` means
 * the engine could not answer at all (no dialectic surface, unreachable,
 * unknown scope) and `detail` names the cause as `engine_error:<Exc>` /
 * `unknown_scope:<Exc>` without carrying user data, whereas `degraded ===
 * false` with an empty `answer` is a genuine "nothing to say".
 * `derivation_status` is optional: only a backend with a deriver reports it.
 */
export interface MemoryAnswer {
  answer: string;
  generated_at: string;
  backend: string;
  degraded: boolean;
  detail: string;
  derivation_status?: MemoryDerivationStatus;
}

export interface MemoryEvidenceAnswer extends MemoryAnswer {
  memory_entries?: MemoryEntry[];
  artifact_ids?: string[];
  artifact_hits?: Array<{
    id: string;
    artifact_type: string;
    title: string;
    relevance_score?: number;
    status?: string;
  }>;
  link_paths?: Array<{
    link_id: string;
    source_id: string;
    target_id: string;
    link_type: string;
    path: string[];
  }>;
  no_evidence?: boolean;
  /** Deterministic 0..1 confidence from top memory/artifact evidence (#2737). */
  confidence?: number;
  /** True when no evidence exists or evidence is below reliability threshold (#2737). */
  no_reliable_evidence?: boolean;
  context?: Array<{
    artifact_id: string;
    upstream?: Array<{ artifact_id: string; title?: string; link_type?: string }>;
    downstream?: Array<{ artifact_id: string; title?: string; link_type?: string }>;
    semantic?: Array<{ artifact_id: string; title?: string }>;
    open_risks?: unknown[];
    open_issues?: unknown[];
    stale?: boolean;
  }>;
}

/** `GET /memory/me/` overview; `entries` only present with `include_entries`. */
export interface MemorySelfOverview extends MemoryEnvelope {
  entry_count: number;
  last_updated_at: string | null;
  entries?: MemoryEntry[];
  total?: number;
  page?: number;
  page_size?: number;
}

/** Structured `memory` component of `GET /admin/health/`. */
export interface MemoryHealth {
  backend: string;
  ok: boolean;
  degraded: boolean;
  detail: string;
  status: string;
}

export interface MemoryListQuery {
  scope?: MemoryScope;
  artifact_id?: UUID;
  contributor_user_id?: UUID;
  q?: string;
  page?: number;
  page_size?: number;
}

export interface MemorySearchQuery {
  q: string;
  scope?: MemoryScope;
  artifact_id?: UUID;
  top_k?: number;
  source?: "facts" | "derived" | "all";
}

/** Create payload for the workspace/artifact write endpoints. */
export interface MemoryWritePayload {
  content: string;
  confidence?: number;
  change_reason?: string;
}

export interface MemoryPromotePayload {
  workspace_id?: UUID;
  target_scope?: "workspace";
  change_reason?: string;
}

export interface MemorySelfOverviewQuery {
  includeEntries?: boolean;
  page?: number;
  pageSize?: number;
}

/** One row of `GET /system/memory/workspaces/` (System-Admin overview). */
export interface WorkspaceMemoryOverviewRow {
  workspace_id: UUID;
  workspace_name: string;
  enabled: boolean;
  workspace_entry_count: number;
  user_entry_count: number;
  by_scope: { workspace: number; user: number; artifact: number };
  contributor_count: number;
  degraded: boolean;
  last_consolidated_at: string | null;
}

export interface WorkspaceMemoryDeleteResult {
  workspace_id: UUID;
  workspace_memory_deleted: number;
  artifact_memory_deleted: number;
  user_memory_deleted: number;
}

export interface MemorySystemEntryRow {
  id: string;
  content: string;
  created_at: string;
  confidence: number;
  owner_type: MemoryOwnerType;
  owner_id: string;
  owner_label: string;
}

export interface MemorySystemEntryPage extends MemoryEnvelope {
  results: MemorySystemEntryRow[];
  count: number;
  page: number;
  page_size: number;
}

export interface MemoryProjectionPoint {
  id: string;
  x: number;
  y: number;
  cluster_id: number;
  owner_type: MemoryOwnerType;
  owner_id: string;
  owner_label: string;
}

export interface MemoryProjection extends MemoryEnvelope {
  points: MemoryProjectionPoint[];
  sampled: boolean;
  sample_size: number;
  total_size: number;
  excluded_no_embedding: number;
}

export interface MemoryDerivationQueueHealth {
  supported: boolean;
  status: string;
  last_error: string | null;
  last_error_at: string | null;
  last_success_at: string | null;
  pending: number | null;
  in_progress: number | null;
  total: number | null;
  completed: number | null;
  processed?: number | null;
  errored?: number | null;
  depth?: number | null;
  error_rate?: number | null;
  error_class?: string | null;
  derivation_status?: string | null;
  thresholds?: Record<string, unknown>;
  breaches?: Record<string, unknown>;
  source?: string | null;
  detail?: string | null;
}

export interface MemoryArtifactIndexHealth {
  backend?: string;
  supported?: boolean;
  applicable?: boolean;
  complete?: boolean | null;
  exact?: boolean;
  indexed_count?: number | null;
  total_count?: number | null;
  missing_count?: number | null;
  extra_count?: number | null;
  drift_count?: number | null;
  drift?: boolean | null;
  sparse_ready?: boolean | null;
  last_reconcile_at?: string | null;
  last_reconcile_status?: string | null;
  partial_reason?: string | null;
  reasons?: string[];
  checked_at?: string;
  error?: string | null;
}

export interface MemoryRetryCapability {
  supported: boolean;
  reason?: string | null;
  backend?: string | null;
}

export interface MemoryDerivationSlo {
  derivation_status?: string;
  queue_status?: string;
  supported?: boolean;
  source?: string;
  backend?: string;
  last_success_at?: string | null;
  last_error_at?: string | null;
  last_error?: string | null;
  last_error_class?: string | null;
  queue_error_rate?: number | null;
  queue_depth?: number | null;
  queue_processed?: number | null;
  queue_errored?: number | null;
  queue_pending?: number | null;
  queue_in_progress?: number | null;
  queue_total?: number | null;
  queue_completed?: number | null;
  thresholds?: Record<string, unknown>;
  breaches?: Record<string, unknown>;
  detail?: string;
}

export interface MemoryDerivationHealth {
  backend: string;
  ok?: boolean;
  degraded: boolean;
  detail?: string | null;
  derivation_status?: string;
  consolidation: {
    by_source: Record<string, number>;
    total: number;
    last_consolidation_at: string | null;
  };
  queue: MemoryDerivationQueueHealth;
  derivation_slo?: MemoryDerivationSlo;
  artifact_index?: MemoryArtifactIndexHealth;
  retry?: {
    derivation?: MemoryRetryCapability;
    artifact_index?: MemoryRetryCapability;
  };
}

export interface MemoryRetryResponse {
  accepted: boolean;
  status: string;
  reason?: string;
  detail?: string;
  backend?: string;
}

export interface SystemMemoryEntryQuery {
  scope: SystemMemoryVizScope;
  workspaceId?: UUID;
  page?: number;
  pageSize?: number;
  q?: string;
}

export interface SystemMemoryProjectionQuery {
  scope: SystemMemoryVizScope;
  workspaceId?: UUID;
}

export interface SystemMemoryExport extends MemoryEnvelope {
  entries: MemorySystemEntryRow[];
  count: number;
  truncated: boolean;
}

// ---------------------------------------------------------------------------
// Helpers
// ---------------------------------------------------------------------------

/** Build a `?a=b&c=d` query string, dropping `undefined` and empty values. */
function buildQueryString(params: Record<string, string | number | undefined>): string {
  const search = new URLSearchParams();
  for (const [key, value] of Object.entries(params)) {
    if (value !== undefined && value !== "") {
      search.set(key, String(value));
    }
  }
  const qs = search.toString();
  return qs ? `?${qs}` : "";
}

interface RawHealthComponent {
  name?: string;
  status?: string;
  detail?: string;
  backend?: string;
  ok?: boolean;
  degraded?: boolean;
}

// ---------------------------------------------------------------------------
// Client
// ---------------------------------------------------------------------------

export const memoryApi = {
  // -- workspace scope ---------------------------------------------------

  /** GET /workspaces/{ws}/memory/entries/ — list live entries for the scope. */
  listWorkspaceEntries(workspaceId: UUID, query: MemoryListQuery = {}): Promise<MemoryEntryPage> {
    const qs = buildQueryString({
      scope: query.scope,
      artifact_id: query.artifact_id,
      contributor_user_id: query.contributor_user_id,
      q: query.q,
      page: query.page,
      page_size: query.page_size,
    });
    return apiClient.get<MemoryEntryPage>(`/workspaces/${workspaceId}/memory/entries/${qs}`);
  },

  /** POST /workspaces/{ws}/memory/entries/ — create a workspace-scoped fact. */
  createWorkspaceEntry(workspaceId: UUID, payload: MemoryWritePayload): Promise<MemoryEntry> {
    return apiClient.post<MemoryEntry>(`/workspaces/${workspaceId}/memory/entries/`, payload);
  },

  /** GET /workspaces/{ws}/memory/search/ — semantic search for one scope. */
  searchWorkspaceMemory(workspaceId: UUID, query: MemorySearchQuery): Promise<MemorySearchResult> {
    const qs = buildQueryString({
      q: query.q,
      scope: query.scope,
      artifact_id: query.artifact_id,
      top_k: query.top_k,
      source: query.source,
    });
    return apiClient.get<MemorySearchResult>(`/workspaces/${workspaceId}/memory/search/${qs}`);
  },

  /** GET /workspaces/{ws}/memory/sessions/{session_id}/summaries/ — session summaries. */
  getWorkspaceSessionSummaries(
    workspaceId: UUID,
    sessionId: string
  ): Promise<MemorySessionSummaries> {
    return apiClient.get<MemorySessionSummaries>(
      `/workspaces/${workspaceId}/memory/sessions/${encodeURIComponent(sessionId)}/summaries/`
    );
  },

  /** GET /workspaces/{ws}/memory/digest/ — consolidated workspace digest. */
  getWorkspaceDigest(workspaceId: UUID): Promise<MemoryDigest> {
    return apiClient.get<MemoryDigest>(`/workspaces/${workspaceId}/memory/digest/`);
  },

  /**
   * POST /workspaces/{ws}/memory/ask/ — answer a free-text question from one
   * scope's memory (RFC #1002 #1155 Aspekt 1).
   *
   * WRITE-gated on the REST side even though it only reads, and the response
   * is the one surface where `degraded` must never be collapsed into "no
   * answer": check `degraded`/`detail` before trusting `answer`.
   */
  sessionSummaries(
    workspaceId: UUID,
    sessionId: string
  ): Promise<{
    summaries: Array<{ kind: string; text: string; created_at: string | null }>;
    backend: string;
    degraded: boolean;
    detail: string;
  }> {
    return apiClient.get(
      `/workspaces/${workspaceId}/memory/sessions/${encodeURIComponent(sessionId)}/summaries/`
    );
  },

  workspaceSessionSummaries(workspaceId: UUID): Promise<{
    summaries: Array<{ kind: string; text: string; created_at: string | null }>;
    backend: string;
    degraded: boolean;
    detail: string;
  }> {
    return apiClient.get(`/workspaces/${workspaceId}/memory/workspace-summaries/`);
  },

  ask(workspaceId: UUID, query: MemoryAskQuery): Promise<MemoryAnswer> {
    const payload: MemoryAskPayload = { query: query.query };
    if (query.artifactId) payload.artifact_id = query.artifactId;
    if (query.reasoningLevel) payload.reasoning_level = query.reasoningLevel;
    return apiClient.post<MemoryAnswer>(`/workspaces/${workspaceId}/memory/ask/`, payload);
  },

  evidenceAsk(workspaceId: UUID, query: MemoryAskQuery): Promise<MemoryEvidenceAnswer> {
    const payload: MemoryAskPayload = { query: query.query };
    if (query.artifactId) payload.artifact_id = query.artifactId;
    if (query.reasoningLevel) payload.reasoning_level = query.reasoningLevel;
    return apiClient.post<MemoryEvidenceAnswer>(
      `/workspaces/${workspaceId}/memory/evidence-ask/`,
      payload
    );
  },

  // -- entry detail ------------------------------------------------------

  /** GET /memory/entries/{entry_id}/ — one entry's full provenance view. */
  getEntry(entryId: string): Promise<MemoryEntry> {
    return apiClient.get<MemoryEntry>(`/memory/entries/${entryId}/`);
  },

  /** DELETE /memory/entries/{entry_id}/ — forget one entry. */
  forgetEntry(entryId: string, changeReason?: string): Promise<{ deleted: boolean }> {
    const qs = buildQueryString({ change_reason: changeReason });
    return apiClient.delete<{ deleted: boolean }>(`/memory/entries/${entryId}/${qs}`);
  },

  /** POST /memory/entries/{entry_id}/promote/ — promote user -> workspace. */
  promoteEntry(entryId: string, payload: MemoryPromotePayload = {}): Promise<MemoryEntry> {
    return apiClient.post<MemoryEntry>(`/memory/entries/${entryId}/promote/`, payload);
  },

  // -- artifact scope ----------------------------------------------------

  /** GET /artifacts/{artifact_id}/memory/ — artifact-scoped entry list. */
  listArtifactMemory(
    artifactId: UUID,
    query: { q?: string; page?: number; page_size?: number } = {}
  ): Promise<MemoryEntryPage> {
    const qs = buildQueryString({
      q: query.q,
      page: query.page,
      page_size: query.page_size,
    });
    return apiClient.get<MemoryEntryPage>(`/artifacts/${artifactId}/memory/${qs}`);
  },

  /** GET /artifacts/{artifact_id}/memory/digest/ — consolidated artifact digest. */
  getArtifactDigest(artifactId: UUID): Promise<MemoryDigest> {
    return apiClient.get<MemoryDigest>(`/artifacts/${artifactId}/memory/digest/`);
  },

  /** POST /artifacts/{artifact_id}/memory/ — create an artifact-scoped fact. */
  createArtifactMemory(artifactId: UUID, payload: MemoryWritePayload): Promise<MemoryEntry> {
    return apiClient.post<MemoryEntry>(`/artifacts/${artifactId}/memory/`, payload);
  },

  // -- self service ------------------------------------------------------

  /** GET /memory/me/ — the caller's own user-scoped overview (+ entries). */
  getSelfOverview(query: MemorySelfOverviewQuery = {}): Promise<MemorySelfOverview> {
    const qs = buildQueryString({
      include_entries: query.includeEntries ? "true" : undefined,
      page: query.page,
      page_size: query.pageSize,
    });
    return apiClient.get<MemorySelfOverview>(`/memory/me/${qs}`);
  },

  /** DELETE /memory/me/ — purge all of the caller's own user-scoped memory. */
  deleteSelfMemory(): Promise<{ deleted: number }> {
    return apiClient.delete<{ deleted: number }>("/memory/me/");
  },

  // -- health ------------------------------------------------------------

  /**
   * GET /admin/health/ — extract the `memory` component from the shared
   * system-health snapshot. Admin-only, matching the parent endpoint.
   */
  async getMemoryHealth(): Promise<MemoryHealth> {
    const snapshot = await apiClient.get<{ components?: RawHealthComponent[] }>("/admin/health/");
    const component = snapshot.components?.find((c) => c.name === "memory");
    if (!component) {
      throw new Error("System health response has no 'memory' component");
    }
    return {
      backend: component.backend ?? "unknown",
      ok: component.ok ?? false,
      degraded: component.degraded ?? false,
      detail: component.detail ?? "",
      status: component.status ?? "unknown",
    };
  },

  // -- system admin ------------------------------------------------------

  /** GET /system/memory/health/ — derivation/index SLO snapshot (#2735/#2751). */
  getDerivationHealth(): Promise<MemoryDerivationHealth> {
    return apiClient.get<MemoryDerivationHealth>("/system/memory/health/");
  },

  /** POST /system/memory/health/retry/ — capability-gated derivation retry (#2751). */
  retryDerivation(): Promise<MemoryRetryResponse> {
    return apiClient.post<MemoryRetryResponse>("/system/memory/health/retry/", {});
  },

  /** GET /system/memory/workspaces/ — per-workspace overview. */
  listSystemWorkspaceOverview(): Promise<{ results: WorkspaceMemoryOverviewRow[] }> {
    return apiClient.get<{ results: WorkspaceMemoryOverviewRow[] }>("/system/memory/workspaces/");
  },

  /** DELETE /system/memory/workspaces/{ws}/ — purge both tiers + artifacts. */
  deleteSystemWorkspaceMemory(workspaceId: UUID): Promise<WorkspaceMemoryDeleteResult> {
    return apiClient.delete<WorkspaceMemoryDeleteResult>(
      `/system/memory/workspaces/${workspaceId}/`
    );
  },

  /** GET /system/memory/entries/ — paginated, filterable entry list. */
  listSystemEntries(query: SystemMemoryEntryQuery): Promise<MemorySystemEntryPage> {
    const qs = buildQueryString({
      scope: query.scope,
      workspace_id: query.workspaceId,
      page: query.page,
      page_size: query.pageSize,
      q: query.q,
    });
    return apiClient.get<MemorySystemEntryPage>(`/system/memory/entries/${qs}`);
  },

  /** GET /system/memory/projection/ — 2D PCA projection + clustering. */
  getSystemProjection(query: SystemMemoryProjectionQuery): Promise<MemoryProjection> {
    const qs = buildQueryString({
      scope: query.scope,
      workspace_id: query.workspaceId,
    });
    return apiClient.get<MemoryProjection>(`/system/memory/projection/${qs}`);
  },

  /**
   * GET /system/memory/entries/export/?format=json — DSGVO export (JSON).
   *
   * M-1020: goes through `apiClient` like every other call, so the request
   * timeout, the silent 401 refresh-and-retry and the typed error envelope
   * apply. The previous hand-rolled `fetch` had none of them and re-threw the
   * raw error body (which may be any JSON value, not an `Error`).
   */
  exportSystemEntriesJson(): Promise<SystemMemoryExport> {
    return apiClient.get<SystemMemoryExport>("/system/memory/entries/export/?format=json");
  },

  /**
   * GET /system/memory/entries/export/?format=csv — DSGVO export (CSV text).
   *
   * M-1020: the CSV body is not JSON, so it is read as a raw `Blob`
   * (`responseType: "blob"`, the same route the workspace PDF report uses) and
   * decoded here. Error responses stay JSON and are handled by `apiClient`
   * before the blob is returned.
   */
  async exportSystemEntriesCsv(): Promise<string> {
    const blob = await apiClient.get<Blob>("/system/memory/entries/export/?format=csv", {
      responseType: "blob",
    });
    return blob.text();
  },
};
