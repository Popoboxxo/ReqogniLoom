/**
 * ARCH-L1-001 ReactFrontend — Requirements API.
 *
 * leaf_id: COMP-RF-003 (RequirementEditors)
 * req_id:  REQ-L2-RF-003 (Requirements-Editor)
 *
 * Wraps /api/v1/requirements/ endpoints.
 */

import { apiClient, getAllPagesWithCount, getAllPagesWithProgress } from "./client";
import type {
  Requirement,
  PaginatedResponse,
  UUID,
  ArtifactDiffResult,
  ArtifactVersion,
  RuleWarning,
  SimilarRequirement,
} from "../types";

/**
 * REQ-143: a single allowed workflow transition from the current state.
 */
export interface AllowedTransition {
  target_state: string;
  requires_change_reason: boolean;
  signature_gate: boolean;
}

/**
 * REQ-143: response of GET /requirements/{id}/transitions/ — the current
 * WorkflowEngine state plus the moves allowed from it.
 */
export interface RequirementTransitions {
  current_state: string | null;
  states: string[];
  allowed_transitions: AllowedTransition[];
}

/**
 * REQ-143: response of POST /requirements/{id}/transitions/.
 */
export interface RequirementTransitionResult {
  id: string;
  previous_state: string;
  new_state: string;
  requirement: Requirement;
  /** Additive reaction-rule warnings; absent when empty, never on GET. */
  warnings?: RuleWarning[];
}

/**
 * REQ-144: a single entry of the append-only workflow transition history,
 * as returned by GET /requirements/{id}/workflow-history/. Mirrors the
 * WorkflowHistoryEntry model, minus the raw signature_seal (only a derived
 * `sealed` boolean crosses the API boundary).
 */
export interface WorkflowHistoryEntry {
  id: string;
  from_state: string | null;
  to_state: string;
  actor: string;
  change_reason: string;
  transitioned_at: string;
  sealed: boolean;
}

/**
 * GH-443: opt-in to soft-deleted requirements. DELETE is a soft-delete — the
 * requirement survives with `status === "outdated"` — and the list endpoint
 * hides those by default, so without this flag a deleted requirement is
 * unreachable from the UI and the status filter can never offer "outdated".
 */
export interface RequirementListOptions {
  /**
   * @deprecated #2223: use `lifecycleStatus`. Kept as an alias so an old caller
   * still lists soft-deleted rows; it maps onto `lifecycle_status=all`.
   */
  includeDeleted?: boolean;
  /**
   * Workflow-status filter, mirroring the positional `status` argument of
   * {@link requirementsApi.list}. Honored by both `list` (positional wins on
   * conflict) and `listAll`, so the full-pagination walk is reachable through
   * either entry point. `workflowState` takes precedence over it (M-1129).
   */
  status?: string;
  /**
   * #2223: the workflow axis, separate from the lifecycle axis. Sent as
   * `workflow_state=` (the server keeps `status=` as a deprecated alias).
   */
  workflowState?: string;
  /**
   * #2223: the lifecycle (soft-delete) axis: `active` (default), `outdated`
   * (only soft-deleted rows) or `all`. Sent as `lifecycle_status=`.
   */
  lifecycleStatus?: "active" | "all" | "outdated";
  /**
   * #2224: a textual filter expression in the dialect named by `dialect`.
   * Validated server-side; the list endpoint answers 400 with a typed issue
   * list when it is malformed.
   */
  filter?: string;
  /** #2224: dialect id (default `cel@1`). */
  dialect?: string;
  /**
   * #1668: allocation filter. `true` keeps only requirements with an
   * `allocated-to` TraceLink, `false` only those without one. Backend contract:
   * `GET /requirements/?allocated=true|false` (`RequirementViewSet.list`,
   * `parse_bool_param`); omitted = no allocation filter.
   */
  allocated?: boolean;
  /**
   * V6 (triage 2026-11-10 §V6): V-Modell level filter, `GET /requirements/?level=1..4`.
   * Backend contract: `RequirementViewSet.list` → `parse_int_param(..., minimum=1,
   * maximum=4)`; an omitted value means "all levels". The values are the
   * derived cascade level (`Requirement.level`), not the workspace ladder key.
   */
  level?: number;
}

/**
 * Fetch every page of `/requirements/` matching `params`, following the
 * paginator's `next` link until exhaustion (B1).
 *
 * The backend's DRF defaults are `PAGE_SIZE=25` (settings.py) with `page_size`
 * capped at 100 (`RestPagination.n`), so a single request silently drops every
 * item beyond the first page. The review queue hit exactly that: a workspace
 * with 28 `in_review` requirements only ever received the first 25, so a
 * freshly submitted item could never be approved. Both the queue's `list()`
 * and the dropdown-oriented `listAll()` walk the pages here.
 *
 * De-duplicates by id so an item that appears on two pages (e.g. a clock skew
 * between requests) is not returned twice, and caps the walk at 100 pages to
 * bound a pathological loop.
 */
async function fetchAllRequirementPages(
  params: Record<string, string>,
  onPage?: (rows: readonly Requirement[]) => void
): Promise<{ count: number; results: Requirement[] }> {
  // R2A-005: the pagination walk (page-size default, de-duplication, 100-page
  // cap + warning, absolute-`next` normalisation) now lives in the central
  // client helper. Both `list()` (needs `count`) and `listAll()` go through here.
  //
  // #2514: with `onPage` the caller receives every arriving page, so a list
  // route can paint page 1 while the rest of the walk is still in flight.
  if (onPage) {
    return getAllPagesWithProgress<Requirement>("/requirements/", params, onPage);
  }
  return getAllPagesWithCount<Requirement>("/requirements/", params);
}

/**
 * #424: one TestCase row of the requirement coverage report, including the
 * provenance fields the false-green exclusion is derived from (§4.5).
 */
export interface CoverageReportTestCase {
  id: UUID;
  uid?: string;
  title?: string;
  origin?: string;
  reviewed?: boolean;
  scenario_kind?: string;
  latest_result?: string | null;
}

/** #272: one requirement row of the coverage report. */
export interface CoverageReportRequirement {
  requirement_id: UUID;
  uid?: string;
  title?: string;
  level?: number | null;
  covered: boolean;
  test_cases?: CoverageReportTestCase[];
}

/** #2331: traffic-light verdict of the coverage summary. */
export type CoverageStatusLight = "ok" | "warn" | "critical";

/** #2298/#2331: the summary block of the requirement coverage report. */
export interface RequirementCoverageSummary {
  total: number;
  covered: number;
  percentage: number;
  /**
   * #424: distinct TestCase artifacts excluded from coverage solely because
   * they are unreviewed AI output. `0` when `include_unreviewed_ai=true`.
   */
  pending_ai_review: number;
  /**
   * #2331: coverage target as a 0…1 ratio (the workspace's configured
   * threshold, else the backend default). `percentage` stays 0…100.
   */
  target_ratio: number;
  /** #2331: verdict derived from `percentage` against `target_ratio`. */
  status_light: CoverageStatusLight;
  /** #2331: ids of the Requirements without a verifying TestCase. */
  uncovered_requirement_ids: UUID[];
}

/** #272: `GET /api/v1/requirements/coverage-report/` response. */
export interface RequirementCoverageReport {
  summary: RequirementCoverageSummary;
  requirements: CoverageReportRequirement[];
}

/**
 * M-1129: resolve the ONE workflow-axis query parameter a list request sends.
 *
 * `workflow_state` is the canonical axis and `status` its deprecated alias;
 * the server silently prefers `workflow_state` when both are sent, so sending
 * both made one of two active filters vanish without notice. The explicit
 * `workflowState` option therefore wins over the `status` alias, and an empty
 * string counts as "unset" for both (it used to silently disable the filter
 * while the other parameter was still sent).
 */
function resolveWorkflowAxis(
  status: string | undefined,
  options?: RequirementListOptions
): { key: "status" | "workflow_state"; value: string } | null {
  if (options?.workflowState) {
    return { key: "workflow_state", value: options.workflowState };
  }
  const effectiveStatus = status || options?.status;
  return effectiveStatus ? { key: "status", value: effectiveStatus } : null;
}

export const requirementsApi = {
  /**
   * REQ-144: optional `status` filters the list by the WorkflowEngine
   * lifecycle mirror (e.g. "in_review" for the review queue).
   * GH-443: `status: "outdated"` implies `includeDeleted` server-side.
   *
   * F2: `options.status` is honored as well (it mirrors the positional
   * argument for parity with {@link listAll}); the positional `status` takes
   * precedence when both are given. `options.workflowState` wins over both
   * (M-1129) and exactly one workflow-axis parameter is sent.
   *
   * B1: follows the paginator to exhaustion, so the review queue sees *every*
   * matching item, not only the backend's default first page of 25.
   */
  async list(
    workspaceId: UUID,
    status?: string,
    options?: RequirementListOptions
  ): Promise<PaginatedResponse<Requirement>> {
    const params: Record<string, string> = { workspace_id: workspaceId };
    const workflowAxis = resolveWorkflowAxis(status, options);
    if (workflowAxis) params[workflowAxis.key] = workflowAxis.value;
    if (options?.lifecycleStatus) {
      params.lifecycle_status = options.lifecycleStatus;
    } else if (options?.includeDeleted) {
      params.include_deleted = "true";
    }
    if (options?.filter) params.filter = options.filter;
    if (options?.dialect) params.dialect = options.dialect;
    if (options?.allocated !== undefined) {
      params.allocated = options.allocated ? "true" : "false";
    }
    if (options?.level !== undefined) params.level = String(options.level);
    const { count, results } = await fetchAllRequirementPages(params);
    // The caller (the review queue) consumes `results` only, but the envelope
    // is kept intact so existing callers/tests see the same shape. `next` is
    // null because every page has already been merged in.
    return { count, next: null, previous: null, results };
  },

  /**
   * Fetch all requirements for a workspace, following pagination links until
   * exhaustion. Use this when the full list is needed (e.g. dropdowns).
   *
   * #2514: `onPage` reports every arriving page so the list route can paint
   * page 1 immediately instead of waiting for the whole walk.
   */
  async listAll(
    workspaceId: UUID,
    options?: RequirementListOptions,
    onPage?: (rows: readonly Requirement[]) => void
  ): Promise<Requirement[]> {
    const params: Record<string, string> = { workspace_id: workspaceId };
    const workflowAxis = resolveWorkflowAxis(undefined, options);
    if (workflowAxis) params[workflowAxis.key] = workflowAxis.value;
    if (options?.lifecycleStatus) {
      params.lifecycle_status = options.lifecycleStatus;
    } else if (options?.includeDeleted) {
      params.include_deleted = "true";
    }
    if (options?.filter) params.filter = options.filter;
    if (options?.dialect) params.dialect = options.dialect;
    if (options?.allocated !== undefined) {
      params.allocated = options.allocated ? "true" : "false";
    }
    if (options?.level !== undefined) params.level = String(options.level);
    const { results } = await fetchAllRequirementPages(params, onPage);
    return results;
  },

  get(id: UUID): Promise<Requirement> {
    return apiClient.get<Requirement>(`/requirements/${id}/`);
  },

  // Definition-driven create carries core attributes at the top level and
  // extended attributes (including actor objects) in the custom_fields bag.
  create(
    data: Record<string, unknown> & {
      workspace_id: UUID;
      title: string;
      custom_fields?: Record<string, unknown>;
    }
  ): Promise<Requirement> {
    return apiClient.post<Requirement>("/requirements/", data);
  },

  // REQ-143: `status` is intentionally NOT part of the update contract — it is
  // a read-only WorkflowEngine mirror. Use `transition()` to change the state.
  //
  // Task 25 (rollout wave 3): widened from a fixed `Partial<Pick<Requirement,
  // ...>>` to `Record<string, unknown>`, same deviation as `risksApi.update`/
  // `issuesApi.update`/`stakeholderNeedApi.update` (Tasks 19/20/23). The
  // payload now comes from `ArtifactForm` (`RequirementArtifactForm`'s
  // `formValuesToRequirementPatch`), a generic definition-driven value bag
  // whose keys are whatever the resolved attribute definition currently
  // lists (e.g. `acceptance_criteria`, `level`, neither of which the old
  // fixed Pick declared), not a fixed compile-time-known set — the backend's
  // own per-field 400s remain the actual validation authority (see
  // `RequirementViewSet.partial_update` / `_validate_patch_payload`).
  //
  // GH-868 / bundle #923: `expectedVersion` is the `version` the caller last
  // read (the detail GET's `requirement.version`). It is sent as the
  // `If-Match` precondition, so the backend compares it inside its row-locked
  // transaction and answers `412 PRECONDITION_FAILED` when another session
  // changed the requirement in the meantime — a lost update becomes a visible
  // failure instead of a silent overwrite. Omitting it keeps last-writer-wins.
  //
  // The tag is `"<version>"` because that is exactly the `ETag` the backend
  // issues (`rest_api.mixins.etag.compute_etag`), so no extra GET (and no
  // CORS-exposed response header) is needed to obtain it. Should that format
  // ever drift, the failure direction is a 412 and a lost save — never a
  // silent overwrite.
  update(id: UUID, data: Record<string, unknown>, expectedVersion?: number): Promise<Requirement> {
    return apiClient.patch<Requirement>(
      `/requirements/${id}/`,
      data,
      undefined,
      expectedVersion !== undefined ? { "If-Match": `"${expectedVersion}"` } : undefined
    );
  },

  /** REQ-143: GET the current workflow state and allowed next transitions. */
  getTransitions(id: UUID): Promise<RequirementTransitions> {
    return apiClient.get<RequirementTransitions>(`/requirements/${id}/transitions/`);
  },

  /**
   * REQ-143: perform a workflow transition (role/change_reason/gate enforced).
   * REQ-144: `credential` carries the password/TOTP token for transitions
   * whose `signature_gate` is true (see SignatureDialog).
   */
  transition(
    id: UUID,
    targetState: string,
    changeReason?: string,
    credential?: string
  ): Promise<RequirementTransitionResult> {
    return apiClient.post<RequirementTransitionResult>(`/requirements/${id}/transitions/`, {
      target_state: targetState,
      change_reason: changeReason ?? "",
      credential: credential ?? "",
    });
  },

  /** REQ-144: GET the append-only workflow transition history for a requirement. */
  getWorkflowHistory(id: UUID): Promise<WorkflowHistoryEntry[]> {
    return apiClient.get<WorkflowHistoryEntry[]>(`/requirements/${id}/workflow-history/`);
  },

  /**
   * GH-443: soft-delete. The requirement is NOT removed — it moves to
   * `status === "outdated"`, disappears from the default list, and stays
   * retrievable via `get(id)` and restorable via {@link reactivate}.
   *
   * Issue #811: `changeReason` is mandatory when the workspace preset
   * requires it (extended preset, `PresetPolicyService.is_change_reason_required`,
   * enforced server-side on delete too — see `RequirementService.delete_requirement`).
   * Without it the request 400s with "change_reason is required by preset
   * policy." — the caller must surface that failure, not swallow it.
   */
  delete(id: UUID, changeReason?: string): Promise<void> {
    return apiClient.delete(`/requirements/${id}/`, {
      change_reason: changeReason ?? "",
    });
  },

  /** GH-443: undo a soft-delete — restores the pre-delete workflow state. */
  reactivate(id: UUID): Promise<RequirementTransitionResult> {
    return apiClient.post<RequirementTransitionResult>(`/requirements/${id}/reactivate/`, {});
  },

  diff(id: UUID, fromVersion: number, toVersion: number): Promise<ArtifactDiffResult> {
    return apiClient.get<ArtifactDiffResult>(
      `/requirements/${id}/diff/?from_version=${fromVersion}&to_version=${toVersion}`
    );
  },

  versions(id: UUID): Promise<ArtifactVersion[]> {
    return apiClient.get<ArtifactVersion[]>(`/requirements/${id}/versions/`);
  },

  derive(
    id: UUID,
    data: { title: string; architecture_element_id: UUID; description?: string }
  ): Promise<{ requirement: Requirement; trace_link_ids: UUID[] }> {
    return apiClient.post<{ requirement: Requirement; trace_link_ids: UUID[] }>(
      `/requirements/${id}/derive/`,
      data
    );
  },

  /**
   * REQ-008: AI-assisted decomposition of a requirement to next-level drafts.
   *
   * Calls POST /api/v1/requirements/{id}/decompose-next-level/ which returns
   * proposed child requirement drafts without persisting them (Draft/Accept
   * pattern, REQ-L2-AI-001). Requires at least one allocated-to arch element.
   *
   * Issue #311: `note` is present only when `drafts` came back empty and
   * carries the backend's (English) explanation of why. The UI shows its own
   * localised message instead; the field exists for API/MCP consumers and for
   * diagnostics.
   *
   * Issue #1358 (#1358): `ephemeral: true` states on the wire that the preview
   * persists nothing. The persistence counterpart is
   * `acceptAiDecomposition` below (#1368) — never a client-side
   * `requirementsApi.create` per draft, which (from a user principal) is born
   * as a plain ``draft`` and stays invisible (#1089).
   */
  aiDecomposeNextLevel(id: UUID): Promise<{
    drafts: Array<{
      title: string;
      description: string;
      rationale: string;
      suggested_arch_element_id: string | null;
    }>;
    parent_requirement_id: string;
    ephemeral?: boolean;
    note?: string;
  }> {
    return apiClient.post(`/requirements/${id}/decompose-next-level/`, {});
  },

  /**
   * Issue #1368 (W12b): persist the drafts the human accepted from an
   * `aiDecomposeNextLevel` preview.
   *
   * Calls POST /api/v1/requirements/{id}/decompose-next-level/accept/ with the
   * reviewed drafts verbatim. Delegates server-side to
   * `AiDerivationService.persist_decomposed_requirements`: every draft becomes
   * one child Requirement linked to this one via a `derives-from` TraceLink
   * (child -> parent) and is born ``proposed`` where the workspace's workflow
   * supports it — the `proposal` block reports that read-back, so a caller
   * must not claim a reviewable proposal when `is_proposal` is false.
   *
   * Forbidden in the body (#269/#851): `status` and `from_ai` — the workflow
   * state and the AI provenance are derived server-side.
   */
  acceptAiDecomposition(
    id: UUID,
    drafts: Array<{ title: string; description?: string; rationale?: string }>
  ): Promise<{
    count: number;
    created: Array<{
      id: string;
      status: string;
      trace_link_id: string;
      proposal: { is_proposal: boolean; reason?: string };
    }>;
    proposal: { is_proposal: boolean; reason?: string };
  }> {
    return apiClient.post(`/requirements/${id}/decompose-next-level/accept/`, { drafts });
  },

  /**
   * SysEng 2.0 N5: AI-assisted TestCase draft derivation for a requirement.
   *
   * Calls POST /api/v1/requirements/{id}/derive-testcase/ which returns a
   * single TestCase draft (title, description, steps) without persisting it
   * (Draft/Accept pattern, REQ-L2-AI-001). Standard feature — no rigor-preset
   * gate, unlike aiDecomposeNextLevel.
   */
  aiDeriveTestcase(id: UUID): Promise<{
    draft: {
      title: string;
      description: string;
      steps: Array<{ step: string; expected_result: string }>;
    };
    requirement_id: string;
  }> {
    return apiClient.post(`/requirements/${id}/derive-testcase/`, {});
  },

  /**
   * REQ-L2-VS-004: fetch the top-N requirements most similar to the given one
   * by semantic (cosine) similarity over pgvector embeddings.
   *
   * The backend returns 400 when the query requirement has no embedding yet,
   * and 503 when pgvector is unavailable — callers should surface these.
   */
  getSimilarRequirements(requirementId: UUID, limit = 10): Promise<SimilarRequirement[]> {
    return apiClient.get<SimilarRequirement[]>(
      `/requirements/similar/?requirement_id=${requirementId}&limit=${limit}`
    );
  },

  /**
   * #272 / #424: requirement → test coverage report
   * (`GET /api/v1/requirements/coverage-report/`, spec section 7.4.1).
   *
   * `summary.pending_ai_review` is the number of distinct TestCase artifacts
   * excluded from `covered` only because they are `ai_generated` and not yet
   * `reviewed` (§4.5). `includeUnreviewedAi` restores the raw view, in which
   * `pending_ai_review` is `0`.
   */
  coverageReport(
    workspaceId: UUID,
    options?: { includeOutdated?: boolean; includeUnreviewedAi?: boolean }
  ): Promise<RequirementCoverageReport> {
    const query = new URLSearchParams({ workspace_id: workspaceId });
    if (options?.includeOutdated) query.set("include_outdated", "true");
    if (options?.includeUnreviewedAi) {
      query.set("include_unreviewed_ai", "true");
    }
    return apiClient.get<RequirementCoverageReport>(
      `/requirements/coverage-report/?${query.toString()}`
    );
  },
};
