/**
 * ARCH-L1-001 ReactFrontend — Admin Ops (Disaster Recovery + System Health) API.
 *
 * leaf_id: COMP-RF-001 (NavigationShell — WorkspaceSettings scope)
 * req_id:  REQ-L1-046 (Disaster Recovery: Backup / Restore)
 *
 * Wraps the admin-only endpoints:
 *   GET  /api/v1/admin/backups/   — list backups (newest first)
 *   POST /api/v1/admin/backups/   — create a backup
 *   POST /api/v1/admin/restore/   — restore from a backup (captcha "RESTORE")
 *   GET  /api/v1/admin/health/    — system health snapshot + recent audit log
 */

import { apiClient } from "./client";
import type { UUID } from "../types";

export type BackupStatusValue = "pending" | "running" | "completed" | "failed";
export type BackupTypeValue = "full" | "partial";

export interface BackupMetadata {
  id: UUID;
  status: string;
  backup_type: string;
  file_path: string;
  file_size_bytes: number | null;
  checksum_sha256: string | null;
  error_message: string;
  metadata: Record<string, unknown>;
  completed_at: string | null;
  is_restorable: boolean;
  created_at: string | null;
  created_by: UUID | null;
}

export interface RestoreResult {
  backup_id: UUID;
  started_at: string | null;
  completed_at: string | null;
  restored_tables: string[];
  rows_per_table: Record<string, number>;
}

/** Captcha text the backend requires for a restore (REQ-L1-046). */
export const RESTORE_CONFIRMATION_TEXT = "RESTORE";

export type SystemHealthStatus = "ok" | "degraded" | "down" | "unknown";

/**
 * GitHub #2210 — finer embedding verdict than the four-value component status.
 * ``dimension_mismatch`` / ``config_mismatch`` / ``column_missing`` make the
 * dashboard ``down``; ``provider_unavailable`` degrades it.
 */
export type EmbeddingState =
  | "ok"
  | "dimension_mismatch"
  | "config_mismatch"
  | "column_missing"
  | "provider_unavailable"
  | "no_columns"
  | "unknown";

export interface EmbeddingColumnStatus {
  label: string;
  table: string;
  column: string;
  /** Physical pgvector type, e.g. ``vector(384)``; ``null`` when absent. */
  db_type: string | null;
  db_dimensions: number | null;
  declared_dimensions: number | null;
  matches_configured: boolean;
  matches_provider: boolean;
  rows_total: number | null;
  rows_embedded: number | null;
  rows_null: number | null;
}

export interface EmbeddingProviderStatus {
  name: string | null;
  model: string | null;
  dimensions: number | null;
  /** ``null`` = not probed (this row performs no network call). */
  available: boolean | null;
  error?: string;
}

/** ``GET /api/v1/admin/embeddings/status/`` and the ``embedding_state`` row. */
export interface EmbeddingStatus {
  status: SystemHealthStatus;
  state: EmbeddingState;
  detail: string;
  provider: EmbeddingProviderStatus;
  configured_dimensions: number;
  provider_dimensions: number | null;
  columns: EmbeddingColumnStatus[];
  missing_columns: string[];
  mismatched_columns: string[];
  counts_scope: "tenant" | "deployment";
  rows_total: number | null;
  rows_embedded: number | null;
  rows_null: number | null;
}

export interface AlignColumnPlan extends EmbeddingColumnStatus {
  target_dimensions: number;
  needs_resize: boolean;
  /** Vectors a real run would discard (pgvector cannot cast widths). */
  rows_to_discard: number;
  hnsw_indexes: string[];
}

export interface AlignPreview {
  action: "align";
  dry_run: true;
  target_dimensions: number;
  target_type: string;
  columns: AlignColumnPlan[];
  pending_columns: string[];
  missing_columns: string[];
  noop: boolean;
  rows_to_discard: number;
  requires_backup: boolean;
  counts_scope: "deployment";
  status: EmbeddingStatus;
}

export interface AlignResult {
  action: "align";
  dry_run: false;
  resized_columns: string[];
  target_dimensions: number;
  target_type: string;
  rows_discarded: number;
  noop: boolean;
  output: string;
  status: EmbeddingStatus;
  preview: AlignPreview;
}

export interface ReembedModelPlan {
  model: string;
  key: string;
  pending: number;
  selected: number;
}

export interface ReembedPreview {
  action: "reembed";
  dry_run: true;
  force: boolean;
  limit: number;
  models: ReembedModelPlan[];
  rows_pending: number;
  rows_selected: number;
  rows_remaining_after: number;
  counts_scope: "tenant";
  status: EmbeddingStatus;
}

export interface ReembedResult {
  action: "reembed";
  dry_run: false;
  force: boolean;
  limit: number;
  models: { model: string; key: string; processed: number; written: number }[];
  embedded: number;
  skipped_empty: number;
  failed: number;
  rows_pending_after: number;
  has_more: boolean;
  status: EmbeddingStatus;
}

export interface SystemHealthComponent {
  name: string;
  status: SystemHealthStatus;
  detail: string;
  /** Present on the embedding rows (#2210). */
  state?: EmbeddingState;
  provider?: EmbeddingProviderStatus;
  provider_dimensions?: number | null;
  configured_dimensions?: number;
  columns?: EmbeddingColumnStatus[];
  missing_columns?: string[];
  mismatched_columns?: string[];
  counts_scope?: "tenant" | "deployment";
  rows_total?: number | null;
  rows_embedded?: number | null;
  rows_null?: number | null;
}

export interface SystemHealthAuditEvent {
  id: string;
  actor: string;
  actor_type: string;
  op: string;
  entity_type: string;
  entity_id: string;
  source: string;
  change_reason: string;
  timestamp: string | null;
}

export interface SystemHealthSnapshot {
  components: SystemHealthComponent[];
  recent_events: SystemHealthAuditEvent[];
}

export const adminOpsApi = {
  /** GET /api/v1/admin/backups/ — admin-only backup listing. */
  async listBackups(params?: {
    status?: BackupStatusValue;
    backupType?: BackupTypeValue;
    limit?: number;
    offset?: number;
  }): Promise<BackupMetadata[]> {
    const query = new URLSearchParams();
    if (params?.status) query.set("status", params.status);
    if (params?.backupType) query.set("backup_type", params.backupType);
    if (params?.limit !== undefined) query.set("limit", String(params.limit));
    if (params?.offset !== undefined) query.set("offset", String(params.offset));
    const qs = query.toString();
    const resp = await apiClient.get<{ backups: BackupMetadata[] }>(
      `/admin/backups/${qs ? `?${qs}` : ""}`
    );
    return resp.backups;
  },

  /** POST /api/v1/admin/backups/ — create a backup (admin-only). */
  async createBackup(data?: {
    reason?: string;
    backup_type?: BackupTypeValue;
  }): Promise<BackupMetadata> {
    const resp = await apiClient.post<{ backup: BackupMetadata }>(
      "/admin/backups/",
      data ?? {}
    );
    return resp.backup;
  },

  /**
   * POST /api/v1/admin/restore/ — restore from a backup (admin-only).
   * The backend validates ``confirmation_text === "RESTORE"`` as a captcha.
   */
  async restore(data: {
    backup_id: UUID;
    confirmation_text: string;
    restore_type?: BackupTypeValue;
  }): Promise<RestoreResult> {
    const resp = await apiClient.post<{ restore: RestoreResult }>(
      "/admin/restore/",
      data
    );
    return resp.restore;
  },

  /**
   * GET /api/v1/admin/health/ — system health snapshot (admin-only).
   * Returns per-component status (database, redis, celery worker/beat,
   * MCP server, LLM provider) plus the most recent audit-log entries.
   */
  async getSystemHealth(): Promise<SystemHealthSnapshot> {
    return apiClient.get<SystemHealthSnapshot>("/admin/health/");
  },

  /**
   * GET /api/v1/admin/embeddings/status/ — provider width vs. the actual
   * pgvector column widths plus the NULL-embedding backlog (admin-only).
   */
  async getEmbeddingStatus(): Promise<EmbeddingStatus> {
    return apiClient.get<EmbeddingStatus>("/admin/embeddings/status/");
  },

  /**
   * POST /api/v1/admin/embeddings/align/ — preview (``dry_run: true``) or run
   * the column resize. The apply additionally requires a superuser and the
   * confirmation token ``"ALIGN"``; it discards every stored vector.
   */
  async alignEmbeddings(body: {
    dry_run: boolean;
    confirm?: string;
    change_reason?: string;
  }): Promise<AlignPreview | AlignResult> {
    return apiClient.post<AlignPreview | AlignResult>(
      "/admin/embeddings/align/",
      body
    );
  },

  /**
   * POST /api/v1/admin/embeddings/reembed/ — preview or run the next backfill
   * batch inside the caller's tenant. The apply requires the confirmation
   * token ``"REEMBED"``. Without ``force`` only NULL vectors are written, so
   * repeating the call resumes the backlog.
   */
  async reembedEmbeddings(body: {
    dry_run: boolean;
    force?: boolean;
    limit?: number;
    confirm?: string;
    change_reason?: string;
  }): Promise<ReembedPreview | ReembedResult> {
    return apiClient.post<ReembedPreview | ReembedResult>(
      "/admin/embeddings/reembed/",
      body
    );
  },
};
