/**
 * ARCH-L1-001 ReactFrontend — Risks API.
 *
 * leaf_id: COMP-RF-003 (Risk editors)
 * req_id:  REQ-L1-029 (ADR/Risk/Issue REST API)
 *
 * Wraps /api/v1/risks/ endpoints.
 */

import { apiClient, getAllPagesWithProgress, getList } from "./client";
import type { Risk, ArtifactDiffResult, ArtifactVersion, PaginatedResponse, UUID } from "../types";

export const risksApi = {
  list(workspaceId: UUID): Promise<PaginatedResponse<Risk>> {
    return getList<Risk>("/risks/", {
      workspace_id: workspaceId,
    });
  },

  /**
   * Fetch all Risks for a workspace, following pagination links until
   * exhaustion (issue C — list() only returned the first page, capped at
   * PAGE_SIZE=25).
   *
   * #2514: `onPage` reports every arriving page so the list route can paint
   * page 1 immediately instead of waiting for the whole walk.
   */
  async listAll(
    workspaceId: UUID,
    includeDeleted = false,
    onPage?: (rows: readonly Risk[]) => void
  ): Promise<Risk[]> {
    const { results } = await getAllPagesWithProgress<Risk>(
      "/risks/",
      {
        workspace_id: workspaceId,
        ...(includeDeleted ? { include_deleted: "true" } : {}),
      },
      onPage
    );
    return results;
  },

  get(id: UUID): Promise<Risk> {
    return apiClient.get<Risk>(`/risks/${id}/`);
  },

  create(data: {
    workspace_id: UUID;
    title: string;
    probability?: string;
    impact?: string;
    severity?: string;
    description?: string;
    category?: string;
    owner?: string;
    mitigation_strategy?: string;
    status?: string;
  }): Promise<Risk> {
    return apiClient.post<Risk>("/risks/", data);
  },

  /**
   * Task 19: the payload comes from `ArtifactForm` (RiskArtifactForm's
   * `formValuesToRiskPatch`), a generic definition-driven value bag whose
   * keys are whatever the resolved attribute definition currently lists —
   * not a fixed compile-time-known set. A `Partial<Pick<Risk, ...>>` shape
   * (this parameter's type before Task 19) cannot describe that without
   * fighting the caller on every admin-added attribute; the backend's own
   * per-field 400s remain the actual validation authority (see
   * RiskViewSet.partial_update / field_validation.py).
   */
  update(id: UUID, data: Record<string, unknown>): Promise<Risk> {
    return apiClient.patch<Risk>(`/risks/${id}/`, data);
  },

  /**
   * REQ-L2-AS-049 AC-5 / Task-15: return one manually kept computed attribute
   * (the reaction-rules case is Risk `severity`) to its rule-computed value.
   * `POST /risks/{id}/reset-override/` with `{attribute}`; the response is the
   * updated Risk. No target value is accepted — the engine recomputes it and
   * clears the `manual_overrides` marker. `change_reason` is optional and only
   * sent when the caller supplies one.
   */
  resetOverride(id: UUID, attribute: string, changeReason?: string): Promise<Risk> {
    return apiClient.post<Risk>(`/risks/${id}/reset-override/`, {
      attribute,
      ...(changeReason ? { change_reason: changeReason } : {}),
    });
  },

  delete(id: UUID): Promise<void> {
    return apiClient.delete(`/risks/${id}/`);
  },

  // -----------------------------------------------------------------------
  // Diff / Versions — backend-backed (GET /api/v1/risks/{id}/{diff,versions}/)
  // -----------------------------------------------------------------------

  /**
   * Field-level diff between two Risk versions. Signature mirrors
   * `requirementsApi.diff` / `architectureApi.diff` so the DiffPanel can
   * swap fetchers per kind without changing the call site.
   */
  diff(id: UUID, fromVersion: number, toVersion: number): Promise<ArtifactDiffResult> {
    return apiClient.get<ArtifactDiffResult>(
      `/risks/${id}/diff/?from_version=${fromVersion}&to_version=${toVersion}`
    );
  },

  /** Version list for a Risk. */
  versions(id: UUID): Promise<ArtifactVersion[]> {
    return apiClient.get<ArtifactVersion[]>(`/risks/${id}/versions/`);
  },
};
