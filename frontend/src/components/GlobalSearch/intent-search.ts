/**
 * ARCH-L1-001 ReactFrontend — resolve a parsed search intent to hits.
 *
 * leaf_id: COMP-RF-001 (NavigationShell)
 * req_id:  REQ-L1-020 (Full-text search), REQ-L3-SEARCH-001..009
 *
 * Issue #2477: `parseSearchIntent` recognises what the user meant; this module
 * turns that into rows using only existing endpoints.
 *
 * Two strategies, chosen by what the intent needs:
 *
 *   1. **Requirement listing** (intent names only Requirement, or only a
 *      Requirement-shaped qualifier such as "ohne Testfall"/"ohne
 *      Architektur"): `GET /requirements/` IS a real filter endpoint
 *      (`allocated`, workflow state) and the coverage report already knows
 *      every uncovered requirement, so the answer is the complete set, not a
 *      similarity page. Free text is matched client-side against title and
 *      description because the list endpoint has no plain `search` parameter.
 *
 *   2. **Similarity search with post-filters** (anything else): the existing
 *      `/search/` call, widened to a larger candidate window and with the
 *      relevance floor off while structured filters are active, then
 *      post-filtered by type / status / coverage. Type filters are only sent
 *      for the three types the endpoint documents (Requirement,
 *      ArchitectureElement, TestCase); the rest filter the returned hits.
 *
 * Nothing here is exhaustive for strategy 2 by nature of similarity search —
 * the UI shows the applied chips, so the difference stays visible.
 */
import { requirementsApi } from "../../api/requirements";
import { searchApi, searchFallback, type SearchFallback, type SearchHit } from "../../api/search";
import type { Requirement, UUID } from "../../types";
import { matchesStatusAlias, type SearchIntent } from "./search-intent";

/** Types `GET /search/?type=` documents; others are post-filtered. */
const SEARCH_TYPE_FILTER_SUPPORTED = new Set<string>([
  "Requirement",
  "ArchitectureElement",
  "TestCase",
]);

/** Candidate window multiplier when post-filters are active. */
const FILTER_CANDIDATE_FACTOR = 5;

export interface IntentSearchResult {
  hits: SearchHit[];
  fallback: SearchFallback | null;
  /** Rows matching the intent before the display cap. */
  total: number;
  /** #2750: server says floor removed all reliable candidates. */
  noReliableMatch: boolean;
  /** #2750: effective floor applied (null/undefined when unknown). */
  minScoreApplied: number | null;
  /** #2750: vector index coverage incomplete (Qdrant partial index). */
  partialIndex: boolean;
}

/**
 * Does the intent concern Requirements only?
 *
 * A plain text query has no matches at all and must stay on the similarity
 * search; the listing path is only for an intent that actually names a
 * Requirement-shaped filter (a Requirement type, coverage or allocation).
 */
export function isRequirementOnlyIntent(intent: SearchIntent): boolean {
  const hasRequirementSignal =
    intent.types.includes("Requirement") || intent.uncoveredOnly || intent.unallocatedOnly;
  const namesAnotherType = intent.types.some((type) => type !== "Requirement");
  return hasRequirementSignal && !namesAnotherType;
}

function hasStructuredFilters(intent: SearchIntent): boolean {
  return (
    intent.types.length > 0 ||
    intent.statuses.length > 0 ||
    intent.uncoveredOnly ||
    intent.unallocatedOnly
  );
}

function requirementToHit(row: Requirement): SearchHit {
  return {
    id: row.id,
    artifact_type: "Requirement",
    title: row.title,
    description: row.description ?? "",
    relevance_score: 1,
    workspace_id: row.workspace_id,
    status: row.status,
  };
}

function matchesFreeText(row: Requirement, freeText: string): boolean {
  if (!freeText) return true;
  const needle = freeText.toLowerCase();
  return (
    (row.title ?? "").toLowerCase().includes(needle) ||
    (row.description ?? "").toLowerCase().includes(needle)
  );
}

/**
 * Run the intent and return hits (capped by the caller).
 *
 * `displayLimit` bounds the returned rows; the candidate window of the
 * similarity branch is derived from it.
 */
export async function resolveIntentSearch(
  intent: SearchIntent,
  rawQuery: string,
  workspaceId: UUID,
  options: { minScore: number; showAll: boolean; displayLimit: number }
): Promise<IntentSearchResult> {
  const freeText = intent.freeText.trim();
  const structured = hasStructuredFilters(intent);

  if (isRequirementOnlyIntent(intent)) {
    const [rows, coverage] = await Promise.all([
      requirementsApi.listAll(workspaceId, intent.unallocatedOnly ? { allocated: false } : {}),
      intent.uncoveredOnly ? requirementsApi.coverageReport(workspaceId) : Promise.resolve(null),
    ]);
    const uncovered = coverage ? new Set(coverage.summary.uncovered_requirement_ids) : null;
    let filtered = rows.filter((row) => matchesStatusAlias(row.status, intent.statuses));
    if (uncovered) filtered = filtered.filter((row) => uncovered.has(row.id));
    if (freeText) filtered = filtered.filter((row) => matchesFreeText(row, freeText));
    return {
      hits: filtered.slice(0, options.displayLimit).map(requirementToHit),
      fallback: null,
      total: filtered.length,
      noReliableMatch: false,
      minScoreApplied: null,
      partialIndex: false,
    };
  }

  const searchableTypes = intent.types.filter((type) => SEARCH_TYPE_FILTER_SUPPORTED.has(type));
  // `q` is required and must be non-empty: fall back to what the user typed
  // when every word was consumed by a filter.
  const queryForSearch = freeText || rawQuery.trim();
  const response = await searchApi.search(queryForSearch, workspaceId, {
    limit: structured ? options.displayLimit * FILTER_CANDIDATE_FACTOR : options.displayLimit,
    // Structured filters are exact; the similarity floor would only hide
    // candidates before they can be filtered.
    minScore: options.showAll || structured ? 0 : options.minScore,
    type: searchableTypes.length > 0 ? searchableTypes : undefined,
  });

  let hits = response.results;
  if (intent.types.length > 0) {
    hits = hits.filter((hit) =>
      intent.types.includes(hit.artifact_type as (typeof intent.types)[number])
    );
  }
  if (intent.statuses.length > 0) {
    hits = hits.filter((hit) => matchesStatusAlias(hit.status, intent.statuses));
  }
  if (intent.uncoveredOnly) {
    const coverage = await requirementsApi.coverageReport(workspaceId);
    const uncovered = new Set(coverage.summary.uncovered_requirement_ids);
    hits = hits.filter((hit) => hit.artifact_type === "Requirement" && uncovered.has(hit.id));
  }
  if (intent.unallocatedOnly) {
    // Allocation is a Requirement-only property; other types are dropped
    // rather than presented as "unallocated" without evidence.
    const allocated = await requirementsApi.listAll(workspaceId, { allocated: true });
    const allocatedIds = new Set(allocated.map((row) => row.id));
    hits = hits.filter((hit) => hit.artifact_type === "Requirement" && !allocatedIds.has(hit.id));
  }
  return {
    hits: hits.slice(0, options.displayLimit),
    fallback: searchFallback(response),
    total: hits.length,
    noReliableMatch: Boolean(response.no_reliable_match),
    minScoreApplied: response.min_score_applied ?? null,
    partialIndex: response.partial_index === true,
  };
}
