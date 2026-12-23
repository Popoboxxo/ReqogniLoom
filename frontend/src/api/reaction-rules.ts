/**
 * ARCH-L1-001 ReactFrontend — Reaction rules API (SPEC-reaction-rules 6.7).
 *
 * Wraps the admin surface under `/api/v1/reaction-rules/`: rule CRUD,
 * validation (cycles + workspace hints), dry-run, jobs, the rule protocol
 * (audit-derived log) and capabilities (fields/functions/link types).
 *
 * The transport is the shared `apiClient` (cookie auth, CSRF, typed errors);
 * every write carries the HTTP method the backend route expects (`PUT`/`PATCH`
 * are both accepted for rule updates — the editor sends `PATCH`).
 */

import { apiClient, getList } from "./client";
import type { PaginatedResponse, UUID } from "../types";

/** Artifact types a rule can target (mirrors `ARTIFACT_TYPE_MODELS`). */
export const REACTION_ITEM_TYPES = [
  "Requirement",
  "StakeholderNeed",
  "ArchitectureElement",
  "TestCase",
  "GlossaryTerm",
  "Adr",
  "Risk",
  "Issue",
  "Goal",
  "MainGoal",
  "ChangeRequest",
  "Diagram",
  "Icd",
  "Document",
  "WorkItem",
  "TestPlan",
] as const;

export type ReactionItemType = (typeof REACTION_ITEM_TYPES)[number];

export type ReactionTriggerKind = "attributes_changed" | "transition";

export interface ReactionAttributesTrigger {
  kind: "attributes_changed";
  fields: string[];
}

export interface ReactionTransitionTrigger {
  kind: "transition";
  from?: string[];
  to: string[];
}

export type ReactionTrigger = ReactionAttributesTrigger | ReactionTransitionTrigger;

export type ReactionActionType =
  "warn" | "block" | "add_comment" | "set_value" | "recompute_linked";

export type ReactionDirection = "outgoing" | "incoming";

/**
 * One rule action. The wire shape is a discriminated union; the editor keeps
 * all optional fields on one interface so switching the action type does not
 * destroy the user's other inputs.
 */
export interface ReactionAction {
  type: ReactionActionType;
  text?: string;
  attribute?: string;
  expression?: string;
  link_type?: string;
  direction?: ReactionDirection;
  item_type?: string;
}

/** Matrix values are edited as strings; the server stores arbitrary JSON. */
export type ReactionMatrices = Record<string, Record<string, Record<string, string>>>;

export interface ReactionRule {
  id: UUID;
  /** `null` marks a tenant-wide rule. */
  workspace_id: UUID | null;
  key: string;
  name: string;
  item_type: string;
  active: boolean;
  order: number;
  trigger: ReactionTrigger;
  condition: string;
  actions: ReactionAction[];
  matrices: ReactionMatrices;
  error: string;
  version: number;
  created_at?: string | null;
  modified_at?: string | null;
}

export interface ReactionRuleWritePayload {
  /** Only sent on create; omitted on update so a rule keeps its scope. */
  workspace_id?: UUID | null;
  key: string;
  name: string;
  item_type: string;
  active: boolean;
  order: number;
  trigger: ReactionTrigger;
  condition: string;
  actions: ReactionAction[];
  matrices: ReactionMatrices;
  expected_version?: number;
}

export interface ReactionRuleValidationError {
  code: string;
  message: string;
}

export interface ReactionWorkspaceIssue {
  workspace_id: UUID;
  workspace_name: string;
  state: string;
}

export interface ReactionRuleValidationReport {
  errors: ReactionRuleValidationError[];
  cycle: string[][] | null;
  cycle_path?: string | null;
  workspace_issues: ReactionWorkspaceIssue[];
}

export interface ReactionRuleWarning {
  code: string;
  detail: string;
  rule?: string | null;
}

export interface ReactionRuleBlocked {
  rule_name: string;
  detail: string;
}

export interface ReactionRuleOutcome {
  changes: Record<string, unknown>;
  warnings: ReactionRuleWarning[];
  comments: string[];
  manual_overrides?: string[];
  blocked?: ReactionRuleBlocked;
}

/**
 * Dry-run response: either a single outcome or, for a transition rule called
 * without `to_state`, one outcome per configured target state.
 */
export interface ReactionRuleDryRunResponse extends Partial<ReactionRuleOutcome> {
  to_states?: string[];
  outcomes?: Record<string, ReactionRuleOutcome>;
}

export interface ReactionDryRunPayload {
  item_id: UUID;
  to_state?: string;
}

export type ReactionJobStatus =
  "queued" | "running" | "succeeded" | "partial" | "failed" | "cancelled";

export interface ReactionJob {
  id: UUID;
  rule_id: UUID | null;
  rule_name?: string | null;
  source_artifact_id: UUID | null;
  triggered_by_id: UUID | null;
  status: ReactionJobStatus;
  kind: string;
  workspace_id: UUID | null;
  item_type: string;
  total: number;
  changed: number;
  skipped: number;
  failed_count: number;
  errors: Record<string, unknown>[];
  loop_detected: boolean;
  resume_cursor: string;
  created_at?: string | null;
  modified_at?: string | null;
}

export interface ReactionRuleLogEntry {
  rule?: string | null;
  rule_id?: UUID | null;
  item_type: string;
  item_id: UUID;
  timestamp: string | null;
  actor: string;
  attribute?: string | null;
  old?: unknown;
  new?: unknown;
  code?: string | null;
  detail?: string | null;
  workspace_id?: UUID;
  artifact_id?: UUID;
}

export interface ReactionCapabilityField {
  type: string;
  kind: string;
  visible: boolean;
  editable: boolean | string;
  options?: unknown[];
  multiple: boolean;
  allow_external: boolean;
}

export interface ReactionCapabilities {
  item_type: string;
  fields: Record<string, ReactionCapabilityField>;
  functions: string[];
  link_types: Record<string, string[]>;
}

export interface ReactionRecomputePayload {
  workspace_id: UUID;
  item_type: string;
  resume_job_id?: UUID;
}

function nonEmptyQuery(
  params: Record<string, string | number | null | undefined>
): Record<string, string> {
  const query: Record<string, string> = {};
  for (const [key, value] of Object.entries(params)) {
    if (value !== undefined && value !== null && value !== "") {
      query[key] = String(value);
    }
  }
  return query;
}

export const reactionRulesApi = {
  list(
    params: { workspace_id?: UUID | null; item_type?: string } = {}
  ): Promise<PaginatedResponse<ReactionRule>> {
    return getList<ReactionRule>("/reaction-rules/", nonEmptyQuery(params));
  },

  get(id: UUID): Promise<ReactionRule> {
    return apiClient.get<ReactionRule>(`/reaction-rules/${id}/`);
  },

  create(payload: ReactionRuleWritePayload): Promise<ReactionRule> {
    return apiClient.post<ReactionRule>("/reaction-rules/", payload);
  },

  update(
    id: UUID,
    payload: ReactionRuleWritePayload & { expected_version?: number }
  ): Promise<ReactionRule> {
    return apiClient.patch<ReactionRule>(`/reaction-rules/${id}/`, payload);
  },

  remove(id: UUID): Promise<void> {
    return apiClient.delete<void>(`/reaction-rules/${id}/`);
  },

  validate(
    payload: ReactionRuleWritePayload & { rule_id?: UUID }
  ): Promise<ReactionRuleValidationReport> {
    return apiClient.post<ReactionRuleValidationReport>("/reaction-rules/validate/", payload);
  },

  dryRun(id: UUID, payload: ReactionDryRunPayload): Promise<ReactionRuleDryRunResponse> {
    return apiClient.post<ReactionRuleDryRunResponse>(`/reaction-rules/${id}/dry-run/`, payload);
  },

  listJobs(
    params: {
      workspace_id?: UUID | null;
      rule_id?: UUID | null;
      status?: string;
      page?: number;
    } = {}
  ): Promise<PaginatedResponse<ReactionJob>> {
    return getList<ReactionJob>("/reaction-rules/jobs/", nonEmptyQuery(params));
  },

  retryJob(id: UUID): Promise<ReactionJob> {
    return apiClient.post<ReactionJob>(`/reaction-rules/jobs/${id}/retry/`, {});
  },

  cancelJob(id: UUID): Promise<ReactionJob> {
    return apiClient.post<ReactionJob>(`/reaction-rules/jobs/${id}/cancel/`, {});
  },

  recompute(payload: ReactionRecomputePayload): Promise<ReactionJob> {
    return apiClient.post<ReactionJob>("/reaction-rules/recompute/", payload);
  },

  listLog(
    params: { workspace_id?: UUID | null; rule_id?: UUID | null; page?: number } = {}
  ): Promise<PaginatedResponse<ReactionRuleLogEntry>> {
    return getList<ReactionRuleLogEntry>("/reaction-rules/log/", nonEmptyQuery(params));
  },

  capabilities(workspaceId: UUID, itemType: string): Promise<ReactionCapabilities> {
    const query = new URLSearchParams({ workspace_id: workspaceId, item_type: itemType });
    return apiClient.get<ReactionCapabilities>(`/reaction-rules/capabilities/?${query.toString()}`);
  },
};
