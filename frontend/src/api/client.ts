/**
 * ARCH-L1-001 ReactFrontend — Central API client.
 *
 * leaf_id: COMP-RF-001 (TokenManager / AuthGate integration)
 * req_id:  REQ-L2-RF-010 (Bearer-Token auth), REQ-L2-RF-011 (Error rendering)
 *
 * All REST calls go through this module.
 * - Auth travels as the httpOnly ``reqogniloom_access`` cookie (REQ-052); requests
 *   are sent with credentials so the browser attaches it automatically.
 * - Sends X-CSRFToken (from the ``csrftoken`` cookie) on unsafe methods, as the
 *   cookie auth path is CSRF-protected server-side.
 * - On 401 → attempts a single-flight silent refresh (POST /auth/refresh/,
 *   GitHub #135) and retries the original request once; only clears auth
 *   state and notifies the caller if the refresh also fails (or the request
 *   IS the refresh/login call). Parallel 401s share one refresh attempt and
 *   the unauthorized notification fires at most once per session.
 * - On 403 → throws ForbiddenError (permission error, no logout — REQ-051).
 * - On 429 → a bounded retry that honours ``Retry-After`` (GitHub #2169),
 *   then the normal typed error instead of a silently dropped write.
 * - Accepts/sends JSON; sends Accept-Language from i18n.
 */

import type { ApiError, ApiErrorDetail, PaginatedResponse } from "../types";
import {
  ApiRequestError,
  ForbiddenError,
  UnprocessableEntityError,
  parseApiErrorBody,
} from "./errors";

// ---------------------------------------------------------------------------
// CSRF helpers (REQ-052)
// ---------------------------------------------------------------------------

const UNSAFE_METHODS = new Set(["POST", "PUT", "PATCH", "DELETE"]);

/** Read a cookie value by name (returns null when absent). */
export function readCookie(name: string): string | null {
  const match = document.cookie.match(new RegExp("(?:^|;\\s*)" + name + "=([^;]*)"));
  return match ? decodeURIComponent(match[1]) : null;
}

// ---------------------------------------------------------------------------
// Unauthorized-notification state
// ---------------------------------------------------------------------------

let _onUnauthorized: (() => void) | null = null;
let _authSessionGeneration = 0;
// Guards against firing the unauthorized handler more than once for a burst
// of parallel requests that all 401 around the same time (GitHub #135).
let _unauthorizedNotified = false;

export function setUnauthorizedHandler(handler: () => void): void {
  _onUnauthorized = handler;
}

/**
 * Re-arms the unauthorized notification (GitHub #135). Call this once a
 * session is (re-)established (login success, restored session) so a later
 * 401 can notify again.
 */
export function resetUnauthorizedGuard(): void {
  _unauthorizedNotified = false;
}

export function advanceAuthSessionGeneration(): void {
  _authSessionGeneration += 1;
  _refreshController?.abort();
  _refreshController = null;
  _refreshPromise = null;
  _refreshGeneration = -1;
  resetUnauthorizedGuard();
}

function notifyUnauthorized(generation: number): void {
  if (generation !== _authSessionGeneration || _unauthorizedNotified) return;
  _unauthorizedNotified = true;
  _onUnauthorized?.();
}

// ---------------------------------------------------------------------------
// Silent token refresh (GitHub #135)
// ---------------------------------------------------------------------------

// Single-flight guard: concurrent 401s share one in-flight refresh instead of
// each firing its own POST /auth/refresh/ (and each risking its own logout).
let _refreshPromise: Promise<boolean> | null = null;
let _refreshController: AbortController | null = null;
let _refreshGeneration = -1;

async function doRefresh(generation: number, signal: AbortSignal): Promise<boolean> {
  try {
    const headers: Record<string, string> = {
      "Content-Type": "application/json",
      Accept: "application/json",
    };
    const csrf = readCookie("csrftoken");
    if (csrf) headers["X-CSRFToken"] = csrf;

    const response = await fetch(`${BASE_URL}/auth/refresh/`, {
      method: "POST",
      credentials: "same-origin",
      headers,
      signal,
    });
    if (response.ok && generation === _authSessionGeneration) {
      // A successful refresh re-establishes the session; allow a future
      // 401 (e.g. after the new access token itself expires) to notify again.
      resetUnauthorizedGuard();
      return true;
    }
    return false;
  } catch {
    // Network error while refreshing — treat as a failed refresh so the
    // caller falls back to the normal 401 handling instead of hanging.
    return false;
  }
}

function attemptRefresh(generation: number): Promise<boolean> {
  if (_refreshGeneration !== generation) {
    _refreshController?.abort();
    _refreshController = null;
    _refreshPromise = null;
    _refreshGeneration = generation;
  }
  if (!_refreshPromise) {
    const controller = new AbortController();
    const promise = doRefresh(generation, controller.signal).finally(() => {
      if (_refreshPromise === promise) {
        _refreshPromise = null;
        _refreshController = null;
      }
    });
    _refreshController = controller;
    _refreshPromise = promise;
  }
  return _refreshPromise;
}

// ---------------------------------------------------------------------------
// Core fetch wrapper
// ---------------------------------------------------------------------------

const BASE_URL = "/api/v1";

// Auth endpoints must never trigger a refresh-and-retry on their own 401:
// retrying /auth/refresh/ after a failed refresh would loop, and /auth/login/
// 401s are simply "wrong credentials", not an expired session.
const _NO_REFRESH_PATHS = ["/auth/refresh/", "/auth/login/"];

// A hung `fetch()` (dropped connection, unresponsive proxy, a slow endpoint
// that never answers) previously left the returned Promise pending forever —
// any caller `await`-ing it inside a `try { } finally { setIsLoading(false) }`
// block (e.g. MetricsDashboard, AuditDashboard) would then show a permanently
// disabled "Refreshing..."/"Loading..." control, since `finally` only runs
// once the awaited Promise *settles* (GitHub #450). Aborting after a bounded
// timeout guarantees every request eventually rejects, so `finally` always
// fires — regardless of how long the network/backend actually hangs.
const REQUEST_TIMEOUT_MS = 30_000;

// Some endpoints route to a real LLM provider call and can legitimately run
// far longer than a normal CRUD request. The server-side budgets are
// LLM_SYNC_TIMEOUT (60 s), LLM_LONG_RUNNING_TIMEOUT (180 s) and the Honcho ask
// timeout (120 s), with nginx at 300 s in between -- this AI budget is the
// outermost link (issue #2333, docs/AI-TIMEOUT-BUDGET.md, T9): 290 s stays
// above every server budget, so the backend is always the one that gives up
// first and the browser never kills a request the server is still answering.
// It replaces the old 180 s, which equalled LLM_LONG_RUNNING_TIMEOUT and could
// abort a call right as the backend was about to answer.
const LONG_RUNNING_REQUEST_TIMEOUT_MS = 290_000;

/**
 * One AI path and the budget it runs under.
 *
 * `pattern` is matched against the request `path` (already relative to
 * `/api/v1`, never the full URL) with {@link RegExp.test}; the first matching
 * entry wins, so more specific patterns must be listed before broader ones.
 * `serverBudget` documents which backend budget the entry has to stay above
 * (T2 = LLM_SYNC_TIMEOUT, T3 = LLM_LONG_RUNNING_TIMEOUT, T4 = the 20 s summary
 * cap, T11 = the Honcho ask timeout, "none" = no LLM on the server).
 */
export interface AiTimeoutRegisterEntry {
  pattern: RegExp;
  timeoutMs: number;
  serverBudget: "T2" | "T3" | "T4" | "T11" | "none";
}

/**
 * Paths that may block on an LLM (or on a long AI-backed read) and the budget
 * each gets, keyed by the timeout that actually governs them.
 *
 * Regexes instead of the previous `.includes()` substring list (issue #2333):
 * every entry carries a dynamic resource id, and a substring match cannot
 * express "the id segment, then exactly this action" -- `/requirements/<id>/derive/`
 * is a plain manual persist with no LLM, while `/requirements/<id>/derive-testcase/`
 * is a real provider call, and `includes("/derive/")` cannot tell them apart
 * (it would also match `/derive/anything-else`). Patterns are anchored to the
 * path start (or, for `/requirement-bundle/`, deliberately not -- it nests
 * under `/architecture/<id>/`) and end at a path separator.
 */
export const AI_TIMEOUT_REGISTER: readonly AiTimeoutRegisterEntry[] = [
  // --- Real LLM calls (T9: above T2/T3/T11) ---------------------------------
  // Spec-correction (verified against the callers): the approved row
  // `^/needs/[^/]+/derive(?:/|$)` can only match `/needs/<id>/derive/`, which
  // stakeholder-need.ts documents as an async fire-and-forget Celery dispatch
  // whose result the UI never reads. The synchronous AI call is
  // `/needs/<id>/derive-requirements/` (deriveRequirements, AiDerivationService)
  // and `derive(?:/|$)` does NOT match it (the next char is `-`), so without
  // this row the real need-derivation would keep the 30 s default.
  {
    pattern: /^\/needs\/[^/]+\/derive-requirements\//,
    timeoutMs: LONG_RUNNING_REQUEST_TIMEOUT_MS,
    serverBudget: "T2",
  }, // stakeholder-need.ts deriveRequirements (AiDerivationService)
  {
    pattern: /^\/needs\/[^/]+\/derive(?:\/|$)/,
    timeoutMs: LONG_RUNNING_REQUEST_TIMEOUT_MS,
    serverBudget: "T2",
  }, // stakeholder-need.ts derive (legacy Celery dispatch)
  {
    pattern: /^\/requirements\/[^/]+\/decompose-next-level\//,
    timeoutMs: LONG_RUNNING_REQUEST_TIMEOUT_MS,
    serverBudget: "T2",
  }, // requirements.ts aiDecomposeNextLevel (AiDerivationService)
  {
    pattern: /^\/requirements\/[^/]+\/derive-testcase\//,
    timeoutMs: LONG_RUNNING_REQUEST_TIMEOUT_MS,
    serverBudget: "T2",
  }, // requirements.ts aiDeriveTestcase (AiDerivationService)
  {
    pattern: /^\/requirements\/[^/]+\/suggest-architecture\//,
    timeoutMs: LONG_RUNNING_REQUEST_TIMEOUT_MS,
    serverBudget: "T2",
  }, // allocation-view.ts suggestArchitecture (AiDerivationService)
  {
    pattern: /^\/architecture\/[^/]+\/derive-risks\//,
    timeoutMs: LONG_RUNNING_REQUEST_TIMEOUT_MS,
    serverBudget: "T2",
  }, // architecture.ts deriveRisks (AiDerivationService)
  // Spec-correction (verified against rest_api/urls.py:1359,1364 and
  // architectureDecompose.ts): the route is workspace-scoped,
  // `/workspaces/<id>/architecture/decompose/`. The approved anchored row
  // `^/architecture/decompose/` matched no real route and was removed -- a
  // dead first-match row would shadow any future `/architecture/...` route.
  {
    pattern: /^\/workspaces\/[^/]+\/architecture\/decompose\//,
    timeoutMs: LONG_RUNNING_REQUEST_TIMEOUT_MS,
    serverBudget: "T3",
  }, // architectureDecompose.ts generate()/commit() (LLM + commit)
  {
    pattern: /^\/adrs\/derive-from-decision\//,
    timeoutMs: LONG_RUNNING_REQUEST_TIMEOUT_MS,
    serverBudget: "T2",
  }, // adrs.ts deriveFromDecision (AiDerivationService)
  {
    pattern: /^\/glossary\/derive\//,
    timeoutMs: LONG_RUNNING_REQUEST_TIMEOUT_MS,
    serverBudget: "T3",
  }, // glossary.ts derivePreview/deriveWrite (workspace-wide)
  {
    pattern: /\/requirement-bundle\//,
    timeoutMs: LONG_RUNNING_REQUEST_TIMEOUT_MS,
    serverBudget: "T3",
  }, // requirementBundle.ts exportCompressed (mode=compressed, GitHub #445)
  {
    pattern: /^\/main-goals\/generate\//,
    timeoutMs: LONG_RUNNING_REQUEST_TIMEOUT_MS,
    serverBudget: "T2",
  }, // main-goal.ts generate() (LLM aggregation)
  { pattern: /^\/interviews\//, timeoutMs: LONG_RUNNING_REQUEST_TIMEOUT_MS, serverBudget: "T2" }, // interviews.ts (InterviewService, LLM-driven turns)
  {
    pattern: /^\/workspaces\/[^/]+\/memory\/ask\//,
    timeoutMs: LONG_RUNNING_REQUEST_TIMEOUT_MS,
    serverBudget: "T11",
  }, // memory.ts ask (Honcho dialectic, 120 s)
  {
    pattern: /^\/workspaces\/[^/]+\/quality\/assess\//,
    timeoutMs: LONG_RUNNING_REQUEST_TIMEOUT_MS,
    serverBudget: "T2",
  }, // quality.ts assessQuality (one LLM call)
  {
    pattern: /^\/workspaces\/[^/]+\/audit\/ai-review\//,
    timeoutMs: LONG_RUNNING_REQUEST_TIMEOUT_MS,
    serverBudget: "T3",
  }, // workspace-wide AI review

  // --- No AI budget: stay on the normal request timeout --------------------
  // Despite the similar name this is a plain manual persist with no LLM
  // (`RequirementViewSet.derive` -> `RequirementService.derive_requirement`),
  // so it must NOT get the AI grace period.
  {
    pattern: /^\/requirements\/[^/]+\/derive\//,
    timeoutMs: REQUEST_TIMEOUT_MS,
    serverBudget: "none",
  }, // requirements.ts derive()
  // AI-backed reads, but each server call is capped far lower than an
  // interactive derivation: the summary refresh runs under the 20 s summary
  // budget (T4) and the on-demand artifact summary reuses it.
  {
    pattern: /^\/workspaces\/[^/]+\/summaries\/[^/]+\/refresh\//,
    timeoutMs: REQUEST_TIMEOUT_MS,
    serverBudget: "T4",
  }, // artifact-summary.ts refreshStoredSummaries
  { pattern: /^\/artifacts\/[^/]+\/summary\//, timeoutMs: REQUEST_TIMEOUT_MS, serverBudget: "T4" }, // artifact-summary.ts getArtifactSummary
];

/**
 * Resolve the client-side abort budget for one request path.
 *
 * First match in {@link AI_TIMEOUT_REGISTER} wins; anything not registered is
 * an ordinary request and gets {@link REQUEST_TIMEOUT_MS}. An explicit
 * `timeoutMs` on the call still overrides this (see {@link ApiFetchOptions}).
 */
export function defaultTimeoutMsFor(path: string): number {
  for (const entry of AI_TIMEOUT_REGISTER) {
    if (entry.pattern.test(path)) return entry.timeoutMs;
  }
  return REQUEST_TIMEOUT_MS;
}

// ---------------------------------------------------------------------------
// Rate-limit (HTTP 429) backoff — GitHub #2169
// ---------------------------------------------------------------------------

// A 429 is answered BEFORE the request is processed, so replaying it cannot
// duplicate a write. The retry stays bounded anyway: at most two extra
// attempts and at most ~5 s of added wait for the whole call. A sustained
// throttle therefore surfaces as the normal typed 429 error (which
// ``userErrorMessage`` renders as "rate limited") instead of stalling a form
// for a minute — and never as a silently dropped save.
const MAX_RATE_LIMIT_RETRIES = 2;
const RATE_LIMIT_MAX_TOTAL_WAIT_MS = 5_000;
/** First fallback delay when the server sends no usable ``Retry-After``. */
const RATE_LIMIT_BASE_DELAY_MS = 250;

/**
 * Retry budget of ONE logical call (the original request plus its 401 refresh
 * retry): the counter is carried through the 401 recursion, so the two paths
 * cannot each spend their own 429 budget.
 */
interface RateLimitState {
  /** 429 retries already spent. */
  retries: number;
  /** Wait already added by those retries, in ms. */
  waitMs: number;
}

function sleep(ms: number): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

/**
 * Parse a ``Retry-After`` header into milliseconds.
 *
 * Accepts both forms RFC 9110 allows: delta-seconds (``"120"``) and an
 * HTTP-date (``"Wed, 21 Oct 2026 07:28:00 GMT"``). Returns ``null`` when the
 * header is absent or unparseable, so the caller falls back to its own
 * exponential delay instead of retrying immediately.
 */
export function parseRetryAfterMs(header: string | null | undefined): number | null {
  if (typeof header !== "string") return null;
  const value = header.trim();
  if (!value) return null;
  if (/^\d+$/.test(value)) return Number(value) * 1000;
  const date = Date.parse(value);
  return Number.isNaN(date) ? null : Math.max(0, date - Date.now());
}

/** Thrown when a request is aborted after exceeding its resolved timeout. */
export class RequestTimeoutError extends Error {
  constructor(path: string, timeoutMs: number) {
    super(`Request to ${path} timed out after ${timeoutMs}ms.`);
    this.name = "RequestTimeoutError";
  }
}

/**
 * `RequestInit` plus an optional per-call timeout override. Every
 * `apiClient` method accepts this as its last argument — most callers never
 * need it (the default/long-running-path resolution in
 * {@link defaultTimeoutMsFor} covers the known slow LLM endpoints), but it
 * stays available for a future one-off (or for tests).
 */
export interface ApiFetchOptions extends RequestInit {
  /** Overrides both the default 30s and the long-running-path 180s. */
  timeoutMs?: number;
  suppressUnauthorizedNotification?: boolean;
}

/**
 * Unwrap either a pagination envelope (`PaginatedResponse`, imported from
 * `../types`) or a bare array into a plain `T[]`.
 *
 * INT-05 (AUD-2026-09-074) moved four previously bare-array list endpoints
 * (`/api-keys/`, `/users/`, `/link-type-defaults/`,
 * `/workspaces/<id>/link-type-definitions/`) onto the standard pagination
 * envelope. To stay tolerant of a short deprecation window (and of mocks/stubs
 * that still return arrays), callers use this helper instead of indexing the
 * response directly: an envelope contributes its `results`, an array is
 * returned as-is, and anything else yields `[]` — never a crash on
 * `undefined[0]`.
 */
export function asList<T>(value: unknown): T[] {
  if (Array.isArray(value)) return value as T[];
  if (
    value !== null &&
    typeof value === "object" &&
    Array.isArray((value as { results?: unknown }).results)
  ) {
    return (value as PaginatedResponse<T>).results;
  }
  return [];
}

/** Read an error body once; a missing/non-JSON body is not itself an error. */
async function readErrorBody(response: Response): Promise<unknown> {
  try {
    return await response.json();
  } catch {
    return undefined;
  }
}

function authenticationRequiredError(requestId?: string): ApiRequestError {
  return new ApiRequestError({
    status: 401,
    code: "AUTHENTICATION_REQUIRED",
    message: "Authentication required",
    details: [],
    requestId,
  });
}

async function apiFetch<T>(
  path: string,
  options: ApiFetchOptions = {},
  _isRetryAfterRefresh = false,
  rateLimitState: RateLimitState = { retries: 0, waitMs: 0 }
): Promise<T> {
  const authSessionGeneration = _authSessionGeneration;
  const headers: Record<string, string> = {
    "Content-Type": "application/json",
    Accept: "application/json",
  };

  // Safely merge incoming headers: only record-like objects can be spread.
  // HeadersInit can be Record<string, string>, Headers, or string[][], so we
  // narrow to plain objects before merging.
  if (
    options.headers &&
    typeof options.headers === "object" &&
    !Array.isArray(options.headers) &&
    !(options.headers instanceof Headers)
  ) {
    Object.assign(headers, options.headers as Record<string, string>);
  }

  // Attach CSRF token on unsafe methods for the cookie auth path (REQ-052).
  const method = (options.method ?? "GET").toUpperCase();
  if (UNSAFE_METHODS.has(method)) {
    const csrf = readCookie("csrftoken");
    if (csrf) headers["X-CSRFToken"] = csrf;
  }

  // Send Accept-Language from document lang or i18n (REQ-L2-RF-011)
  const lang = document.documentElement.lang || "en";
  headers["Accept-Language"] = lang;

  // Bound the request so a hung connection always settles (see
  // REQUEST_TIMEOUT_MS / LONG_RUNNING_REQUEST_TIMEOUT_MS above). Only
  // installs our own abort — callers don't pass a `signal` today, but if one
  // is ever added it takes precedence.
  const timeoutMs = options.timeoutMs ?? defaultTimeoutMsFor(path);
  const hasCallerSignal = options.signal !== undefined && options.signal !== null;

  // `timeoutMs` is our own option, not a `RequestInit` field — strip it
  // before spreading into fetch()'s init object.
  const {
    timeoutMs: _timeoutMsOverride,
    suppressUnauthorizedNotification: _suppressUnauthorizedNotification,
    ...fetchOptions
  } = options;

  // Every attempt gets its own timeout controller/timer: a retried 429 must
  // not inherit the deadline (or the already-cleared timer) of the attempt
  // before it.
  const fetchOnce = async (): Promise<Response> => {
    const timeoutController = hasCallerSignal ? null : new AbortController();
    const timeoutId = timeoutController
      ? setTimeout(() => timeoutController.abort(), timeoutMs)
      : null;

    try {
      return await fetch(`${BASE_URL}${path}`, {
        ...fetchOptions,
        // Send the httpOnly access cookie on same-origin requests (REQ-052).
        credentials: "same-origin",
        headers,
        signal: options.signal ?? timeoutController?.signal,
      });
    } catch (err) {
      if (timeoutController?.signal.aborted) {
        throw new RequestTimeoutError(path, timeoutMs);
      }
      throw err;
    } finally {
      if (timeoutId !== null) clearTimeout(timeoutId);
    }
  };

  let response = await fetchOnce();

  // 429 → throttled before the request was processed. Retry within a small,
  // fixed budget (#2169): honour Retry-After when the server sends one,
  // otherwise back off exponentially. Two extra attempts at most, ~5 s of
  // added wait overall; after that the normal typed error is thrown below.
  while (response.status === 429 && rateLimitState.retries < MAX_RATE_LIMIT_RETRIES) {
    const remainingMs = RATE_LIMIT_MAX_TOTAL_WAIT_MS - rateLimitState.waitMs;
    if (remainingMs <= 0) break;
    const retryAfterMs = parseRetryAfterMs(response.headers?.get?.("retry-after"));
    const requestedMs = retryAfterMs ?? RATE_LIMIT_BASE_DELAY_MS * 2 ** rateLimitState.retries;
    const delayMs = Math.min(requestedMs, remainingMs);
    rateLimitState.retries += 1;
    rateLimitState.waitMs += delayMs;
    await sleep(delayMs);
    response = await fetchOnce();
  }

  // 401 → not authenticated. Before giving up, try a silent single-flight
  // refresh and retry the original request once (GitHub #135) — this is what
  // saves in-progress form content when the access token expires mid-session
  // instead of hard-logging the user out. Only clears auth state / notifies
  // the caller if the refresh also fails, or if this call already IS a retry
  // or an auth endpoint (avoids infinite loops / retrying login).
  if (response.status === 401) {
    // Parse once for the correlation id; the 401 message/code stay fixed so
    // existing callers (which branch on AUTHENTICATION_REQUIRED) are unaffected.
    const parsed = parseApiErrorBody(await readErrorBody(response));
    if (authSessionGeneration !== _authSessionGeneration) {
      throw authenticationRequiredError(parsed.requestId);
    }
    const canTryRefresh = !_isRetryAfterRefresh && !_NO_REFRESH_PATHS.includes(path);
    if (canTryRefresh) {
      const refreshed = await attemptRefresh(authSessionGeneration);
      if (refreshed && authSessionGeneration === _authSessionGeneration) {
        return apiFetch<T>(path, options, true, rateLimitState);
      }
    }
    if (authSessionGeneration !== _authSessionGeneration) {
      throw authenticationRequiredError(parsed.requestId);
    }
    // Refresh unavailable/failed (or not attempted) → clear auth state and
    // let the caller redirect to /login (REQ-L2-RF-010).
    if (!options.suppressUnauthorizedNotification) {
      notifyUnauthorized(authSessionGeneration);
    }
    throw authenticationRequiredError(parsed.requestId);
  }

  // 403 → authenticated but lacking permission: surface the error without
  // logging the user out (REQ-051). The server-provided detail (e.g. a CSRF
  // failure reason) still wins over the generic permission text (REQ-138).
  if (response.status === 403) {
    const parsed = parseApiErrorBody(await readErrorBody(response));
    throw new ForbiddenError(
      parsed.detail ?? parsed.message,
      parsed.code,
      parsed.details,
      parsed.requestId
    );
  }

  // 422 → understood but not applicable (e.g. SE-Auditor remediate without
  // an unambiguous auto-fix). A typed error so callers can distinguish it
  // from a plain 400 and switch into a manual "Modify" state instead of
  // showing a generic validation error (UMSETZUNGSPLAN_SYSENG_2.0.md §4).
  if (response.status === 422) {
    const parsed = parseApiErrorBody(await readErrorBody(response));
    throw new UnprocessableEntityError(
      parsed.message ?? parsed.detail,
      parsed.findings,
      parsed.code,
      parsed.details,
      parsed.requestId
    );
  }

  // Every other non-2xx status (400/404/409/412/429/500/…) gets the same
  // typed envelope. Callers that used to receive the raw `{ error }` object
  // keep reading it via the `error` property on ApiRequestError.
  if (!response.ok) {
    const parsed = parseApiErrorBody(await readErrorBody(response));
    throw new ApiRequestError({
      status: response.status,
      code: parsed.code,
      message: parsed.message ?? parsed.detail ?? `HTTP ${response.status}`,
      details: parsed.details,
      requestId: parsed.requestId,
    });
  }

  if (response.status === 204) {
    // HTTP 204 No Content: response body is empty. Callers should declare
    // their response type as void, undefined, or a union (T | undefined).
    // This cast is safe because 204 responses have no body by spec.
    return undefined as T;
  }

  // A 2xx with an empty body is NOT an error, but response.json() throws a
  // SyntaxError on it. DRF renders `Response(None)` as a zero-length body
  // (see MainGoalViewSet.current, which answers "no approved main goal yet"
  // exactly that way), so without this guard a legitimate empty result
  // reached the UI as "SyntaxError: Unexpected end of JSON input".
  // Optional access on purpose: not every caller/mock supplies a full
  // Headers object, and a missing header must never break a normal response.
  if (response.headers?.get?.("content-length") === "0") {
    return undefined as T;
  }

  return response.json() as Promise<T>;
}

// ---------------------------------------------------------------------------
// HTTP methods
// ---------------------------------------------------------------------------

export const apiClient = {
  // `timeoutMs` is an optional last argument on every method — overrides
  // both the 30s default and the 180s long-running-path default (see
  // `defaultTimeoutMsFor` above). Most callers never need it; it exists for
  // the rare one-off call that doesn't fit the path-based resolution.
  get<T>(path: string, timeoutOrOptions?: number | Omit<ApiFetchOptions, "method">): Promise<T> {
    const options =
      typeof timeoutOrOptions === "number" ? { timeoutMs: timeoutOrOptions } : timeoutOrOptions;
    return apiFetch<T>(path, options);
  },

  post<T>(
    path: string,
    body: unknown,
    timeoutMs?: number,
    options?: Pick<ApiFetchOptions, "signal">
  ): Promise<T> {
    return apiFetch<T>(path, {
      method: "POST",
      body: JSON.stringify(body),
      timeoutMs,
      // #2263: the prompt linter cancels a superseded validation request; an
      // omitted signal keeps every existing caller byte-identical.
      ...(options?.signal ? { signal: options.signal } : {}),
    });
  },

  put<T>(path: string, body: unknown, timeoutMs?: number): Promise<T> {
    return apiFetch<T>(path, {
      method: "PUT",
      body: JSON.stringify(body),
      timeoutMs,
    });
  },

  patch<T>(
    path: string,
    body: unknown,
    timeoutMs?: number,
    headers?: Record<string, string>
  ): Promise<T> {
    return apiFetch<T>(path, {
      method: "PATCH",
      body: JSON.stringify(body),
      timeoutMs,
      // GH-868: callers use this for the ``If-Match`` precondition header (see
      // requirementsApi.update). Omitted → the request is byte-identical to
      // before, so no existing caller changes behaviour.
      ...(headers ? { headers } : {}),
    });
  },

  /**
   * PATCH whose request survives the document that issued it.
   *
   * `keepalive: true` is the browser mechanism (`navigator.sendBeacon` is
   * built on the same flag): the request keeps running after the page is
   * unloaded, so a user who flips a switch and immediately reloads or
   * navigates away does not lose the write to the cancelled document. Without
   * it the in-flight PATCH is aborted on unload and the server keeps the old
   * value — the reload then shows a setting the user already changed.
   *
   * Everything else is {@link apiFetch}'s normal path — CSRF header,
   * credentials, the single-flight 401 refresh-and-retry, `ForbiddenError` /
   * `UnprocessableEntityError` / `ApiError` handling, the empty-body guard — so
   * callers see byte-identical answers and errors to `apiClient.patch`.
   *
   * Only for small bodies: the fetch spec caps the buffered body of a keepalive
   * request at 64 KiB and throws a `TypeError` above it (a preference payload
   * is a handful of keys, far below that).
   */
  patchKeepalive<T>(path: string, body: unknown, timeoutMs?: number): Promise<T> {
    return apiFetch<T>(path, {
      method: "PATCH",
      body: JSON.stringify(body),
      keepalive: true,
      timeoutMs,
    });
  },

  delete<T = void>(path: string, body?: unknown, timeoutMs?: number): Promise<T> {
    const options: ApiFetchOptions = { method: "DELETE", timeoutMs };
    if (body !== undefined) {
      options.body = JSON.stringify(body);
    }
    return apiFetch<T>(path, options);
  },
};

// ---------------------------------------------------------------------------
// Error message extraction (REQ-L2-RF-011)
// ---------------------------------------------------------------------------

/**
 * Extract a message that is safe to *show a user*, or `null` when the thrown
 * value carries none.
 *
 * Prefers the first field-level detail
 * (`error.details[0].errors[0]` — e.g. the free-text/XSS guard's
 * "contains disallowed content: ..." on `title`, GitHub #340) over the
 * generic top-level `error.message`, because the top-level message of a
 * serializer rejection is only the localised "Validation failed" placeholder
 * (`build_error_response` in `backend/rest_api/serializers.py`).
 *
 * Typed errors thrown by {@link apiFetch} itself (`ForbiddenError`,
 * `UnprocessableEntityError`, `RequestTimeoutError`) are plain `Error`
 * subclasses with a user-facing message, so those are returned too.
 *
 * Returning `null` — instead of `String(err)` — is the point: it lets a caller
 * fall back to its own localised copy ("Failed to create requirement.")
 * for a genuinely opaque failure without ever rendering an `[object Object]`
 * dump, while still preferring the server's specific reason when there is one:
 *
 * ```ts
 * setCreateError(extractApiErrorMessage(err) ?? t("req.createFailed"));
 * ```
 */
/** Structured view of a thrown API error — typed base first, legacy envelope second. */
export interface ApiErrorMeta {
  status?: number;
  code?: string;
  details: ApiErrorDetail[];
  requestId?: string;
  message?: string;
}

/** Read `status`/`code`/`details`/`requestId` from the typed base when present. */
export function getApiErrorMeta(err: unknown): ApiErrorMeta {
  if (err instanceof ApiRequestError) {
    return {
      status: err.status,
      code: err.code,
      details: err.details,
      requestId: err.requestId,
      message: err.message || err.error?.message,
    };
  }
  const apiErr = err as Partial<ApiError> | null;
  return {
    code: apiErr?.error?.code,
    details: apiErr?.error?.details ?? [],
    message: apiErr?.error?.message,
  };
}

/**
 * Raw browser transport strings that must never be rendered as an error
 * message (they say nothing actionable and look like a crash). Shared by
 * `toUserErrorMessage` and every legacy caller of `extractErrorMessage`.
 */
const TRANSPORT_ERROR_MESSAGES = new Set([
  "failed to fetch",
  "load failed",
  "networkerror when attempting to fetch resource.",
  "network request failed",
  "the network connection was lost.",
]);

/** Whether *err* is a fetch/transport failure rather than an API rejection. */
export function isTransportError(err: unknown): boolean {
  if (err instanceof TypeError) return true;
  if (err instanceof Error) {
    return TRANSPORT_ERROR_MESSAGES.has(err.message.trim().toLowerCase());
  }
  return false;
}

export function extractApiErrorMessage(err: unknown): string | null {
  // R2A-006: the structured fields of the typed base win over the legacy raw
  // `{ error }` envelope, which stays as a fallback for hand-built objects and
  // mocks so existing callers see identical messages.
  const { details, message } = getApiErrorMeta(err);
  const detail = details[0];
  const detailMsg = detail?.errors?.[0];
  // Qualify with the field the server named. Field-level messages are written
  // to be read next to their field ("is required", "does not match ..."), but
  // every caller here renders them detached from the form — as a dialog-level
  // alert — where a bare "is required" says nothing about *what* is required.
  // The server already sends `details[0].field`; dropping it was the whole
  // defect.
  if (detailMsg) return detail?.field ? `${detail.field}: ${detailMsg}` : detailMsg;
  if (message) return message;
  if (err instanceof Error && err.message) {
    return isTransportError(err) ? null : err.message;
  }
  return null;
}

/**
 * Extract a human-readable message from a thrown ApiError. Prefers the
 * first field-level detail (e.g. serializer validation on parent_id)
 * over the generic top-level message.
 *
 * Always returns a string; use {@link extractApiErrorMessage} when a
 * localised fallback should win over a stringified unknown value.
 */
export function extractErrorMessage(err: unknown): string {
  const message = extractApiErrorMessage(err);
  if (message !== null) return message;
  // A transport failure has no useful server sentence; return "" so callers'
  // localized fallbacks (a `t(...)` expression) win instead of echoing the browser.
  return isTransportError(err) ? "" : String(err);
}

// ---------------------------------------------------------------------------
// Paginated list helper
// ---------------------------------------------------------------------------

export async function getList<T>(
  path: string,
  params: Record<string, string> = {}
): Promise<PaginatedResponse<T>> {
  const qs = new URLSearchParams(params).toString();
  const fullPath = qs ? `${path}?${qs}` : path;
  return apiClient.get<PaginatedResponse<T>>(fullPath);
}

// ---------------------------------------------------------------------------
// Full-pagination list helpers (issue C — the backend's default page size of
// 25 silently truncated workspace entity lists that only fetched page 1).
// Follows the paginator's `next` link until exhaustion and returns the
// de-duplicated full result set. `getAllPages` keeps its original `T[]`
// return type; `getAllPagesWithCount` additionally exposes the backend's
// `count` for callers that need the envelope (R2A-005).
// ---------------------------------------------------------------------------

/**
 * Turn a paginator `next` link into the path `apiClient.get` expects.
 *
 * The backend may return `next` as an absolute URL (sometimes with a host
 * different from the SPA's), as a path starting with /api/v1, or as a path
 * relative to /api/v1. `apiClient.get` prepends /api/v1, so we always strip
 * down to the path relative to that prefix. This is the single copy of that
 * rule — the API wrappers must not re-implement it (R2A-008).
 */
export function normalizeApiUrl(url: string): string {
  const m = url.match(/^(https?:\/\/[^/]+)?(\/api\/v1)?(\/.*)$/);
  const pathWithQuery = m ? m[3] : url;
  return pathWithQuery.startsWith("/") ? pathWithQuery : `/${pathWithQuery}`;
}

/** Result of a full pagination walk: the merged rows plus the backend count. */
export interface PaginatedAllResult<T> {
  count: number;
  results: T[];
}

/**
 * Progress of an in-flight full pagination walk (issue #2104).
 *
 * `loaded` counts the rows delivered so far (de-duplicated, so it never
 * exceeds `total`); `total` is the backend's own `count`. Handed to the
 * `onPage` callback after every page so a caller can render incrementally
 * instead of blocking until the last page arrives — a `/tracelinks/` walk over
 * a real workspace is ~15 serial round-trips.
 */
export interface PageWalkProgress {
  loaded: number;
  total: number;
  /** 1-based index of the page that just arrived. */
  page: number;
}

async function walkAllPages<T extends { id: string }>(
  path: string,
  params: Record<string, string>,
  onPage?: (rows: readonly T[], progress: PageWalkProgress) => void
): Promise<PaginatedAllResult<T>> {
  const seen = new Set<string>();
  const all: T[] = [];
  const collect = (page: PaginatedResponse<T>): void => {
    for (const item of page.results) {
      if (!seen.has(item.id)) {
        seen.add(item.id);
        all.push(item);
      }
    }
  };

  const resp = await getList<T>(path, {
    ...params,
    page_size: params.page_size ?? "100",
  });
  const count = resp.count;
  collect(resp);
  onPage?.([...all], { loaded: all.length, total: count, page: 1 });

  let nextUrl: string | null = resp.next;
  let pageCount = 0;
  // A malformed backend can hand back a `next` link that points at a page we
  // already fetched (self-referencing or cyclic). Following it would re-request
  // the same page until the 100-page cap; remember every fetched URL and stop
  // on the first repeat instead.
  const seenUrls = new Set<string>();

  while (nextUrl && pageCount < 100) {
    const normalizedNext = normalizeApiUrl(nextUrl);
    if (seenUrls.has(normalizedNext)) {
      console.warn(
        `getAllPages(${path}): next link repeats an already fetched URL (${normalizedNext}) — ` +
          "stopping to avoid an endless loop; the returned list may be incomplete."
      );
      break;
    }
    seenUrls.add(normalizedNext);
    pageCount += 1;
    const nextResp = await apiClient.get<PaginatedResponse<T>>(normalizedNext);
    collect(nextResp);
    onPage?.([...all], {
      loaded: all.length,
      total: Math.max(count, all.length),
      page: pageCount + 1,
    });
    nextUrl = nextResp.next;
  }

  // Deep-Dive E-1: the 100-page cap above is intentional (out of scope to
  // change), but exiting the loop while `nextUrl` is still non-null means
  // more pages existed and were silently dropped. Surface that in the
  // console so a truncated list is at least visible/debuggable instead of
  // being mistaken for "this is the complete list".
  if (nextUrl && pageCount >= 100) {
    console.warn(
      `getAllPages(${path}): stopped after ${pageCount} pages (cap reached) — ` +
        "further pages exist but were not fetched; the returned list is incomplete."
    );
  }

  return { count, results: all };
}

/** Walk every page and resolve to a plain array (original, non-breaking API). */
export async function getAllPages<T extends { id: string }>(
  path: string,
  params: Record<string, string> = {}
): Promise<T[]> {
  return (await walkAllPages<T>(path, params)).results;
}

/** Walk every page and resolve to `{ count, results }` (R2A-005). */
export async function getAllPagesWithCount<T extends { id: string }>(
  path: string,
  params: Record<string, string> = {}
): Promise<PaginatedAllResult<T>> {
  return walkAllPages<T>(path, params);
}

/**
 * Walk every page, reporting each arriving page (issue #2104).
 *
 * Same merge/de-duplication contract as `getAllPagesWithCount`, plus an
 * `onPage` callback fired after every page. The first call happens as soon as
 * page 1 lands, which is what lets a caller paint something useful while the
 * remaining pages are still in flight (the traceability view's 7k-link walk
 * used to leave a blank screen for ~38 s).
 */
export async function getAllPagesWithProgress<T extends { id: string }>(
  path: string,
  params: Record<string, string> = {},
  onPage?: (rows: readonly T[], progress: PageWalkProgress) => void
): Promise<PaginatedAllResult<T>> {
  return walkAllPages<T>(path, params, onPage);
}
