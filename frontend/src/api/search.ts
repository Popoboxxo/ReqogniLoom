/**
 * ARCH-L1-001 ReactFrontend — Search API.
 *
 * leaf_id: COMP-RF-001 (NavigationShell — global search bar)
 * req_id:  REQ-L1-020 (Full-text search), REQ-L3-SEARCH-001..009
 *
 * Wraps /api/v1/search/ endpoint backed by COMP-AS-010 SearchService.
 */

import { apiClient } from "./client";
import type { UUID } from "../types";

export interface SearchHit {
  id: UUID;
  artifact_type:
    | "Requirement"
    | "ArchitectureElement"
    | "TestCase"
    | "Adr"
    | "Risk"
    | "Issue"
    | "StakeholderNeed"
    | "Goal"
    | "Document"
    | "WorkItem"
    | "Icd"
    | "TraceLink"
    | "GlossaryTerm"
    | "ChangeRequest";
  title: string;
  description: string;
  relevance_score: number;
  workspace_id: UUID;
  /** Workflow state of the hit (issue #1098 / search lifecycle). */
  status?: string;
  /** True when the hit is soft-deleted / outdated. */
  outdated?: boolean;
  /** #2739: additive score explainability. */
  explain?: Record<string, unknown> | null;
  score_breakdown?: Record<string, unknown> | null;
  similarity_raw?: number | null;
  /** #2740: explicit duplicate flag from server thresholding. */
  is_possible_duplicate?: boolean;
  uid?: string | null;
  artifact_id?: string | null;
}

export type SearchMode = "hybrid" | "keyword" | "vector";

export interface SearchFacets {
  artifact_type?: Array<{ value: string; count: number }>;
  status?: Array<{ value: string; count: number }>;
  owner_id?: Array<{ value: string; count: number }>;
  has_links?: { with_links: number; without_links: number; unknown: number };
  modified_month?: Array<{ value: string; count: number }>;
  total?: number;
}

export interface SearchResponse {
  results: SearchHit[];
  total_count: number;
  page: number;
  limit: number;
  query: string;
  /** Mode the request asked for (server echo; issue #2103). */
  mode?: SearchMode;
  /**
   * Mode that actually served the request (issue #2103). Differs from `mode`
   * when the semantic leg could not run at all — for a `hybrid` request that
   * means the answer is the full-text + lexical merge, i.e. `"keyword"`.
   */
  mode_used?: SearchMode;
  /** Vector backend that served the request (`"pgvector"` | external store). */
  vector_backend?: string;
  /** True when part of the request was served degraded (T-A2-7). */
  degraded?: boolean;
  /**
   * Stable degradation token: `"qdrant_unavailable"`, `"cross_type_query_failed"`,
   * `"embedding_timeout"`, `"embedding_failed"` or `""`.
   */
  degraded_reason?: string;
  /** #2727/#2750: floor removed all candidates. */
  no_reliable_match?: boolean;
  /** #2750: effective relevance floor applied by server. */
  min_score_applied?: number | null;
  /** #2724/#2750: Qdrant index coverage is partial. */
  partial_index?: boolean | null;
  /** #2724/#2750: Qdrant index coverage complete. */
  index_complete?: boolean | null;
  /** #2741: facet counts for filtered eligible set. */
  facets?: SearchFacets;
  /** #2741: server-applied filters echo. */
  applied_filters?: Record<string, unknown>;
}

/**
 * Issue #2103: default relevance floor for the global search UI.
 *
 * `relevance_score` is a *relative* rank, not an absolute similarity: without
 * a floor a nonsense query still returns a full page of weak matches (measured
 * on the reported beta.8 build: 80 hits for a random token), which reads as
 * "this tool finds everything".
 *
 * Threshold rationale — measured, not guessed. On the Qdrant deployment the
 * fused score is bimodal:
 *   - 0.328 / 0.333  — semantic-only (RRF) hits. The vector index always
 *                      returns its nearest neighbours, so a nonsense query
 *                      lands here and NOTHING else does;
 *   - 0.63 – 1.0     — hits that also matched full-text/lexically, i.e. the
 *                      query actually occurs in the artifact.
 * 0.4 sits between the two bands with margin on both sides: it empties a
 * nonsense query while keeping every genuine textual match. On pgvector (where
 * a cosine-derived similarity is used) the same value keeps clearly-similar
 * hits and drops the noise floor.
 *
 * It is a *UI* default only: the backend default stays 0 (no filtering) so
 * MCP/API callers are unaffected, and the search popup offers an explicit
 * "show all results" toggle that re-runs the query with `min_score=0` — the
 * semantic tail is never lost, only not shown by default.
 */
export const DEFAULT_SEARCH_MIN_SCORE = 0.4;

/** A served-with-a-fallback signal derived from a search response (#2103). */
export type SearchFallback =
  { kind: "keyword_only" } | { kind: "backend_fallback" } | { kind: "partial_semantic" };

/**
 * Which fallback (if any) served this response, for the muted note in the UI.
 *
 * Derived from the wire contract only — no guessing: `mode_used` is the
 * server's own statement about the pass that ran, and the two degradation
 * tokens that mean "a semantic leg was lost" are named explicitly. A planned
 * Qdrant outage is reported as a backend fallback rather than keyword-only,
 * because pgvector then still serves the semantic leg.
 */
export function searchFallback(response: SearchResponse): SearchFallback | null {
  const reason = response.degraded_reason ?? "";
  if (reason === "qdrant_unavailable") return { kind: "backend_fallback" };
  if (reason === "cross_type_query_failed") return { kind: "partial_semantic" };
  if (reason === "embedding_timeout" || reason === "embedding_failed") {
    return { kind: "keyword_only" };
  }
  if (
    response.mode !== undefined &&
    response.mode_used !== undefined &&
    response.mode !== response.mode_used
  ) {
    return { kind: "keyword_only" };
  }
  return null;
}

/**
 * Issue #1971: upper bound for a global-search query.
 *
 * The request line `GET /search/?q=…` is part of the URL, so an unbounded
 * query eventually trips the HTTP server / Vite proxy's request-line limit
 * (~10k characters here) with a 414 — long before the search backend can
 * answer. Keeping the constant next to the request that would fail lets the
 * input (`maxLength`) and this client agree on one number. The UI shows a
 * visible hint when it enforces the bound, so a truncated query is never
 * silently substituted for what the user typed.
 */
export const MAX_SEARCH_QUERY_LENGTH = 2000;

/**
 * M-1133: clip `query` to `max` UTF-16 code units without splitting a
 * surrogate pair (an emoji or any other astral character).
 *
 * `String.prototype.slice` counts UTF-16 code units, so a naive slice at the
 * bound can keep the high surrogate of a pair and drop its low half — the
 * server then receives a lone surrogate (a replacement character after any
 * round-trip) instead of the character the user typed. One code unit is
 * dropped in that case, so the result never ends in an unpaired high
 * surrogate.
 */
export function truncateSearchQuery(query: string, max: number = MAX_SEARCH_QUERY_LENGTH): string {
  if (query.length <= max) return query;
  let cut = Math.max(0, max);
  const lastKept = query.charCodeAt(cut - 1);
  if (lastKept >= 0xd800 && lastKept <= 0xdbff) cut -= 1;
  return query.slice(0, cut);
}

export interface SimilarSearchRequest {
  workspace_id: UUID;
  title?: string;
  description?: string;
  query_text?: string;
  artifact_id?: string;
  exclude_artifact_id?: string;
  artifact_type?: string;
  limit?: number;
  min_score?: number;
  duplicate_threshold?: number;
  include_memory?: boolean;
}

export const searchApi = {
  search(
    query: string,
    workspaceId: UUID,
    options: {
      type?: string[];
      page?: number;
      limit?: number;
      includeOutdated?: boolean;
      /** Relevance floor in [0, 1]; 0 disables filtering (issue #2103). */
      minScore?: number;
      mode?: SearchMode;
      /** #2741: workflow status filter. */
      status?: string[];
      /** #2741: owner/reporter UUID filter. */
      ownerId?: string;
      createdAfter?: string;
      createdBefore?: string;
      modifiedAfter?: string;
      modifiedBefore?: string;
      hasLinks?: boolean;
    } = {}
  ): Promise<SearchResponse> {
    const params = new URLSearchParams();
    // Defence in depth: callers other than the bounded input must not be able
    // to produce a 414 either. Normal queries are far below this limit and are
    // passed through byte-for-byte. M-1133: the clip never splits a surrogate
    // pair, so an astral character at the boundary is dropped whole.
    params.set("q", truncateSearchQuery(query));
    params.set("workspace_id", workspaceId);
    if (options.type && options.type.length > 0) {
      for (const t of options.type) {
        params.append("type", t);
      }
    }
    if (options.page !== undefined) {
      params.set("page", String(options.page));
    }
    if (options.limit !== undefined) {
      params.set("limit", String(options.limit));
    }
    // Issue #2103: sent explicitly (including 0) rather than relying on the
    // server default, so a caller that wants the unfiltered set and one that
    // wants a floor are both unambiguous on the wire.
    if (options.minScore !== undefined) {
      params.set("min_score", String(options.minScore));
    }
    if (options.mode !== undefined) {
      params.set("mode", options.mode);
    }
    // Outdated hits are hidden by default; an explicit opt-in is required
    // (the backend answers 400 for a non-boolean value).
    if (options.includeOutdated) {
      params.set("include_outdated", "true");
    }
    if (options.status && options.status.length > 0) {
      for (const s of options.status) params.append("status", s);
    }
    if (options.ownerId) params.set("owner_id", options.ownerId);
    if (options.createdAfter) params.set("created_after", options.createdAfter);
    if (options.createdBefore) params.set("created_before", options.createdBefore);
    if (options.modifiedAfter) params.set("modified_after", options.modifiedAfter);
    if (options.modifiedBefore) params.set("modified_before", options.modifiedBefore);
    if (options.hasLinks !== undefined) params.set("has_links", String(options.hasLinks));
    return apiClient.get<SearchResponse>(`/search/?${params.toString()}`);
  },

  /** #2746: find similar/related artifacts for a draft before creation. */
  similar(payload: SimilarSearchRequest): Promise<SearchResponse> {
    return apiClient.post<SearchResponse>("/search/similar/", payload);
  },
};
