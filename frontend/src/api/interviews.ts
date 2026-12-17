/**
 * Interview-management web widget — frontend API client (plan Task 4).
 *
 * Thin wrapper over the REST facade `/api/v1/interviews/...` (plan Task 1/3),
 * itself a thin adapter over `application.interview_service.InterviewService`
 * -- the same engine the `interview.*` MCP tool group and the Hermes plugin's
 * `mcpClient.ts` wrap. This module intentionally duplicates
 * `InterviewField`/`InterviewState`/`InterviewSummary` rather than sharing
 * them with the plugin: there is no shared package between the plugin and
 * this frontend, so a small, independent duplication here is the correct
 * choice over a premature shared-package abstraction.
 *
 * #1361: this client intentionally has no `answer()`/`groundingContext()`
 * wrappers. The web surface is chat-driven — `interview.chat` extracts the
 * per-field protocol answers server-side, so the classic single-field
 * `POST .../answer/` action has no producer in the SPA; and the pane renders
 * `grounding_snapshot.candidates` opportunistically from `get_state` without
 * the SPA ever triggering the lazy (and, with a real LLM provider,
 * AI-priced) `GET .../grounding/` computation per view. Both REST actions
 * stay available (and MCP-wrapped as `interview.answer` /
 * `interview.grounding_context`) for external clients; they were never wired
 * here, so the wrappers were dead code (issue #1361).
 */

import { apiClient, getAllPages, getList } from "./client";
import type { UUID } from "../types";

// ---------------------------------------------------------------------------
// Types
// ---------------------------------------------------------------------------

/** One field the interview protocol still needs an answer for. */
export interface InterviewField {
  name: string;
  type: "text" | "textarea" | "enum" | "number";
  choices: string[] | null;
}

/**
 * P0.6: one multi-mode proposal item whose required fields are still missing
 * (`interview.propose` / multi chat turn `missing_fields`). Shaped differently
 * from {@link InterviewField}: a multi session can carry several artifact
 * types, so the gap is grouped per proposal item instead of per protocol field.
 */
export interface ProposalMissingFieldGroup {
  item_index: number;
  artifact_type: string;
  fields: string[];
}

/** One turn in an interview session's conversation history. */
export interface InterviewTranscriptEntry {
  role: string;
  /** Single-mode entries carry `text`; multi-mode entries carry `content`
   * (backend `_generate_multi_chat_turn`, `interview_service.py:1827-1828`).
   * Both optional here so a consumer must handle either shape explicitly. */
  text?: string;
  content?: string;
  timestamp: string;
}

/**
 * Full interview session state, as returned by the `state`/`answer`/`chat`
 * actions. The backend does NOT use one key for the session id everywhere:
 * `start` (`create()`, which merges `_session_to_dict()`) carries `id`, while
 * `state`/`answer`/`chat` are `InterviewService.get_state()` payloads whose own
 * key is `session_id` (`backend/application/interview_service.py`). The REST
 * facade normalises `session_id` into `id` today, but a payload must never be
 * trusted to have been normalised: read the id through
 * {@link interviewSessionId}, never as `state.id` directly.
 */
export interface InterviewState {
  /** Session id (`start`'s wire key). Resolved by the API wrapper. */
  id?: string;
  /** Service-level alias of {@link id} (`get_state()`'s own wire key). */
  session_id?: string;
  status: "in_progress" | "completed" | "abandoned";
  /**
   * Which mode the session runs in. Multi-kind ("discovery") sessions are
   * bound to no protocol and drive the proposal/confirm flow instead of the
   * per-field one. Optional because an older backend omits the key; absent
   * reads as `"single"`, matching the backend's own normalisation.
   */
  session_kind?: "single" | "multi";
  /**
   * Single-mode only. `InterviewService.get_state()` omits `phase` and
   * `missing_fields` for a multi session by design (it has no protocol and
   * therefore no phase/field concept) -- declaring them required is exactly
   * how the crash in `InterviewDetail` (`undefined.length`) slipped past
   * TypeScript. Optional here so every consumer has to guard.
   */
  phase?: string;
  collected_fields: Record<string, unknown>;
  /**
   * Single-mode: the protocol fields still open ({@link InterviewField}).
   * Multi-mode (P0.6): the same key carries the proposal's missing required
   * fields grouped per item ({@link ProposalMissingFieldGroup}) -- consumers
   * must narrow on the entry's shape / the session kind, never assume `.name`.
   */
  missing_fields?: InterviewField[] | ProposalMissingFieldGroup[];
  grounding_snapshot: {
    /** Absent until `/grounding/` is explicitly called (lazy AI-ranked
     * computation) -- `start()` returns `{}`, not `{ candidates: [] }`. */
    candidates?: { artifact_id: string; title: string; score: number | null }[];
  };
  transcript: InterviewTranscriptEntry[];
  /**
   * LLM-written digest of the turns already folded out of `transcript`
   * (backend `_compress_transcript_if_needed`). Empty until the conversation
   * grows past the sliding window; optional because multi-mode state payloads
   * omit the key entirely (compression is a single-mode path).
   */
  transcript_summary?: string;
}

/**
 * Resolve a state payload's session id regardless of which wire key carries
 * it: `id` (`start`) or `session_id` (`state`/`answer`/`chat` on the service
 * level). The single reader every consumer should use.
 */
export function interviewSessionId(
  state: Pick<InterviewState, "id" | "session_id">
): string | undefined {
  return state.id ?? state.session_id;
}

/**
 * A state payload whose session id is guaranteed: every {@link interviewsApi}
 * method normalises its response through {@link normalizeInterviewState}
 * before returning it.
 */
export type ResolvedInterviewState = InterviewState & { id: string };

/**
 * Collapse the two wire keys into the single `id` consumers use. Throws on a
 * payload carrying neither: an id-less state forwarded to
 * `/interviews/undefined/chat/` fails in a far less obvious place.
 */
function normalizeInterviewState(state: InterviewState): ResolvedInterviewState {
  const id = interviewSessionId(state);
  if (!id) {
    throw new Error("Interview state payload carries neither 'id' nor 'session_id'");
  }
  return { ...state, id };
}

/** Summary shape returned by list()/get() (`_session_to_dict()`). */
export interface InterviewSummary {
  id: string;
  workspace_id: string;
  artifact_type: string;
  status: string;
}

/**
 * One proposed trace link inside a {@link ProposalItem}, referencing the
 * batch by zero-based item index (`from`/`to`). Mirrors what
 * `InterviewService._validate_confirmed_proposal()` accepts and what the
 * REST facade's `confirmed_proposal` body carries.
 */
export interface ProposalLink {
  from: number;
  to: number;
  type: string;
}

/**
 * One proposed artifact in a multi-mode interview's pending proposal
 * (`GET /interviews/{id}/propose/`) or caller-confirmed batch
 * (`POST /interviews/{id}/formalize/` with `confirmed_proposal`).
 */
export interface ProposalItem {
  type: string;
  title: string;
  fields: Record<string, unknown>;
  links: ProposalLink[];
}

/** `formalize()` response for a single-kind session (backend `_formalize_single`). */
export interface SingleFormalizeResult {
  resulting_artifact_ids: string[];
  status: string;
}

/**
 * `formalize()` response for a multi-kind session (backend `_formalize_multi`):
 * every confirmed proposal item becomes one artifact. Exported so the
 * multi-mode contract is typed; `formalize()` declares the union for its
 * confirmed-proposal overload so consumers must narrow on `"created"`.
 */
export interface MultiFormalizeResult {
  created: { artifact_id: string; artifact_type: string }[];
  status: string;
}

// ---------------------------------------------------------------------------
// Client
// ---------------------------------------------------------------------------

/**
 * Overloads keep the single-argument caller (`InterviewArtifactPane`) typed as
 * `SingleFormalizeResult`, while a confirmed multi-proposal exposes the union
 * so `InterviewChatPane` must narrow on `"created"` instead of casting.
 * Declared at module scope because TypeScript does not allow overload
 * signatures as object-literal members.
 */
// Overload signatures are intentional (see the JSDoc above); ESLint's core
// `no-redeclare` does not model TypeScript declaration merging.
/* eslint-disable no-redeclare -- TypeScript overload declarations merge intentionally */
function formalizeInterview(id: UUID): Promise<SingleFormalizeResult>;
function formalizeInterview(
  id: UUID,
  confirmedProposal: ProposalItem[]
): Promise<SingleFormalizeResult | MultiFormalizeResult>;
function formalizeInterview(
  id: UUID,
  confirmedProposal?: ProposalItem[]
): Promise<SingleFormalizeResult | MultiFormalizeResult> {
  return apiClient.post<SingleFormalizeResult | MultiFormalizeResult>(
    `/interviews/${id}/formalize/`,
    confirmedProposal ? { confirmed_proposal: confirmedProposal } : {}
  );
}
/* eslint-enable no-redeclare */

export const interviewsApi = {
  /**
   * Start a new interview session in `workspaceId`. Single-mode sessions
   * target one `artifactType`; multi-mode discovery sessions pass
   * `artifactType: null` with `sessionKind: "multi"` (backend normalises a
   * missing/absent `session_kind` to `"single"`, so existing two-argument
   * call sites behave exactly as before).
   */
  start(
    workspaceId: UUID,
    artifactType: string | null,
    sessionKind: "single" | "multi" = "single"
  ): Promise<ResolvedInterviewState> {
    return apiClient
      .post<InterviewState>("/interviews/", {
        workspace_id: workspaceId,
        artifact_type: artifactType,
        session_kind: sessionKind,
      })
      .then(normalizeInterviewState);
  },

  /** List interview sessions in `workspaceId`, optionally filtered by `status`. */
  async list(workspaceId: UUID, status?: string): Promise<InterviewSummary[]> {
    const params: Record<string, string> = { workspace_id: workspaceId };
    if (status) params.status = status;
    const page = await getList<InterviewSummary>("/interviews/", params);
    return page.results;
  },

  /**
   * Fetch all interview sessions for a workspace, following pagination links
   * until exhaustion (same issue #443-style truncation `adrsApi.listAll` and
   * siblings already fix -- `list()` above only returns the first page).
   */
  async listAll(workspaceId: UUID): Promise<InterviewSummary[]> {
    return getAllPages<InterviewSummary>("/interviews/", { workspace_id: workspaceId });
  },

  /** Fetch a session's summary (id/workspace_id/artifact_type/status). */
  get(id: UUID): Promise<InterviewSummary> {
    return apiClient.get<InterviewSummary>(`/interviews/${id}/`);
  },

  /** Fetch a session's full state (phase, collected/missing fields, grounding). */
  getState(id: UUID): Promise<ResolvedInterviewState> {
    return apiClient
      .get<InterviewState>(`/interviews/${id}/state/`)
      .then(normalizeInterviewState);
  },

  /**
   * Fetch the multi-mode session's current pending proposal (LLM-generated,
   * NOT yet persisted as artifacts). Returns `{ proposal: null,
   * missing_fields: [] }` while no proposal exists. P0.6: `missing_fields`
   * names the required fields an incomplete proposal still lacks, so the
   * caller can ask for them before calling {@link formalize}. The caller
   * reviews/edits the proposal and passes the confirmed batch to
   * {@link formalize}.
   */
  propose(id: UUID): Promise<{
    proposal: ProposalItem[] | null;
    missing_fields: ProposalMissingFieldGroup[];
  }> {
    return apiClient.get<{
      proposal: ProposalItem[] | null;
      missing_fields: ProposalMissingFieldGroup[];
    }>(`/interviews/${id}/propose/`);
  },

  /**
   * Turn the session's collected answers into real artifact(s).
   * Without `confirmedProposal` (single-kind session): backend
   * `_formalize_single`. With a confirmed batch (multi-kind session):
   * every item becomes one artifact plus its proposed trace links,
   * atomically (backend `_formalize_multi`) -- that response carries the
   * {@link MultiFormalizeResult} shape at runtime.
   */
  formalize: formalizeInterview,

  /**
   * Provenance lookup for one artifact (multi-artifact-interview plan
   * Task 14): returns the id of the interview session that created the
   * artifact, or `null` when no provenance row exists.
   */
  getProvenance(artifactId: UUID): Promise<{ session_id: string | null }> {
    return apiClient.get<{ session_id: string | null }>(`/interviews/by-artifact/${artifactId}/`);
  },

  /** Send a free-form chat message and get back the assistant's reply + updated state. */
  async chat(
    id: UUID,
    message: string
  ): Promise<{
    reply: string;
    state: ResolvedInterviewState;
    /** P0.6: multi-mode only -- required fields the pending proposal lacks. */
    missing_fields?: ProposalMissingFieldGroup[];
  }> {
    const result = await apiClient.post<{
      reply: string;
      state: InterviewState;
      missing_fields?: ProposalMissingFieldGroup[];
    }>(`/interviews/${id}/chat/`, { message });
    // The reply's state is `get_state()`-shaped: normalise its id key here so
    // the pane never forwards `undefined` as a session id.
    return { ...result, state: normalizeInterviewState(result.state) };
  },

  /** User-initiated cancel of an in-progress session (workflow: -> abandoned). */
  abandon(id: UUID): Promise<{ status: string }> {
    return apiClient.post<{ status: string }>(`/interviews/${id}/abandon/`, {});
  },
};
