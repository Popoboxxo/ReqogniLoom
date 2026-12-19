/**
 * ARCH-L1-001 ReactFrontend — TestCases API (A.6, REQ-L1-035).
 *
 * leaf_id: COMP-RF-003
 * req_id:  REQ-L1-035
 *
 * Wraps /api/v1/testcases/ endpoints. Used by the RequirementEditors
 * ``otherRequirements`` dropdown (test cases + requirements share the
 * TraceLink target slot) and by the TestRuns detail view (verifies-chain
 * title resolution).
 */

import { apiClient, getAllPagesWithProgress, getList } from "./client";
import type { ArtifactDiffResult, ArtifactVersion, PaginatedResponse, UUID } from "../types";
import type {
  BaselineDriftSummary,
  ScenarioKind,
  StepType,
  TestCase,
  TestCaseOrigin,
  TestCaseStep,
  TestCaseType,
} from "../types/testing";

/**
 * AUD-048: the canonical TestCase and its support types live in
 * `types/testing.ts`. Re-exported here so every existing
 * `import { TestCase } from "@/api/testcases"` keeps resolving to the ONE
 * declaration instead of a second, narrower local copy.
 */
export type {
  BaselineDriftSummary,
  ScenarioKind,
  StepType,
  TestCase,
  TestCaseOrigin,
  TestCaseStep,
  TestCaseType,
};

/**
 * The pre-#1564 step pair, kept for read adapters and the derive-panel layout.
 * Payload-only legacy shape with no canonical home, so it stays local.
 */
export interface LegacyTestCaseStep {
  step: string;
  expected_result: string;
}

export const testcasesApi = {
  list(workspaceId: UUID): Promise<PaginatedResponse<TestCase>> {
    return getList<TestCase>("/testcases/", { workspace_id: workspaceId });
  },

  /**
   * Fetch all TestCases for a workspace, following pagination links until
   * exhaustion (issue C — list() only returned the first page, capped at
   * PAGE_SIZE=25).
   *
   * #2514: `onPage` reports every arriving page so the list route can paint
   * page 1 immediately instead of waiting for the whole walk.
   */
  async listAll(
    workspaceId: UUID,
    includeDeleted = false,
    onPage?: (rows: readonly TestCase[]) => void
  ): Promise<TestCase[]> {
    const { results } = await getAllPagesWithProgress<TestCase>(
      "/testcases/",
      {
        workspace_id: workspaceId,
        ...(includeDeleted ? { include_deleted: "true" } : {}),
      },
      onPage
    );
    return results;
  },

  get(id: UUID): Promise<TestCase> {
    return apiClient.get<TestCase>(`/testcases/${id}/`);
  },

  create(data: {
    workspace_id: UUID;
    title: string;
    description?: string;
    status?: string;
    /** SysEng 2.0 N5: test steps (e.g. from an accepted AI derivation draft). */
    steps?: TestCaseStep[];
    /**
     * #864: real `TestCase.test_type` column (lowercase enum values) — the
     * create contract now accepts it. Omit to leave the column NULL.
     */
    test_type?: TestCaseType;
    /**
     * #424: provenance the interactive client declares for the new row.
     * `ai_generated` is what the AI derivation panel sends; omit for a
     * human-authored test case (server default `manual`). `unknown` is not a
     * valid client value.
     */
    origin?: Exclude<TestCaseOrigin, "unknown">;
    /** #402: nominal (default) or off-nominal classification. */
    scenario_kind?: ScenarioKind;
    /** SysEng 2.0 N5: optional requirement to auto-link via a 'verifies' TraceLink. */
    linked_requirement_id?: UUID;
  }): Promise<TestCase> {
    return apiClient.post<TestCase>("/testcases/", data);
  },

  /**
   * #424: set the human content sign-off via
   * `POST /api/v1/testcases/{id}/review/`. Idempotent server-side; `reviewed`
   * defaults to `true`. The response is the full updated TestCase.
   */
  review(id: UUID, data: { reviewed?: boolean; change_reason?: string } = {}): Promise<TestCase> {
    return apiClient.post<TestCase>(`/testcases/${id}/review/`, data);
  },

  /**
   * Task 22: widened to `Record<string, unknown>` (same deviation as
   * `risksApi.update`/`issuesApi.update`, Tasks 19/20) so the definition-
   * driven `TestCaseArtifactForm` can PATCH whatever the resolved attribute
   * definition exposes (e.g. `test_type`, `steps`) without this type lagging
   * behind it. The former `change_reason` field is dropped: verified live
   * that `TestCaseSerializer` never declared it and `TestCaseViewSet.
   * partial_update` never reads it — the deleted `TestCaseForm.tsx` sent a
   * value the backend silently discarded (see `TestCaseArtifactForm.tsx`'s
   * docstring for the full trace).
   */
  update(id: UUID, data: Record<string, unknown>): Promise<TestCase> {
    return apiClient.patch<TestCase>(`/testcases/${id}/`, data);
  },

  delete(id: UUID): Promise<void> {
    return apiClient.delete(`/testcases/${id}/`);
  },

  // -----------------------------------------------------------------------
  // Diff / Versions — backend-backed (GET /api/v1/testcases/{id}/{diff,versions}/)
  // -----------------------------------------------------------------------

  /**
   * Field-level diff between two TestCase versions. Signature mirrors
   * `requirementsApi.diff` / `architectureApi.diff` so the DiffPanel can
   * swap fetchers per kind without changing the call site.
   */
  diff(id: UUID, fromVersion: number, toVersion: number): Promise<ArtifactDiffResult> {
    return apiClient.get<ArtifactDiffResult>(
      `/testcases/${id}/diff/?from_version=${fromVersion}&to_version=${toVersion}`
    );
  },

  /** Version list for a TestCase. */
  versions(id: UUID): Promise<ArtifactVersion[]> {
    return apiClient.get<ArtifactVersion[]>(`/testcases/${id}/versions/`);
  },
};
