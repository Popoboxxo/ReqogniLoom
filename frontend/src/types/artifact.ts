/**
 * Generic artifact and governed artifact types (ADR/Risk/Issue/Goal).
 *
 * Split out of the monolithic `types/index.ts` (F-16); re-exported by the
 * `@/types` barrel so existing import paths stay stable. Definitions are
 * moved verbatim.
 */

import type {
  CustomFields,
  ISODateTime,
  ManualOverrideFields,
  SystemFieldValues,
  UUID,
  RuleWarning,
} from "./common";

// ---------------------------------------------------------------------------
// ArtifactKind
// ---------------------------------------------------------------------------

/**
 * The artifact kinds the ArtifactInspector sidebar is reused across. Order is
 * fixed and matches the design contract in docs/UI_STANDARDS.md §4.0.
 *
 * Lives in the shared type layer (M-1022) instead of the inspector's own
 * `components/shared/ArtifactInspector/types.ts`: the API barrel re-exports it
 * as a public type contract, and an `api/` module must not depend on a UI
 * component module. The inspector types re-export it, so its import path
 * there stays unchanged.
 *
 * As of REQ-142 all 10 kinds expose `/versions/` and `/diff/` REST
 * endpoints on the backend — diagram and glossary were the last two,
 * backed by their immutable DiagramVersion / GlossaryTermVersion history
 * tables (see ArtifactDiffService.list_versions_for_diagram /
 * .diff_for_diagram / .list_versions_for_glossary_term /
 * .diff_for_glossary_term).
 */
export type ArtifactKind =
  | "icd"
  | "diagram"
  | "adr"
  | "risk"
  | "issue"
  | "glossary"
  | "stakeholderNeed"
  | "requirement"
  | "architecture"
  | "testCase"
  | "goal"
  | "mainGoal";

// ---------------------------------------------------------------------------
// Artifact (mirrors ArtifactSerializer)
// ---------------------------------------------------------------------------

export interface Artifact {
  id: UUID;
  workspace_id: UUID;
  artifact_type: string;
  parent_id: UUID | null;
  custom_fields?: CustomFields;
  version: number;
  created_at: ISODateTime;
  updated_at: ISODateTime;
}

// ---------------------------------------------------------------------------
// ADR (mirrors AdrSerializer, REQ-L1-029)
// ---------------------------------------------------------------------------

export type AdrStatus = "Draft" | "In Review" | "Approved" | "Rejected" | "Superseded" | "Deleted"; // REQ-006: soft-delete marker; set by backend delete endpoint

export interface Adr extends SystemFieldValues, ManualOverrideFields {
  id: UUID;
  workspace_id: UUID;
  // The backing Artifact id (`Adr.artifact`) — published by `AdrSerializer`
  // since #1763 (`artifact_id`, read-only) and the id space the comment route
  // and the Inspector's comments tab key on. Never use it for versions/diff:
  // those are keyed by the Adr entity id.
  artifact_id?: UUID;
  title: string;
  description: string;
  context: string;
  consequences: string;
  status: AdrStatus;
  version: number;
  uid?: string;
  created_at: ISODateTime;
  updated_at: ISODateTime;
  /** Write-response reaction-rule warnings (absent when empty; never on GET). */
  warnings?: RuleWarning[];
}

// ---------------------------------------------------------------------------
// Goal / MainGoal (mirror GoalSerializer/MainGoalSerializer, REQ-L2-TE-020)
// ---------------------------------------------------------------------------

/**
 * Goal — lineage-versioned workspace artifact (Variante A: every edit creates
 * a new row sharing the same `lineage_id`).
 */
export interface Goal extends SystemFieldValues, ManualOverrideFields {
  id: UUID;
  workspace_id: UUID;
  /** Owning Artifact — the key for workspace custom fields (REQ-016). */
  artifact_id?: UUID;
  lineage_id: UUID;
  sequence_number: number;
  title: string;
  description: string;
  status: string;
  version: number;
  created_at: ISODateTime;
  updated_at: ISODateTime;
  /** Write-response reaction-rule warnings (absent when empty; never on GET). */
  warnings?: RuleWarning[];
}

/**
 * MainGoal — single workspace-scoped version chain (not lineage-based like
 * Goal). `source` distinguishes an LLM-aggregated draft from a manually
 * authored one; `approve` transitions a draft to `Freigegeben`.
 */
export interface MainGoal {
  id: UUID;
  workspace_id: UUID;
  /**
   * #1763 / B2.0-4: the backing generic Artifact UUID — the only id space
   * `GET|POST /artifacts/<pk>/comments/` accepts. Projected by
   * `MainGoalSerializer` (`artifact_id`, read-only) and `_main_goal_to_dict`
   * since #1762/M4. Optional because hand-built fixtures and pre-B2.0-4
   * responses omit it; the inspector then renders no comments tab
   * (spec §4.3) instead of calling the route with the entity id.
   */
  artifact_id?: UUID;
  sequence_number: number;
  /**
   * #2492: derived from `content` by the server (MainGoal has no title
   * column) so a generic artifact list can label the row.
   */
  title?: string;
  content: string;
  source: "ai" | "manual";
  generated_from_goal_ids?: string[];
  status: string;
  version: number;
  created_at: ISODateTime;
  updated_at: ISODateTime;
  /**
   * UI-28 (Systemaudit 2026-08-27 AP-5): only ever `true`/`false` on the
   * response of `POST /main-goals/generate/` — every other MainGoal
   * response omits it (not a persisted field, see MainGoalSerializer).
   */
  is_mock_fallback?: boolean;
  /** Write-response reaction-rule warnings (absent when empty; never on GET). */
  warnings?: RuleWarning[];
}

// ---------------------------------------------------------------------------
// Risk (mirrors RiskSerializer, REQ-L1-029)
// ---------------------------------------------------------------------------

export type RiskProbability = "low" | "medium" | "high";
export type RiskImpact = "low" | "medium" | "high";
export type RiskSeverity = "low" | "medium" | "high";
export type RiskCategory = "technical" | "operational" | "organizational" | "business";
export type RiskStatus = "Identified" | "Monitored" | "Mitigated" | "Accepted" | "Closed";

export interface Risk extends ManualOverrideFields {
  id: UUID;
  workspace_id: UUID;
  // The backing Artifact id — published by `RiskSerializer` since #1763.
  // Comment route / Inspector comments tab only; versions/diff use `id`.
  artifact_id?: UUID;
  title: string;
  description: string;
  probability: RiskProbability;
  impact: RiskImpact;
  risk_score: number;
  /**
   * UI-39 (Systemaudit 2026-08-27 AP-5): FMEA detectability score
   * (1=easy to detect .. 10=impossible), mirrors RiskSerializer.detection.
   */
  detection?: number;
  /**
   * UI-39: Risk Priority Number (probability × impact × detection),
   * read-only computed property (RiskSerializer.rpn).
   */
  rpn?: number;
  /**
   * SPEC-reaction-rules 7.4 / A-05: computed by the tenant-wide
   * `risk_severity` reaction rule, and nullable since migration 0173.
   * `null` means "nicht bewertet" (not assessed) and must never be read as
   * `low`: consumers have to handle the empty value explicitly.
   */
  severity: RiskSeverity | null;
  category: RiskCategory;
  owner: string;
  /**
   * REQ-L1-029 (FMEA): structured User FK for risk assignment, mirrors
   * RiskSerializer.owner_user_id (kept alongside the legacy free-text
   * `owner` field). Task 19: the attribute-definition bootstrap serves this
   * under the same name (see bootstrap_attribute_definitions.py's
   * WIDGET_FIELD_ALIASES — the raw Django FK field is named `owner_user`,
   * aliased to match this serializer field).
   */
  owner_user_id?: UUID | null;
  /** Read-only display label for `owner_user_id` (RiskSerializer.owner_user_display). */
  owner_user_display?: string | null;
  mitigation_strategy: string;
  status: RiskStatus;
  version: number;
  uid?: string;
  created_at: ISODateTime;
  updated_at: ISODateTime;
  /** Write-response reaction-rule warnings (absent when empty; never on GET). */
  warnings?: RuleWarning[];
}

// ---------------------------------------------------------------------------
// Issue (mirrors IssueSerializer, REQ-L1-029)
// ---------------------------------------------------------------------------

export type IssueSeverity = "critical" | "high" | "medium" | "low";
export type IssueCategory = "defect" | "improvement" | "documentation" | "question";
export type IssueStatus = "open" | "in_progress" | "resolved" | "closed" | "wontfix";

export interface Issue extends SystemFieldValues, ManualOverrideFields {
  id: UUID;
  workspace_id: UUID;
  // The backing Artifact id — published by `IssueSerializer` since #1763.
  // Comment route / Inspector comments tab only; versions/diff use `id`.
  artifact_id?: UUID;
  title: string;
  description: string;
  severity: IssueSeverity;
  category: IssueCategory;
  status: IssueStatus;
  tags: string[];
  /**
   * Task 20 finding: `IssueSerializer` never declared this field at all
   * (mirrors Task 19's `owner_user_id` finding on Risk) even though
   * `IssueService.create_issue`/`update_issue` both already accept and
   * persist it — via REST, every save silently discarded it and every read
   * came back empty (the MCP generic tool group was unaffected: it forwards
   * arbitrary params straight to the service, bypassing this serializer).
   * Fixed at the serializer/view layer alongside this migration.
   */
  due_date?: ISODateTime | null;
  version: number;
  uid?: string;
  created_at: ISODateTime;
  updated_at: ISODateTime;
  /** Write-response reaction-rule warnings (absent when empty; never on GET). */
  warnings?: RuleWarning[];
}
