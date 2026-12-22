/**
 * Git prompt libraries API (issue #2265 follow-up).
 *
 * Wraps /api/v1/system/prompt-sources/ — the admin surface for the prompt
 * libraries that used to be configurable only through PROMPT_SOURCE_*
 * environment variables. Admin-only on every method.
 *
 * The access token is write-only: it is sent on create/update and never
 * returned. A reader only learns `auth_token_is_set`.
 */

import { apiClient } from "./client";

/** One configured prompt library (never carries the access token). */
export interface PromptSource {
  id: string;
  label: string;
  repo_url: string;
  /** Pinned tag or commit SHA — a branch name is refused by the backend. */
  ref: string;
  path: string;
  is_enabled: boolean;
  priority: number;
  auth_token_is_set: boolean;
  last_checked_at: string | null;
  last_check_ok: boolean | null;
  last_check_message: string;
  last_resolved_sha: string;
  created_at: string | null;
  modified_at: string | null;
}

/** The PROMPT_SOURCE_* deployment configuration, secret-free. */
export interface PromptSourceEnvFallback {
  mode: string;
  repo?: string | null;
  ref?: string | null;
  path?: string | null;
  local_dir?: string | null;
  cache_dir?: string | null;
  auth_configured?: boolean;
  /** True while this tenant has no enabled source row. */
  is_active: boolean;
  error?: string | null;
}

export interface PromptSourceList {
  sources: PromptSource[];
  env_fallback: PromptSourceEnvFallback;
}

export interface PromptSourceWrite {
  label?: string;
  repo_url?: string;
  ref?: string;
  path?: string;
  /** Write-only. An empty string clears a stored token. */
  auth_token?: string;
  is_enabled?: boolean;
  priority?: number;
}

export interface PromptSourceTestResult {
  ok: boolean;
  message: string;
  sha: string;
  slot_names: string[];
  source: PromptSource;
}

export interface PromptLibraryEntry {
  name: string;
  source_id: string;
}

export interface PromptLibraryListing {
  prompts: PromptLibraryEntry[];
  count: number;
}

export interface PromptLibraryBody {
  name: string;
  content: string;
  provenance: {
    kind: string;
    ref: string | null;
    sha: string | null;
    path: string | null;
    version: number | null;
    label: string;
  };
}

/** One advisory static-validation finding reported for an imported body. */
export interface PromptLibraryFinding {
  code: string;
  severity: string;
  message: string;
}

export interface PromptLibraryImportResult {
  slot: unknown;
  imported_from: PromptLibraryBody["provenance"];
  /** Advisory only — the import succeeded regardless of these findings. */
  findings: PromptLibraryFinding[];
}

const BASE = "/system/prompt-sources/";

export const promptSourcesApi = {
  async list(): Promise<PromptSourceList> {
    return apiClient.get<PromptSourceList>(BASE);
  },
  async create(payload: PromptSourceWrite): Promise<PromptSource> {
    return apiClient.post<PromptSource>(BASE, payload);
  },
  async update(id: string, payload: PromptSourceWrite): Promise<PromptSource> {
    return apiClient.patch<PromptSource>(`${BASE}${id}/`, payload);
  },
  async remove(id: string): Promise<void> {
    await apiClient.delete<void>(`${BASE}${id}/`);
  },
  async test(id: string): Promise<PromptSourceTestResult> {
    return apiClient.post<PromptSourceTestResult>(`${BASE}${id}/test/`, {});
  },
  async listPrompts(id: string): Promise<PromptLibraryListing> {
    return apiClient.get<PromptLibraryListing>(`${BASE}${id}/prompts/`);
  },
  async readPrompt(id: string, slot: string): Promise<PromptLibraryBody> {
    return apiClient.get<PromptLibraryBody>(
      `${BASE}${id}/prompts/${encodeURIComponent(slot)}/`
    );
  },
  /** Publishes the library body as an editable template version. */
  async importPrompt(
    id: string,
    slot: string,
    workspaceId?: string
  ): Promise<PromptLibraryImportResult> {
    const query = workspaceId ? `?workspace_id=${encodeURIComponent(workspaceId)}` : "";
    return apiClient.post<PromptLibraryImportResult>(
      `${BASE}${id}/prompts/${encodeURIComponent(slot)}/import/${query}`,
      {}
    );
  },
};
