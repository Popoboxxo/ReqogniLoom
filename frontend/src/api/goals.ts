/**
 * ARCH-L1-001 ReactFrontend — Goals API.
 *
 * leaf_id: COMP-RF-XXX (Goals panel)
 * req_id:  REQ-L2-TE-020 (Ziele / Goal artifact)
 *
 * Wraps /api/v1/goals/ endpoints (backend/rest_api/views.py GoalViewSet).
 * Goal versioning is lineage-based (Variante A): every edit creates a new
 * row sharing the same `lineage_id`.
 */

import { apiClient, getAllPages } from "./client";
import type { ArtifactDiffResult, ArtifactVersion, Goal, UUID } from "../types";
import type { WorkflowTransitionResult, WorkflowTransitionsResponse } from "./workflow-transitions";

export const goalsApi = {
  /**
   * GET /goals/?workspace_id= — the latest version of every Goal lineage.
   *
   * M-249: walks every page through the central `getAllPages` helper. Reading
   * only page 1 silently truncated the list at the backend's page size (25 by
   * default), so Goals beyond the first page simply disappeared from the UI.
   */
  list(workspaceId: UUID): Promise<Goal[]> {
    return getAllPages<Goal>("/goals/", { workspace_id: workspaceId });
  },

  /** POST /goals/ — start a new Goal lineage. */
  create(workspaceId: UUID, payload: { title: string; description: string }): Promise<Goal> {
    return apiClient.post<Goal>("/goals/", { workspace_id: workspaceId, ...payload });
  },

  /** POST /goals/ with `lineage_id` — append a new version to an existing lineage. */
  createVersion(
    lineageId: UUID,
    payload: { workspace_id: UUID; title: string; description: string }
  ): Promise<Goal> {
    return apiClient.post<Goal>("/goals/", { ...payload, lineage_id: lineageId });
  },

  /** GET /goals/{id}/versions/ — all versions of this Goal's lineage. */
  versions(goalId: UUID): Promise<ArtifactVersion[]> {
    return apiClient.get<ArtifactVersion[]>(`/goals/${goalId}/versions/`);
  },

  /**
   * GET /goals/{id}/diff/?from_version=&to_version= — field-level diff between
   * two versions of this Goal's lineage (GH-1200). Signature mirrors
   * `requirementsApi.diff` / `adrsApi.diff` so the shared DiffPanel can
   * dispatch to it.
   */
  diff(goalId: UUID, fromVersion: number, toVersion: number): Promise<ArtifactDiffResult> {
    return apiClient.get<ArtifactDiffResult>(
      `/goals/${goalId}/diff/?from_version=${fromVersion}&to_version=${toVersion}`
    );
  },

  /**
   * GET /goals/{id}/transitions/ — current workflow state and allowed moves
   * (WorkflowTransitionsMixin). Shares the response contract of every other
   * workflow-backed artifact type (see api/workflow-transitions.ts); `goal`
   * is not part of that module's `WorkflowArtifactType` union because the
   * generic editor UI does not (yet) render Goals.
   */
  getTransitions(goalId: UUID): Promise<WorkflowTransitionsResponse> {
    return apiClient.get<WorkflowTransitionsResponse>(`/goals/${goalId}/transitions/`);
  },

  /**
   * POST /goals/{id}/transitions/ — perform a workflow transition. Role,
   * change_reason and signature gates are enforced server-side by the
   * WorkflowEngine; `Entwurf -> Freigegeben` requires approver/admin plus a
   * non-empty change reason (`goal_default` preset).
   */
  transition(
    goalId: UUID,
    targetState: string,
    changeReason?: string
  ): Promise<WorkflowTransitionResult> {
    return apiClient.post<WorkflowTransitionResult>(`/goals/${goalId}/transitions/`, {
      target_state: targetState,
      change_reason: changeReason ?? "",
    });
  },
};
