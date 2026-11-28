/**
 * ARCH-L1-001 ReactFrontend — Change Requests API.
 *
 * leaf_id: COMP-AS-021 (ChangeRequest), plan slice S6.1
 * req_id:  REQ-157 (Change Request / CCB), AC-14 (CR detail view)
 *
 * Wraps /api/v1/change-requests/. Two call sites:
 *
 * 1. The #399 drift shortcut in the artifact editor header: a drifted,
 *    baselined artifact offers a direct entry into the CCB path, pre-filling
 *    the artifact as an affected item.
 * 2. The CR detail view (`/change-requests/:id`, plan S6.2). It reads the
 *    approver-facing `impact_context` DTO (spec 2026-11-28 §4.7) and renders
 *    change set, analysis run, findings with effect chains and the typed
 *    warning list.
 *
 * `affected_item_ids` is a write-only serializer field (spec section 4.4) and
 * the server validates the ids workspace-/tenant-scoped
 * (`ChangeRequestService._validate_affected_items`).
 *
 * ## Write surface
 *
 * S5.6 dispositions/adoption are REST-only **because the MCP transport is
 * API-key-only and these routes require a human session** (spec §4.6, AC-27) —
 * the SPA is a REST client, so it calls them directly:
 * `PATCH .../impact-findings|impact-chains/{id}/` and `POST .../adopt/` (plus
 * the truncation waiver, declared for the follow-up UI).
 *
 * Starting an analysis (`POST .../analyze-impact/`) is still not called from
 * this module: that control names its follow-up slice instead of sending a
 * request whose preconditions (policy ceiling, change-set revision) the view
 * does not collect yet.
 *
 * `updateAddendum` remains the free-text addendum write (`PATCH` accepting
 * `impact_assessment` + `impact_override_reason`, spec §4.4 / S5.5).
 */

import { apiClient } from "./client";
import {
  workflowTransitionsApi,
  type WorkflowTransitionsResponse,
  type WorkflowTransitionResult,
} from "./workflow-transitions";
import type { ISODateTime, UUID } from "../types";

// ---------------------------------------------------------------------------
// Existing CR read/write shapes
// ---------------------------------------------------------------------------

/**
 * Actor wire form of the artifact system fields (spec section 4):
 * `{kind: "user", id}` or `{kind: "external", name}`.
 */
export interface ChangeRequestActor {
  kind: "user" | "external" | string;
  id?: string | null;
  name?: string | null;
}

/** Mirror of the subset of `ChangeRequestSerializer` the shortcut reads back. */
export interface ChangeRequest {
  id: UUID;
  workspace_id: UUID;
  /**
   * Id of the backing Artifact (#1763 parity). The Inspector's comment,
   * version and trace panels are Artifact-addressed, so this is the id to
   * use there — never the CR's own `id`. Nullable for pre-Phase-3 rows.
   */
  artifact_id?: UUID | null;
  title: string;
  description?: string;
  status: string;
  version: number;
  /**
   * Spec §4.6 / S3.7 detail-only fields. `impact_summary` is the generated
   * gate artefact; `impact_source` names where it came from (none | analysis |
   * manual | hybrid) and `summary_run_id` / `impact_generated_at` are its
   * provenance. Absent on the list response by design.
   */
  impact_summary?: string;
  summary_run_id?: UUID | null;
  impact_source?: ImpactSource;
  impact_generated_at?: ISODateTime | null;
  /** Free-text addendum (spec §4.4); not gate-relevant. */
  impact_assessment?: string;
  /** Mandatory justification once the addendum is written (S5.5). */
  impact_override_reason?: string;
  change_reason?: string;
  requestor_id?: UUID | null;
  /**
   * Artifact-level actor fields (`artifact_system_fields`). The requestor's
   * *display name* is not part of the CR contract — only `requestor_id` is —
   * so a UI that wants a name reads an externally named reporter, otherwise it
   * shows a short id. See the CR detail view's provenance note.
   */
  reporter?: ChangeRequestActor | null;
  owner?: ChangeRequestActor | null;
  baseline_id?: UUID | null;
  created_at?: ISODateTime;
  updated_at?: ISODateTime;
}

export interface CreateChangeRequestPayload {
  workspace_id: UUID;
  title: string;
  description?: string;
  /** Write-only: artifacts to register as affected items of the new CR. */
  affected_item_ids?: UUID[];
}

/**
 * Body of `PATCH /change-requests/{id}/` for the impact addendum (S6.3).
 *
 * The backend forces `impact_source="hybrid"` and demands a non-empty
 * `impact_override_reason` as soon as a non-empty `impact_assessment` arrives
 * (`ChangeRequestService.update_change_request`), so both go together.
 */
export interface UpdateImpactAddendumPayload {
  impact_assessment: string;
  impact_override_reason: string;
}

// ---------------------------------------------------------------------------
// Impact context DTO (spec §4.7, contract_version 1)
// ---------------------------------------------------------------------------

/** Where the persisted `impact_summary` came from. */
export type ImpactSource = "none" | "analysis" | "manual" | "hybrid";

/** `ChangeImpactRun.status` choices (persistence.models). */
export type ImpactAnalysisStatus = "pending" | "running" | "completed" | "failed";

/** `ChangeImpactFinding.severity` choices — gate relevance, deterministic. */
export type ImpactSeverity = "info" | "warning" | "blocking";

/** `ChangeImpactFinding.origin` choices. */
export type ImpactFindingOrigin = "deterministic" | "semantic";

/**
 * `ChangeImpactFinding.disposition` choices. Declared for the read-side display
 * and for the S5.6 write API; no function here writes one.
 */
export type ImpactDisposition =
  | "open"
  | "accepted"
  | "mitigated"
  | "rejected"
  | "waived";

/**
 * The closed warning enum of spec §4.7. Additive only: the server never renames
 * or removes a code, so the view's switch can fall back for an unknown one.
 */
export type ImpactWarningCode =
  | "impact_analysis_stale"
  | "impact_analysis_not_available"
  | "graph_truncated"
  | "findings_truncated"
  | "audit_section_hidden"
  | "item_hidden"
  | "policy_clamped"
  | "finding_outdated"
  | "change_set_item_without_trace"
  | "no_baseline"
  | "truncated_scope";

/** One typed warning (`{"code", "detail"}`) — never a free-form string. */
export interface ImpactWarning {
  code: ImpactWarningCode;
  detail?: string | null;
}

/** `change_request` header block of the impact context. */
export interface ImpactChangeRequestHeader {
  id: UUID;
  title: string;
  status: string;
  change_reason: string;
  impact_source: ImpactSource;
  baseline_id: UUID | null;
}

/**
 * One change-set row. `lock_version` is `Artifact.version` (optimistic
 * counter) and is deliberately separate from `revision` (latest recorded
 * `ArtifactVersion`, `null` when none exists) — spec §4.6.
 */
export interface ImpactAffectedItem {
  artifact_id: UUID;
  entity_id: UUID | null;
  entity_type: string;
  uid: string | null;
  title: string | null;
  status: string | null;
  lock_version: number;
  revision: number | null;
  change_action: string;
  version_before: number | null;
  version_after: number | null;
  /** Pre-change snapshot; shape depends on the artifact type. */
  state_before: Record<string, unknown> | null;
  state_after: Record<string, unknown> | null;
  removed_reason: string | null;
}

/** Per-key provenance of the effective impact policy (spec §4.2.6). */
export type ImpactPolicySource = "workspace" | "global" | "default";

/**
 * Effective impact policy plus, per key, the level it was resolved from.
 * Keys are the `change_impact.*` registry names (`trigger`, `semantic_edges`,
 * `max_depth`, `max_nodes`, `min_weight`, `llm_annotation`).
 */
export interface ImpactPolicy {
  effective: Record<string, unknown>;
  source: Record<string, ImpactPolicySource>;
}

/** The analysis light-profile embedded in `impact_context.latest_analysis`. */
export interface ImpactLatestAnalysis {
  id: UUID;
  status: ImpactAnalysisStatus;
  finished_at: ISODateTime | null;
  algorithm_version: string;
  truncated: boolean;
  llm_used: boolean;
  /**
   * Gate-fingerprint verdict. The S2 read reports `false` ("not checked yet")
   * until S5 wires the engine comparison — see the service's TODO(S5).
   */
  stale: boolean;
}

/** One hop of an effect chain, enriched with display metadata (no N+1). */
export interface ImpactChainHop {
  artifact_id: UUID;
  /** Human-readable identifier, e.g. "REQ-L1-007". `null` when unresolved. */
  uid: string | null;
  title: string | null;
  link_type: string | null;
  direction: "incoming" | "outgoing" | string | null;
  suspect: boolean;
  weight: number;
}

/** One effect chain (path) from the change set to the finding's artifact. */
export interface ImpactChain {
  /** Persisted chain row id — the address of `PATCH .../impact-chains/{id}/`. */
  id: UUID;
  path_hash: string;
  weight: number;
  path: ImpactChainHop[];
  /** Chain-level disposition; `null` means "inherit the finding's". */
  disposition: ImpactDisposition | null;
  /** Chain disposition, or the finding's when the chain has none. */
  effective_disposition: ImpactDisposition;
  /** Audit note of the override (S5.6). */
  note?: string;
  /** Optimistic-lock counter of the chain row (the `If-Match` source). */
  version: number;
  /** Set when the chain was carried over from an earlier run. */
  inherited_from_run_id: UUID | null;
}

/** One finding row with at most three chains (server-side cap). */
export interface ImpactFinding {
  /** Persisted finding row id — the address of the S5.6 write routes. */
  id: UUID;
  artifact_id: UUID;
  entity_id: UUID | null;
  entity_type: string;
  uid: string | null;
  title: string | null;
  hop_distance: number;
  weight: number;
  severity: ImpactSeverity;
  origin: ImpactFindingOrigin;
  via_link_types: string[];
  chains: ImpactChain[];
  disposition: ImpactDisposition;
  effective_disposition: ImpactDisposition;
  /** Audit note of the disposition (S5.6). */
  note?: string;
  /** Optimistic-lock counter of the finding row (the `If-Match` source). */
  version: number;
  gate_open: boolean;
  inherited_from_run_id: UUID | null;
  rationale: string;
}

/** Aggregate impact statistics over the *visible* projection only. */
export interface ImpactStats {
  count_by_type: Record<string, number>;
  blocking_count: number;
  max_weight: number;
  fan_out_max: number;
  unlinked_change_set_items: number;
}

/** Requirement coverage restricted to the affected requirements. */
export interface ImpactCoverage {
  requirements_affected: number;
  covered: number;
  uncovered: number;
  /** Requirement *entity* ids (same id space as `requirement.get`). */
  uncovered_ids: UUID[];
}

/** Linked test evidence; `aggregation` names how the status was derived. */
export interface ImpactTestEvidence {
  linked_test_cases: number;
  last_run_status: string | null;
  aggregation: string;
}

/** One gated SE-Auditor finding (empty for non-Approver/Admin callers). */
export interface ImpactAuditFinding {
  rule_id: string;
  severity: string;
  message: string;
  artifact_ids: UUID[];
}

/**
 * The CR's configuration baseline. `drift` is **omitted** (not `false`) when
 * the drift path could not answer — spec §4.7 forbids a made-up value.
 */
export interface ImpactBaseline {
  id: UUID;
  name: string;
  drift?: boolean;
}

/** The full `impact_context` response (contract_version 1). */
export interface ChangeRequestImpactContext {
  contract_version: number;
  change_request: ImpactChangeRequestHeader;
  affected_items: ImpactAffectedItem[];
  policy: ImpactPolicy;
  /** `null` while no run exists (plus `impact_analysis_not_available`). */
  latest_analysis: ImpactLatestAnalysis | null;
  findings: ImpactFinding[];
  findings_count: number;
  findings_page: number;
  findings_page_size: number;
  findings_truncated: boolean;
  graph_truncated: boolean;
  impact_stats: ImpactStats;
  coverage: ImpactCoverage;
  test_evidence: ImpactTestEvidence;
  audit_findings: ImpactAuditFinding[];
  baseline: ImpactBaseline | null;
  warnings: ImpactWarning[];
}

/** One analysis run (`GET .../impact-runs/{run_id}/`). */
export interface ImpactRun {
  id: UUID;
  change_request: UUID;
  workspace_id: UUID;
  baseline_id: UUID | null;
  status: ImpactAnalysisStatus;
  trigger: "manual" | "on_submit" | "on_write" | "scheduled";
  algorithm_version: string;
  roots_source: "change_set" | "explicit";
  gate_eligible: boolean;
  root_item_ids: UUID[];
  visited_node_ids: UUID[];
  graph_fingerprint: string | null;
  gate_fingerprint: string | null;
  affected_items_hash: string | null;
  catalog_hash: string | null;
  policy_hash: string | null;
  node_count: number;
  edge_count: number;
  path_count: number;
  truncated: boolean;
  truncated_reason: string | null;
  include_semantic: boolean;
  forced: boolean;
  pinned: boolean;
  llm_used: boolean;
  llm_provider: string | null;
  llm_model: string | null;
  prompt_version: string | null;
  /** Failure reason of a `failed` run — the only place the reason is exposed. */
  error: string | null;
  started_at: ISODateTime | null;
  finished_at: ISODateTime | null;
  heartbeat_at: ISODateTime | null;
  created_at: ISODateTime;
}

/** One page of findings in the project pagination envelope. */
export interface ImpactFindingsPage {
  count: number;
  /** Next page number, or `null` (this sub-resource returns no absolute URLs). */
  next: number | null;
  previous: number | null;
  page: number;
  page_size: number;
  max_page_size: number;
  results: ImpactFinding[];
}

/** Query for the standalone findings sub-resource. */
export interface ImpactFindingsQuery {
  page?: number;
  page_size?: number;
  disposition?: ImpactDisposition;
}

/** Query for the embedded findings page of the impact context. */
export interface ImpactContextQuery {
  findings_page?: number;
  findings_page_size?: number;
}

/**
 * Body of the (not yet exposed) analyze action — declared so the S4/S5 slice
 * can add the call without reshaping the view's params. **No function in this
 * module sends it.**
 */
export interface AnalyzeImpactPayload {
  baseline_id?: UUID | null;
  include_semantic?: boolean;
  /** Admin/Approver only on the server side (bypasses the staleness gate). */
  force?: boolean;
}

// ---------------------------------------------------------------------------
// S5.6 write contracts — dispositions, adoption, truncation waiver
// ---------------------------------------------------------------------------

/**
 * One persisted disposition row as the write routes return it
 * (`PATCH .../impact-findings/{id}/`, `PATCH .../impact-chains/{id}/`).
 *
 * `version` is the row's optimistic-lock counter and the source of the value
 * to echo as `If-Match` on the next write: `If-Match: "<version>"` answers
 * **412** on a mismatch, a stale body `expected_version` answers **409**.
 */
export interface ImpactDispositionRow {
  id: UUID;
  artifact_id: UUID;
  entity_type: string;
  disposition: ImpactDisposition | null;
  /** Chain only: the finding's disposition when the chain has no override. */
  effective_disposition: ImpactDisposition;
  note: string;
  decided_by: UUID | null;
  decided_at: ISODateTime | null;
  inherited_from_run_id: UUID | null;
  version: number;
  weight?: number;
  severity?: ImpactSeverity;
  origin?: ImpactFindingOrigin;
  via_link_types?: string[];
  gate_open?: boolean;
  hop_distance?: number;
}

/** Body of the finding/chain disposition PATCH. `null` clears a chain override. */
export interface SetImpactDispositionPayload {
  disposition: ImpactDisposition | null;
  note?: string;
  /** Fallback when the caller cannot send `If-Match`. */
  expected_version?: number;
}

/** `PATCH .../impact-findings/{finding_id}/` response. */
export interface SetFindingDispositionResult {
  finding: ImpactDispositionRow;
  run_id: UUID;
  change_request_id: UUID;
}

/** `PATCH .../impact-chains/{chain_id}/` response. */
export interface SetChainDispositionResult {
  chain: ImpactDispositionRow;
  finding_id: UUID;
  run_id: UUID;
  change_request_id: UUID;
  path_hash: string;
}

/** One adopted affected-item row (`POST .../adopt/`). */
export interface AdoptedAffectedItem {
  id: UUID;
  item_id: UUID;
  entity_type: string;
  change_action: string;
  origin: string;
  version_before: number | null;
  state_before: Record<string, unknown> | null;
  rationale: string;
  removed_reason: string;
  version: number;
}

/**
 * `POST .../impact-findings/{finding_id}/adopt/` response. `created` is
 * `false` on an **idempotent** re-adopt (the route answers 200 then, 201 on
 * creation); a contradicting existing row answers 409 `CONFLICT`.
 */
export interface AdoptFindingResult {
  created: boolean;
  affected_item: AdoptedAffectedItem;
}

/** Body of `POST .../waive-truncated-impact/`. */
export interface WaiveTruncatedImpactPayload {
  run_id: UUID;
  reason: string;
  /** ISO-8601, future-dated, at most 30 days out. */
  expires_at: string;
  expected_version?: number;
}

/** Build the `If-Match` header for a disposition row's `version`. */
function ifMatchHeader(version: number | undefined): Record<string, string> | undefined {
  return version === undefined ? undefined : { "If-Match": `"${version}"` };
}

// ---------------------------------------------------------------------------
// Client
// ---------------------------------------------------------------------------

function impactQuery(
  params: Record<string, string | number | undefined>,
): string {
  const search = new URLSearchParams();
  for (const [key, value] of Object.entries(params)) {
    if (value === undefined || value === "") continue;
    search.set(key, String(value));
  }
  const qs = search.toString();
  return qs ? `?${qs}` : "";
}

export const changeRequestsApi = {
  create(payload: CreateChangeRequestPayload): Promise<ChangeRequest> {
    return apiClient.post<ChangeRequest>("/change-requests/", payload);
  },

  /**
   * F4.5: read one change request back (its current workflow `status`).
   *
   * There is no separate CR *list* view in this SPA (O2: the entry is the
   * reviews queue and direct links), so the baseline rollback panel uses this
   * to re-read the status of the CR it opened instead of inventing a route.
   * Mirrors `GET /api/v1/change-requests/{id}/`.
   */
  get(id: UUID): Promise<ChangeRequest> {
    return apiClient.get<ChangeRequest>(`/change-requests/${id}/`);
  },

  /**
   * S6.3: write the free-text impact addendum and its audited justification.
   *
   * Round-trips the two fields the CR detail read exposes
   * (`impact_assessment`, `impact_override_reason`). The service forces
   * `impact_source="hybrid"` and rejects an addendum without a reason, so both
   * are always sent together.
   */
  updateAddendum(
    id: UUID,
    payload: UpdateImpactAddendumPayload,
  ): Promise<ChangeRequest> {
    return apiClient.patch<ChangeRequest>(`/change-requests/${id}/`, payload);
  },

  /**
   * S6.1: the approver impact context in ONE read (spec §4.7).
   *
   * Read-only. Viewers may read; the `audit_findings` section is empty for
   * non-Approver/Admin callers and announced as `audit_section_hidden`. A CR of
   * a foreign workspace answers 404 (no existence oracle) — the view maps that
   * to its `notFound` state, never to `forbidden`.
   */
  getImpactContext(
    id: UUID,
    query: ImpactContextQuery = {},
  ): Promise<ChangeRequestImpactContext> {
    return apiClient.get<ChangeRequestImpactContext>(
      `/change-requests/${id}/impact-context/${impactQuery({
        findings_page: query.findings_page,
        findings_page_size: query.findings_page_size,
      })}`,
    );
  },

  /** S6.1: one page of the visible findings of the latest run. */
  getImpactFindings(
    id: UUID,
    query: ImpactFindingsQuery = {},
  ): Promise<ImpactFindingsPage> {
    return apiClient.get<ImpactFindingsPage>(
      `/change-requests/${id}/impact-findings/${impactQuery({
        page: query.page,
        page_size: query.page_size,
        disposition: query.disposition,
      })}`,
    );
  },

  /**
   * S6.1: one analysis run by id. This is the only read that carries the
   * failure reason of a `failed` run (`error`) — `latest_analysis` omits it.
   */
  getImpactRun(id: UUID, runId: UUID): Promise<ImpactRun> {
    return apiClient.get<ImpactRun>(
      `/change-requests/${id}/impact-runs/${runId}/`,
    );
  },

  /**
   * S5.6: set the human disposition of one finding.
   *
   * Approver/Admin and **human-session only** on the server (an API-key
   * principal is refused with 403). `note` is mandatory for
   * `mitigated`/`waived`/`rejected`. Sends `If-Match: "<row.version>"` so a
   * lost race answers 412; a stale body `expected_version` would be a 409.
   */
  setFindingDisposition(
    id: UUID,
    findingId: UUID,
    payload: SetImpactDispositionPayload,
  ): Promise<SetFindingDispositionResult> {
    return apiClient.patch<SetFindingDispositionResult>(
      `/change-requests/${id}/impact-findings/${findingId}/`,
      payload,
      undefined,
      ifMatchHeader(payload.expected_version),
    );
  },

  /**
   * S5.6: set or clear one effect chain's disposition override.
   *
   * `disposition: null` clears the override, so the chain inherits the
   * finding's disposition again. Same If-Match / note rules as the finding.
   */
  setChainDisposition(
    id: UUID,
    chainId: UUID,
    payload: SetImpactDispositionPayload,
  ): Promise<SetChainDispositionResult> {
    return apiClient.patch<SetChainDispositionResult>(
      `/change-requests/${id}/impact-chains/${chainId}/`,
      payload,
      undefined,
      ifMatchHeader(payload.expected_version),
    );
  },

  /**
   * S5.6: adopt a finding's artifact into the change set (Editor+).
   *
   * Idempotent: re-adopting answers 200 with `created: false`. A contradicting
   * existing row is 409 `CONFLICT`; a frozen change set is 409
   * `CHANGE_SET_FROZEN`. `expectedVersion` guards `ChangeRequest.version`
   * (sent as `expected_version`, since `apiClient.post` carries no headers).
   */
  adoptFinding(
    id: UUID,
    findingId: UUID,
    expectedVersion?: number,
  ): Promise<AdoptFindingResult> {
    return apiClient.post<AdoptFindingResult>(
      `/change-requests/${id}/impact-findings/${findingId}/adopt/`,
      expectedVersion === undefined ? {} : { expected_version: expectedVersion },
    );
  },

  /**
   * S5.6: acknowledge a truncated run (Approver/Admin, human session **with
   * OTP**). Not wired into the SPA yet — the waiver UI is a separate slice.
   * Declared so that slice adds no new transport vocabulary.
   */
  waiveTruncatedImpact(
    id: UUID,
    payload: WaiveTruncatedImpactPayload,
  ): Promise<unknown> {
    return apiClient.post(
      `/change-requests/${id}/waive-truncated-impact/`,
      payload,
    );
  },

  /**
   * S6.11: the CCB workflow's current state and the moves allowed from it.
   *
   * The server filters `allowed_transitions` by the caller's role and folds
   * the workspace-preset change_reason rule into each entry's
   * `requires_change_reason`, so the view never has to guess either (REQ-169).
   * Addresses the generic `/change-requests/{id}/transitions/` route through
   * the shared `workflowTransitionsApi` path table — one URL source of truth.
   */
  getTransitions(id: UUID): Promise<WorkflowTransitionsResponse> {
    return workflowTransitionsApi.getTransitions("change-request", id);
  },

  /**
   * S6.11: perform one CCB transition.
   *
   * `expectedVersion` is the **workflow revision** from `getTransitions`
   * (`version`), not the CR entity version — on this route a stale value is a
   * 409 CONFLICT (workflow_transitions.py's CR-08 note).
   */
  postTransition(
    id: UUID,
    targetState: string,
    changeReason?: string,
    expectedVersion?: number,
  ): Promise<WorkflowTransitionResult> {
    return workflowTransitionsApi.transition(
      "change-request",
      id,
      targetState,
      changeReason,
      undefined,
      expectedVersion,
    );
  },
};
