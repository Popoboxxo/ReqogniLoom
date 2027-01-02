/**
 * Artifact vector store settings API (ADR-020 extension).
 *
 * Wraps /api/v1/system/artifact-vector-settings/ (GET/PUT) and its /reset/
 * POST. The read side is System-Admin; writes need a Django superuser, matching
 * the deployment-global memory-settings endpoint. Secrets are write-only: the
 * API only reports `secrets_set`.
 */

import { apiClient } from "./client";
import type { BackendSettingField, BackendSettingsBlock } from "./system-memory-settings";

export type { BackendSettingField, BackendSettingsBlock };

/** Read-only selection diagnostic (mirrors `vector_backend_diagnostic()`). */
export interface ArtifactVectorDiagnostic {
  requested: string;
  active: string;
  /**
   * Stable, machine-readable gate token (`""` when honoured):
   * `unknown_artifact_vector_backend`, `qdrant_client_missing`,
   * `qdrant_config_error` or `qdrant_base_url_missing`.
   */
  reason: string;
}

export interface ArtifactIndexCompleteness {
  backend?: string;
  supported?: boolean;
  applicable?: boolean;
  complete?: boolean | null;
  exact?: boolean;
  indexed_count?: number | null;
  total_count?: number | null;
  canonical_count?: number | null;
  eligible_count?: number | null;
  missing_count?: number | null;
  unindexable_count?: number | null;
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
  last_run?: Record<string, unknown> | null;
}

export interface ArtifactVectorSettings {
  /** Stored selector override; `null` means "the env var wins". */
  vector_backend: string | null;
  vector_backend_is_override: boolean;
  /** Resolved backend (override > env > pgvector). */
  effective_vector_backend: string;
  available_backends: string[];
  backends: Record<string, BackendSettingsBlock>;
  diagnostic: ArtifactVectorDiagnostic;
  /** Recorded index completeness snapshot (#2738/#2751). */
  index_completeness?: ArtifactIndexCompleteness;
}

export interface ArtifactIndexReconcileRequest {
  dry_run?: boolean;
  max_entities?: number;
  workspace_id?: string | null;
  async_mode?: boolean;
}

export interface ArtifactIndexReconcileResponse {
  accepted: boolean;
  status: string;
  reason?: string;
  detail?: string;
  backend?: string;
  dry_run?: boolean;
  task_id?: string;
  max_entities?: number;
  report?: Record<string, unknown>;
}

export interface ArtifactVectorSettingsUpdate {
  /** `null` clears the override so the env var wins again. */
  vector_backend?: string | null;
  backend_options?: Record<string, Record<string, unknown>>;
  backend_secrets?: Record<string, Record<string, string>>;
}

export const artifactVectorSettingsApi = {
  async get(): Promise<ArtifactVectorSettings> {
    return apiClient.get<ArtifactVectorSettings>("/system/artifact-vector-settings/");
  },
  async update(payload: ArtifactVectorSettingsUpdate): Promise<ArtifactVectorSettings> {
    return apiClient.put<ArtifactVectorSettings>("/system/artifact-vector-settings/", payload);
  },
  async reset(): Promise<ArtifactVectorSettings> {
    return apiClient.post<ArtifactVectorSettings>("/system/artifact-vector-settings/reset/", {});
  },
  async reconcile(
    payload: ArtifactIndexReconcileRequest = {}
  ): Promise<ArtifactIndexReconcileResponse> {
    return apiClient.post<ArtifactIndexReconcileResponse>(
      "/system/artifact-vector-settings/reconcile/",
      payload
    );
  },
};
