/**
 * ARCH-L1-001 ReactFrontend — prompt template API (REQ-L2-PT-001, issue #119).
 *
 * leaf_id: COMP-RF-001 (WorkspaceSettings — admin configuration)
 * req_id:  REQ-L2-PT-001 (Tenant-scoped editable LLM prompt templates)
 *
 * Wraps the *slot* endpoints under /api/v1/prompt-templates/slots/, which
 * expose every prompt slot the AI-derivation flows use (not just the 4 the
 * older flat /prompt-templates/ facade carried) at both the tenant-global and
 * the per-workspace scope.
 *
 *   GET    /slots/[?workspace_id=]           → every slot with its per-scope state
 *   PUT    /slots/<name>/[?workspace_id=]    → publish a new version for that scope
 *   DELETE /slots/<name>/[?workspace_id=]    → drop that scope's override
 *
 * Resolution mirrors the backend (AiDerivationService._get_template_content):
 * workspace override → tenant-global default → factory default.
 */

import { apiClient } from "./client";

// ---------------------------------------------------------------------------
// Types
// ---------------------------------------------------------------------------

/**
 * Which level supplied an effective prompt value.
 *
 * `git-pinned` and `local` are the deployment-configured prompt source
 * (issue #2265): a read-only template tree outside the database.
 */
export type PromptSlotScope = "workspace" | "global" | "git-pinned" | "local" | "factory";

/**
 * Known provenance kinds of an effective prompt body.
 *
 * Kept as a documentation union only: {@link PromptSlotState.source_kind} is a
 * plain string because the backend may add kinds, and the UI must degrade
 * gracefully instead of failing to compile.
 */
export type PromptSourceKind = "workspace" | "global" | "git-pinned" | "local" | "factory";

/** One prompt slot with its content at every scope (GET/PUT/DELETE shape). */
export interface PromptSlotState {
  /** Template name, e.g. `need_to_sysreq`. Open-ended: MCP can add names. */
  name: string;
  /** Factory text, or `null` for a name introduced at runtime via MCP. */
  factory_default: string | null;
  /** Active tenant-global content, or `null` when never customised. */
  global_content: string | null;
  global_version: number | null;
  /** Active workspace override, or `null` when the workspace inherits. */
  workspace_content: string | null;
  workspace_version: number | null;
  has_workspace_override: boolean;
  /** The content that actually applies at the requested scope. */
  effective_content: string;
  effective_scope: PromptSlotScope;
  /**
   * Provenance of the effective body (issue #2265, surfaced in #2347):
   * `workspace` | `global` | `git-pinned` | `local` | `factory`.
   *
   * Optional because an older server may not send it; a missing value renders
   * no provenance badge rather than a wrong one.
   */
  source_kind?: string;
  /** Configured git ref when the source is `git-pinned`, else `null`. */
  source_ref?: string | null;
  /** Commit SHA the git ref resolved to (`git-pinned`) — the reproducibility anchor. */
  source_sha?: string | null;
  /** File path inside a `git-pinned`/`local` source, else `null`. */
  source_path?: string | null;
  /** Backend-provided short origin label, e.g. `git@v1.4.2` or `local:/prompts`. */
  source_label?: string;
  /** Code-bound variables this slot's render call supplies. */
  data_variables: string[];
  /** Config variables the effective body actually references. */
  config_variables: string[];
  /** `{placeholders}` nothing can fill — almost certainly typos. */
  unknown_placeholders: string[];
}

/** Read shape returned by GET /prompt-templates/slots/. */
export interface PromptSlotList {
  slots: PromptSlotState[];
  count: number;
  /** Echo of the requested workspace scope (`null` = tenant-global view). */
  workspace_id: string | null;
}

/**
 * One stage-1 finding (#2264). The codes are a stable wire vocabulary — the
 * editor maps them to CodeMirror diagnostics and never parses the message.
 */
export interface PromptValidationFinding {
  code:
    | "PROMPT_UNKNOWN_VAR"
    | "PROMPT_SLOT_VAR_MISMATCH"
    | "PROMPT_HARDOFF_VIOLATION"
    | "PROMPT_UNBALANCED"
    | "PROMPT_MISSING_REQUIRED"
    | "PROMPT_DUPLICATE_VAR"
    | "PROMPT_TOO_LONG"
    | "PROMPT_CONTRACT_MISSING"
    | string;
  severity: "error" | "warning";
  message: string;
  variable?: string | null;
  field?: string | null;
  /** Character offset the finding points at, when the backend can name one. */
  position?: number | null;
}

/** 200 body of POST /prompt-templates/slots/<name>/validate/ (stage 1). */
export interface PromptValidationResult {
  slot: string;
  content: string;
  source: "provided" | "workspace" | "global" | "factory";
  valid: boolean;
  findings: PromptValidationFinding[];
  counts: Record<string, number>;
  placeholders: string[];
  data_variables: string[];
  config_variables: string[];
  unknown_placeholders: string[];
  hard_off: boolean;
}

/**
 * The slots that have a stable, human-labelled meaning in the UI, in the order
 * they are presented. Any further slot the backend reports (e.g. a template
 * created under a custom name via MCP) is rendered after these, so the UI
 * never silently hides an editable template.
 */
export const KNOWN_PROMPT_SLOTS: readonly string[] = [
  "need_to_sysreq",
  "sysreq_to_arch_assign",
  "sysreq_decompose_next_level",
  "goal_aggregate",
  "testcase_derive",
  "architecture_to_risk",
  "workspace_to_glossary",
  "decision_to_adr",
  // Advisory quality assessment, one slot per assessable entity type
  // (Plan B/B5-T2, #378). Memory-free by design: the verdict judges the
  // artifact, not what the model remembers.
  "quality_requirement",
  "quality_adr",
  "quality_testcase",
  "quality_risk",
] as const;

// ---------------------------------------------------------------------------
// Client
// ---------------------------------------------------------------------------

/** Build the `?workspace_id=` suffix for a scope (empty for tenant-global). */
function scopeQuery(workspaceId?: string | null): string {
  return workspaceId ? `?workspace_id=${encodeURIComponent(workspaceId)}` : "";
}

export const promptTemplatesApi = {
  /**
   * List every prompt slot. Pass a `workspaceId` to also resolve that
   * workspace's overrides; omit it for the tenant-global view only.
   */
  async listSlots(workspaceId?: string | null): Promise<PromptSlotList> {
    return apiClient.get<PromptSlotList>(`/prompt-templates/slots/${scopeQuery(workspaceId)}`);
  },

  /**
   * Publish a new version of `name` for the given scope. Omitting
   * `workspaceId` writes the tenant-global default instead of an override.
   */
  async saveSlot(
    name: string,
    content: string,
    workspaceId?: string | null
  ): Promise<PromptSlotState> {
    return apiClient.put<PromptSlotState>(
      `/prompt-templates/slots/${encodeURIComponent(name)}/${scopeQuery(workspaceId)}`,
      { content }
    );
  },

  /**
   * Drop `name`'s override at the given scope. Clearing a workspace scope
   * restores the tenant-global default; clearing the tenant-global scope
   * restores the factory text. Returns the now-effective state.
   */
  async clearSlot(name: string, workspaceId?: string | null): Promise<PromptSlotState> {
    return apiClient.delete<PromptSlotState>(
      `/prompt-templates/slots/${encodeURIComponent(name)}/${scopeQuery(workspaceId)}`
    );
  },

  /**
   * Static (stage-1) validation of an unsaved editor buffer (#2264/#2263).
   *
   * `POST /prompt-templates/slots/<name>/validate/` is deterministic and
   * LLM-free; it answers the same structured findings the save path reports,
   * so the editor can mark an unknown placeholder *before* saving. Admin-only
   * on the server — a caller without the role gets a typed 403, which the
   * editor treats as "no server lint" rather than as a user-facing error.
   *
   * `signal` cancels a superseded request (the linter debounces, but a slow
   * response for an outdated body must not overwrite the current one).
   */
  async validateSlot(
    name: string,
    content: string,
    workspaceId?: string | null,
    signal?: AbortSignal
  ): Promise<PromptValidationResult> {
    return apiClient.post<PromptValidationResult>(
      `/prompt-templates/slots/${encodeURIComponent(name)}/validate/${scopeQuery(workspaceId)}`,
      { content },
      undefined,
      signal ? { signal } : undefined
    );
  },
};
