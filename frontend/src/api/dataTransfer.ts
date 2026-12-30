/**
 * ARCH-L1-001 ReactFrontend — data-transfer API client (P8).
 *
 * Wraps the P5/P6 snapshot endpoints and the P7 checked-restore endpoint:
 *   POST /api/v1/workspaces/{id}/export/snapshot/
 *   POST /api/v1/workspaces/{id}/import/snapshot/
 *   POST /api/v1/admin/restore/
 *
 * Every call goes through the shared `apiClient` (M-250): httpOnly session
 * cookie (REQ-052), CSRF header on writes, Accept-Language, the single-flight
 * 401 refresh-and-retry and the typed error envelope are exactly the same here
 * as on every other API module. The previous hand-rolled `fetch` wrapper
 * duplicated that logic and skipped the refresh path entirely.
 */

import { apiClient } from "./client";

// ---------------------------------------------------------------------------
// Types
// ---------------------------------------------------------------------------

/** Minimal shape needed to render counts — the full document is opaque to the UI. */
export interface SnapshotDocument {
  format_version?: string;
  workspace?: { id?: string; name?: string };
  entities?: Record<string, unknown[]>;
  relations?: Record<string, unknown[]>;
  [key: string]: unknown;
}

export interface SnapshotImportResult {
  success: boolean;
  workspace_id: string;
  created: number;
  updated: number;
  skipped: number;
  reconciled: number;
  dry_run: boolean;
  warnings: string[];
  id_map: Record<string, string>;
  /** Async import (issue #2678): present while/pending completion. */
  status?: "pending" | "completed" | "failed" | string;
  task_id?: string;
  status_url?: string;
  error?: string;
  error_message?: string;
}

export interface RestorePlan {
  dry_run: boolean;
  backup_id: string;
  format_version: string;
  checksum_verified: boolean;
  target_tenant: string | null;
  target_workspace: string | null;
  restored_tables: string[];
  rows_per_table: Record<string, number>;
  loaddata: boolean;
}

export interface RestoreResult {
  backup_id: string;
  started_at: string | null;
  completed_at: string | null;
  restored_tables: string[];
  rows_per_table: Record<string, number>;
  dry_run: boolean;
  format_version: string;
  target_tenant: string | null;
  target_workspace: string | null;
  checksum_verified: boolean;
  warnings: string[];
  plan: RestorePlan | null;
}

/**
 * A snapshot transfer or restore is a bulk operation, so it gets the longest
 * budget the client knows instead of the 30 s default. It stays bounded on
 * purpose (GitHub #450) where the old raw `fetch` had no timeout at all and
 * could hang forever.
 */
const TRANSFER_TIMEOUT_MS = 290_000;

// ---------------------------------------------------------------------------
// Snapshot export / import
// ---------------------------------------------------------------------------

/**
 * Export a versioned full snapshot of the given workspace.
 * The returned document can be handed straight back to `importSnapshot`.
 */
export async function exportSnapshot(workspaceId: string): Promise<SnapshotDocument> {
  return apiClient.post<SnapshotDocument>(
    `/workspaces/${workspaceId}/export/snapshot/`,
    {},
    TRANSFER_TIMEOUT_MS
  );
}

export interface SnapshotImportOptions {
  /** Existing workspace to import into. Omit together with newWorkspaceName to use the route workspace. */
  targetWorkspaceId?: string;
  /** When set without targetWorkspaceId, a new workspace is created. */
  newWorkspaceName?: string;
  /** Preview only — no writes (D5). */
  dryRun?: boolean;
  /** version-guard (default) or admin-only update / reconcile_status. */
  conflictMode?: string;
}

/** Import a snapshot into an existing or newly created workspace. */
export async function importSnapshot(
  workspaceId: string,
  snapshot: SnapshotDocument,
  options: SnapshotImportOptions = {}
): Promise<SnapshotImportResult> {
  const body: Record<string, unknown> = { snapshot };
  if (options.targetWorkspaceId) body.target_workspace_id = options.targetWorkspaceId;
  if (options.newWorkspaceName) body.new_workspace_name = options.newWorkspaceName;
  // M-1435: always state the intent explicitly. Sending the key only for a
  // preview left a real import depending on the server's default, so a default
  // change would silently turn an import into a no-op preview (or vice versa).
  body.dry_run = options.dryRun === true;
  if (options.conflictMode) body.conflict_mode = options.conflictMode;

  const started = await apiClient.post<SnapshotImportResult>(
    `/workspaces/${workspaceId}/import/snapshot/`,
    body,
    TRANSFER_TIMEOUT_MS
  );

  // Real imports run async (issue #2678). Poll status until the job finishes so
  // the existing UI contract (a final SnapshotImportResult) still holds.
  if (!started.dry_run && started.status === "pending" && started.status_url) {
    return pollSnapshotImportStatus(started.status_url);
  }
  return started;
}

async function pollSnapshotImportStatus(statusUrl: string): Promise<SnapshotImportResult> {
  const deadline = Date.now() + TRANSFER_TIMEOUT_MS;
  while (Date.now() < deadline) {
    await new Promise((resolve) => setTimeout(resolve, 1500));
    const current = await apiClient.get<SnapshotImportResult>(statusUrl, 30000);
    if (current.status === "failed") {
      throw new Error(current.error || current.error_message || "Snapshot import failed");
    }
    if (current.status === "completed" || current.success === true) {
      return current;
    }
  }
  throw new Error("Snapshot import timed out while waiting for completion");
}

// ---------------------------------------------------------------------------
// Checked restore (P7)
// ---------------------------------------------------------------------------

export interface RestoreOptions {
  backupId: string;
  dryRun?: boolean;
  targetTenant?: string;
  targetWorkspace?: string;
}

/** Run a checked restore (captcha is supplied by the caller after confirmation). */
export async function restoreBackup(
  options: RestoreOptions,
  confirmationText: string
): Promise<RestoreResult> {
  const body: Record<string, unknown> = {
    backup_id: options.backupId,
    confirmation_text: confirmationText,
    dry_run: Boolean(options.dryRun),
  };
  if (options.targetTenant) body.target_tenant = options.targetTenant;
  if (options.targetWorkspace) body.target_workspace = options.targetWorkspace;

  // The route wraps its answer as `{restore: {...}}` on some paths and returns
  // the bare result on others; both are accepted.
  const parsed = await apiClient.post<RestoreResult & { restore?: RestoreResult }>(
    "/admin/restore/",
    body,
    TRANSFER_TIMEOUT_MS
  );
  return parsed.restore ?? parsed;
}

/** Download a snapshot document as a JSON file in the browser. */
export function downloadSnapshot(snapshot: SnapshotDocument, filename: string): void {
  const blob = new Blob([JSON.stringify(snapshot, null, 2)], {
    type: "application/json",
  });
  const url = URL.createObjectURL(blob);
  const anchor = document.createElement("a");
  anchor.href = url;
  anchor.download = filename;
  document.body.appendChild(anchor);
  anchor.click();
  anchor.remove();
  URL.revokeObjectURL(url);
}

export const dataTransferApi = {
  exportSnapshot,
  importSnapshot,
  restoreBackup,
  downloadSnapshot,
};
