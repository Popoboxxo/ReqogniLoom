/**
 * TestCase and TestRun types.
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
// TestCase (mirrors TestCaseSerializer)
// ---------------------------------------------------------------------------

/**
 * The five Gherkin step kinds the backend distinguishes (issue #1564).
 *
 * These support types live here, next to the canonical `TestCase`, and are
 * re-exported from `api/testcases.ts` so every existing import path keeps
 * working (AUD-048: the TestCase shape was declared twice and drifted).
 */
export type StepType = "given" | "when" | "then" | "and" | "but";

/**
 * A single typed TestCase step, as persisted in the backend
 * `TestCase.steps` JSONField. The pre-#1564 shape `{ step, expected_result }`
 * is still accepted by every write path and is normalised on read (see
 * `utils/testSteps.ts`).
 */
export interface TestCaseStep {
  /** Stable backend-assigned id; absent on a not-yet-saved step. */
  id?: string;
  step_type: StepType;
  text: string;
}

/**
 * Real `TestCase.test_type` model column (#864, B6a) — mirrors
 * `persistence/models.py::TestCaseType` (lowercase wire values). Distinct from
 * the legacy Title-case `artifact_type` tag handled by the MCP/legacy service
 * path.
 */
export type TestCaseType =
  "system" | "integration" | "unit" | "inspection" | "analysis" | "demonstration";

/**
 * #424: provenance of a TestCase's content — mirror of
 * `persistence/models.py::TestCaseOrigin`.
 *
 * `ai_generated` + `reviewed === false` is exactly the pair the coverage
 * calculator excludes from verification evidence. `unknown` is system/
 * migration-owned (legacy rows) and is deliberately NOT client-writable
 * (spec section 4.4: serializer choices are `{manual, ai_generated}`).
 */
export type TestCaseOrigin = "manual" | "ai_generated" | "unknown";

/** #402: off-nominal classification — mirror of `ScenarioKind`. */
export type ScenarioKind = "nominal" | "off_nominal";

/**
 * #399: additive drift summary that `TestCaseViewSet.retrieve` (and the
 * Requirement retrieve) attach to their responses — `{drifted, count}`.
 * The full per-baseline detail lives behind
 * `GET /api/v1/artifacts/{id}/baseline-membership/` (`artifactsApi.
 * baselineMembership`), which the editor header calls once per open artifact.
 */
export interface BaselineDriftSummary {
  drifted: boolean;
  count: number;
}

/**
 * The ONE canonical TestCase shape (AUD-048).
 *
 * It is the union of what the two former declarations exposed: the
 * `@/types` view (suspect, the `SystemFieldValues` actor/priority fields,
 * linked requirement ids) and the `@/api/testcases` view (steps, test_type,
 * origin/reviewed/scenario_kind/baseline_drift). Consumers no longer see a
 * different TestCase depending on their import path; `api/testcases.ts`
 * re-exports this interface.
 */
export interface TestCase extends SystemFieldValues, ManualOverrideFields {
  id: UUID;
  workspace_id: UUID;
  /**
   * #399 (MAJOR-1): the backing Artifact id, distinct from the TestCase pk —
   * the baseline-membership endpoint and `affected_item_ids` prefill key on
   * Artifact ids, never on the entity pk.
   */
  artifact_id?: UUID;
  title: string;
  description: string;
  status: string;
  steps?: TestCaseStep[];
  /** #864: real `TestCase.test_type` column; `null` when not set. */
  test_type?: TestCaseType | null;
  suspect?: boolean;
  /**
   * #424: content provenance. Absent on responses from a backend older than
   * cluster 5 — treat `undefined` as "not asserted", never as `manual`.
   */
  origin?: TestCaseOrigin;
  /**
   * #424: human content sign-off, derived server-side from `origin` at create
   * time (`manual` → `true`, `ai_generated` → `false`) and toggled only
   * through `POST /testcases/{id}/review/`. Read-only in the serializer.
   */
  reviewed?: boolean;
  /** #402: nominal (default) or off-nominal scenario category. */
  scenario_kind?: ScenarioKind;
  /**
   * #2351: the Requirement side of this TestCase's `verifies` links
   * (read-only response representation, sorted, `[]` not null). The singular
   * `linked_requirement_id` is the write field; this plural list must never
   * be sent back on a PATCH.
   */
  linked_requirement_ids?: UUID[];
  /** #399: additive baseline-drift summary on the detail retrieve. */
  baseline_drift?: BaselineDriftSummary;
  version: number;
  uid?: string;
  custom_fields?: CustomFields;
  created_at: ISODateTime;
  updated_at: ISODateTime;
  /** Write-response reaction-rule warnings (absent when empty; never on GET). */
  warnings?: RuleWarning[];
}

// ---------------------------------------------------------------------------
// TestRun (REQ-L2-AS-030)
// ---------------------------------------------------------------------------

export interface TestRunResult {
  id: UUID;
  test_run_id: UUID;
  test_case_id: UUID | null;
  test_case_title: string;
  status: "passed" | "failed" | "blocked" | "not_run";
  message: string;
  duration_ms: number | null;
  executed_at: ISODateTime | null;
  created_at: ISODateTime;
}

export interface TestRunResultSummary {
  total: number;
  passed: number;
  failed: number;
  blocked: number;
  not_run: number;
}

export interface TestRun {
  id: UUID;
  workspace_id: UUID;
  name: string;
  status: "in_progress" | "passed" | "failed" | "partial" | "closed";
  ci_job_id: string;
  started_at: ISODateTime | null;
  finished_at: ISODateTime | null;
  result_summary: TestRunResultSummary;
  version: number;
  uid?: string;
  created_at: ISODateTime;
  updated_at: ISODateTime;
}
