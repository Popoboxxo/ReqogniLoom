/**
 * Co-located tests for the central API client (REQ-051).
 *
 * Focus: the response handling must distinguish HTTP 401 (clear auth state
 * and redirect to login) from HTTP 403 (throw ForbiddenError, no logout).
 */

import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import {
  AI_TIMEOUT_REGISTER,
  advanceAuthSessionGeneration,
  apiClient,
  asList,
  defaultTimeoutMsFor,
  extractApiErrorMessage,
  extractErrorMessage,
  getAllPagesWithProgress,
  resetUnauthorizedGuard,
  setUnauthorizedHandler,
  setWorkspaceForbiddenHandler,
  parseRetryAfterMs,
  readCookie,
  RequestTimeoutError,
} from "./client";
import { ApiRequestError, ForbiddenError, UnprocessableEntityError } from "./errors";
import { clear as clearRateLimitBus, subscribe as subscribeRateLimit } from "./rate-limit-bus";
import type { RateLimitEvent } from "./rate-limit-bus";

function mockResponse(status: number, body: unknown = {}): Response {
  return {
    ok: status >= 200 && status < 300,
    status,
    json: async () => body,
  } as Response;
}

describe("apiClient — 401 vs 403 handling (REQ-051)", () => {
  const unauthorizedHandler = vi.fn();

  beforeEach(() => {
    vi.clearAllMocks();
    advanceAuthSessionGeneration();
    setUnauthorizedHandler(unauthorizedHandler);
    resetUnauthorizedGuard();
    document.documentElement.lang = "en";
  });

  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("on 401 invokes the unauthorized handler (logout/redirect)", async () => {
    vi.spyOn(globalThis, "fetch").mockResolvedValue(mockResponse(401));

    await expect(apiClient.get("/requirements")).rejects.toBeDefined();
    expect(unauthorizedHandler).toHaveBeenCalledTimes(1);
  });

  it("can suppress the global handler for a session-restore request", async () => {
    vi.spyOn(globalThis, "fetch").mockResolvedValue(mockResponse(401));

    await expect(
      apiClient.get("/auth/me/", { suppressUnauthorizedNotification: true })
    ).rejects.toBeDefined();
    expect(unauthorizedHandler).not.toHaveBeenCalled();
  });

  it("on 429 does NOT invoke the unauthorized handler (throttled is not logged out)", async () => {
    // #2597: the session-restore probe is throttled before it is answered.
    // Only a 401 may clear auth state / redirect to /login.
    vi.spyOn(globalThis, "fetch").mockResolvedValue({
      ok: false,
      status: 429,
      headers: { get: () => "0" },
      json: async () => ({}),
    } as unknown as Response);

    await expect(
      apiClient.get("/auth/me/", { suppressUnauthorizedNotification: true })
    ).rejects.toMatchObject({ status: 429 });
    expect(unauthorizedHandler).not.toHaveBeenCalled();
  });

  it("on 403 throws ForbiddenError and does NOT log the user out", async () => {
    vi.spyOn(globalThis, "fetch").mockResolvedValue(mockResponse(403));

    await expect(apiClient.get("/requirements")).rejects.toBeInstanceOf(ForbiddenError);
    expect(unauthorizedHandler).not.toHaveBeenCalled();
  });

  it("on a workspace-scoped 403 reports the workspace id (#2472)", async () => {
    const forbiddenHandler = vi.fn();
    setWorkspaceForbiddenHandler(forbiddenHandler);
    vi.spyOn(globalThis, "fetch").mockResolvedValue(mockResponse(403));
    const workspaceId = "11111111-2222-3333-4444-555555555555";

    await expect(apiClient.get(`/workspaces/${workspaceId}/banner/`)).rejects.toBeInstanceOf(
      ForbiddenError
    );

    expect(forbiddenHandler).toHaveBeenCalledWith(workspaceId);
    setWorkspaceForbiddenHandler(null);
  });

  it("a non-workspace 403 reports no workspace (#2472)", async () => {
    const forbiddenHandler = vi.fn();
    setWorkspaceForbiddenHandler(forbiddenHandler);
    vi.spyOn(globalThis, "fetch").mockResolvedValue(mockResponse(403));

    await expect(apiClient.get("/requirements")).rejects.toBeInstanceOf(ForbiddenError);

    expect(forbiddenHandler).not.toHaveBeenCalled();
    setWorkspaceForbiddenHandler(null);
  });

  it("on 403 passes through the server detail message (REQ-138)", async () => {
    vi.spyOn(globalThis, "fetch").mockResolvedValue(
      mockResponse(403, {
        detail: "CSRF Failed: Origin checking failed.",
      })
    );

    await expect(apiClient.get("/requirements")).rejects.toThrow(
      "CSRF Failed: Origin checking failed."
    );
  });

  it("on 403 without JSON detail falls back to the default message (REQ-138)", async () => {
    vi.spyOn(globalThis, "fetch").mockResolvedValue({
      ok: false,
      status: 403,
      json: async () => {
        throw new Error("no body");
      },
    } as unknown as Response);

    await expect(apiClient.get("/requirements")).rejects.toThrow(/permission/i);
  });

  it("ForbiddenError carries status 403 and a permission message", () => {
    const err = new ForbiddenError();
    expect(err.status).toBe(403);
    expect(err.name).toBe("ForbiddenError");
    expect(err.message).toMatch(/permission/i);
  });
});

// ---------------------------------------------------------------------------
// readCookie (N-1196)
// ---------------------------------------------------------------------------

describe("readCookie", () => {
  it("matches the cookie name literally, not as a regex", () => {
    // Without escaping, "csrf.token" compiles to a pattern whose '.' also
    // matches the 'X' in "csrfXtoken" and returns the wrong value.
    document.cookie = "csrfXtoken=wrong";
    expect(readCookie("csrf.token")).toBeNull();
  });

  it("reads the exact cookie even when a look-alike exists", () => {
    document.cookie = "meta+X=wrong";
    document.cookie = "meta.X=right";
    expect(readCookie("meta.X")).toBe("right");
  });
});

// ---------------------------------------------------------------------------
// Empty 2xx bodies (M-1244)
// ---------------------------------------------------------------------------

describe("apiClient — empty 2xx bodies (M-1244)", () => {
  beforeEach(() => {
    advanceAuthSessionGeneration();
    resetUnauthorizedGuard();
    document.documentElement.lang = "en";
  });

  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("treats an empty body without a content-length header as no content", async () => {
    // Real-world shape: HTTP/2 or chunked transfer -> no Content-Length.
    vi.spyOn(globalThis, "fetch").mockResolvedValue({
      ok: true,
      status: 200,
      headers: { get: () => null },
      text: async () => "",
    } as unknown as Response);

    await expect(apiClient.get("/main-goals/current/")).resolves.toBeUndefined();
  });

  it("still parses a non-empty body read as text", async () => {
    vi.spyOn(globalThis, "fetch").mockResolvedValue({
      ok: true,
      status: 200,
      headers: { get: () => null },
      text: async () => JSON.stringify({ id: "1" }),
    } as unknown as Response);

    await expect(apiClient.get("/requirements/1/")).resolves.toEqual({ id: "1" });
  });
});

// ---------------------------------------------------------------------------
// GitHub #135 — silent token refresh + single-flight retry
// ---------------------------------------------------------------------------

describe("apiClient — silent token refresh on 401 (GitHub #135)", () => {
  const unauthorizedHandler = vi.fn();

  beforeEach(() => {
    vi.clearAllMocks();
    advanceAuthSessionGeneration();
    setUnauthorizedHandler(unauthorizedHandler);
    resetUnauthorizedGuard();
    document.documentElement.lang = "en";
  });

  afterEach(() => {
    vi.restoreAllMocks();
  });

  function isRefreshUrl(url: unknown): boolean {
    return typeof url === "string" && url.includes("/auth/refresh/");
  }

  it("on 401 refreshes silently and retries the original request once", async () => {
    let originalCalls = 0;
    vi.spyOn(globalThis, "fetch").mockImplementation(async (url) => {
      if (isRefreshUrl(url)) return mockResponse(200, {});
      originalCalls += 1;
      return originalCalls === 1 ? mockResponse(401) : mockResponse(200, { id: "1" });
    });

    const result = await apiClient.get("/requirements/1");

    expect(result).toEqual({ id: "1" });
    expect(originalCalls).toBe(2); // 401 then a successful retry
    expect(unauthorizedHandler).not.toHaveBeenCalled();
  });

  it("ignores a stale 401 after the auth session generation changes", async () => {
    let resolveOriginal!: (response: Response) => void;
    let markStarted!: () => void;
    const originalResponse = new Promise<Response>((resolve) => {
      resolveOriginal = resolve;
    });
    const started = new Promise<void>((resolve) => {
      markStarted = resolve;
    });
    let refreshCalls = 0;
    vi.spyOn(globalThis, "fetch").mockImplementation(async (url) => {
      if (isRefreshUrl(url)) {
        refreshCalls += 1;
        return mockResponse(200, {});
      }
      markStarted();
      return originalResponse;
    });

    const pending = apiClient.get("/requirements/1");
    await started;
    advanceAuthSessionGeneration();
    resolveOriginal(mockResponse(401));

    await expect(pending).rejects.toMatchObject({
      error: { code: "AUTHENTICATION_REQUIRED" },
    });
    expect(refreshCalls).toBe(0);
    expect(unauthorizedHandler).not.toHaveBeenCalled();
  });

  it("does not retry more than once (no infinite loop if the retry also 401s)", async () => {
    let refreshCalls = 0;
    vi.spyOn(globalThis, "fetch").mockImplementation(async (url) => {
      if (isRefreshUrl(url)) {
        refreshCalls += 1;
        return mockResponse(200, {});
      }
      return mockResponse(401);
    });

    await expect(apiClient.get("/requirements")).rejects.toBeDefined();

    // Exactly one refresh attempt for the one original 401 (the retry's own
    // 401 must NOT trigger a second refresh — that would loop forever).
    expect(refreshCalls).toBe(1);
    expect(unauthorizedHandler).toHaveBeenCalledTimes(1);
  });

  it("when refresh also fails, clears auth state exactly once", async () => {
    vi.spyOn(globalThis, "fetch").mockResolvedValue(mockResponse(401));

    await expect(apiClient.get("/requirements")).rejects.toBeDefined();
    expect(unauthorizedHandler).toHaveBeenCalledTimes(1);
  });

  it("single-flight: concurrent 401s share exactly one refresh call", async () => {
    let refreshCalls = 0;
    let originalCalls = 0;
    let releaseRefresh: () => void = () => undefined;
    const refreshGate = new Promise<void>((resolve) => {
      releaseRefresh = resolve;
    });
    vi.spyOn(globalThis, "fetch").mockImplementation(async (url) => {
      if (isRefreshUrl(url)) {
        refreshCalls += 1;
        // Hold the refresh behind a concrete signal until BOTH original
        // requests have been issued. A 5 ms sleep could pass with the two
        // requests sequentially (and fail on a loaded CI runner); the gate
        // guarantees the overlapping 401s this test is about.
        await refreshGate;
        return mockResponse(200, {});
      }
      originalCalls += 1;
      if (originalCalls === 2) releaseRefresh();
      return originalCalls <= 2 ? mockResponse(401) : mockResponse(200, { ok: true });
    });

    await Promise.all([apiClient.get("/requirements"), apiClient.get("/architecture")]);

    expect(refreshCalls).toBe(1);
    expect(unauthorizedHandler).not.toHaveBeenCalled();
  });

  it("does not attempt a refresh for a 401 from /auth/login/ itself", async () => {
    let refreshCalls = 0;
    vi.spyOn(globalThis, "fetch").mockImplementation(async (url) => {
      if (isRefreshUrl(url)) refreshCalls += 1;
      return mockResponse(401);
    });

    await expect(
      apiClient.post("/auth/login/", { username: "x", password: "y" })
    ).rejects.toBeDefined();

    expect(refreshCalls).toBe(0);
    expect(unauthorizedHandler).toHaveBeenCalledTimes(1);
  });

  it("does not attempt a refresh for a 401 from an auth sub-path or with a query (M-1245)", async () => {
    for (const path of ["/auth/login/?next=/dashboard", "/auth/login/mfa/", "/auth/refresh/"]) {
      let refreshCalls = 0;
      vi.spyOn(globalThis, "fetch").mockImplementation(async (url) => {
        if (isRefreshUrl(url)) refreshCalls += 1;
        return mockResponse(401);
      });

      await expect(apiClient.post(path, {})).rejects.toBeDefined();

      // /auth/refresh/ is the refresh call itself (counts once); the login
      // variants must not trigger a refresh at all.
      expect(refreshCalls, path).toBe(path === "/auth/refresh/" ? 1 : 0);
      vi.restoreAllMocks();
      resetUnauthorizedGuard();
    }
  });

  it("does not attempt a second refresh for a 401 from /auth/refresh/ itself", async () => {
    let refreshCalls = 0;
    vi.spyOn(globalThis, "fetch").mockImplementation(async (url) => {
      if (isRefreshUrl(url)) refreshCalls += 1;
      return mockResponse(401);
    });

    await expect(apiClient.post("/auth/refresh/", {})).rejects.toBeDefined();

    // The call itself counts once; no nested refresh-of-the-refresh.
    expect(refreshCalls).toBe(1);
    expect(unauthorizedHandler).toHaveBeenCalledTimes(1);
  });

  it("a successful refresh re-arms the unauthorized notification for a later expiry", async () => {
    let phase: "first-refresh-ok" | "second-refresh-fails" = "first-refresh-ok";
    let originalCallsInPhase = 0;
    vi.spyOn(globalThis, "fetch").mockImplementation(async (url) => {
      if (isRefreshUrl(url)) {
        return phase === "first-refresh-ok" ? mockResponse(200, {}) : mockResponse(401);
      }
      originalCallsInPhase += 1;
      // The very first original call in phase 1 401s (triggering the
      // refresh); its retry, and every call in phase 2, succeed at the HTTP
      // level down to the point where the (failing) refresh takes over.
      return phase === "first-refresh-ok" && originalCallsInPhase === 1
        ? mockResponse(401)
        : mockResponse(200, {});
    });

    // First expiry: refresh succeeds, the retry goes through -> no notification.
    await apiClient.get("/requirements");
    expect(unauthorizedHandler).not.toHaveBeenCalled();

    // Second expiry, later: the original call itself now 401s again, but this
    // time the refresh fails -> the (re-armed) guard must fire again.
    phase = "second-refresh-fails";
    originalCallsInPhase = 0;
    vi.spyOn(globalThis, "fetch").mockImplementation(async (url) => {
      if (isRefreshUrl(url)) return mockResponse(401);
      return mockResponse(401);
    });

    await expect(apiClient.get("/requirements")).rejects.toBeDefined();
    expect(unauthorizedHandler).toHaveBeenCalledTimes(1);
  });
});

describe("apiClient — request timeout (GitHub #450)", () => {
  // A hung fetch() must eventually reject instead of leaving the caller's
  // Promise pending forever — otherwise a `try { } finally { setIsLoading(false) }`
  // caller (MetricsDashboard, AuditDashboard) never resets its loading flag,
  // leaving the Refresh button/filter controls stuck disabled indefinitely.
  beforeEach(() => {
    vi.useFakeTimers();
  });

  afterEach(() => {
    vi.useRealTimers();
    vi.restoreAllMocks();
  });

  it("aborts and rejects with RequestTimeoutError once the request hangs past the timeout", async () => {
    vi.spyOn(globalThis, "fetch").mockImplementation(
      (_url, init?: RequestInit) =>
        new Promise((_resolve, reject) => {
          // Mirror real fetch()'s abort behaviour: never settle on its own,
          // only reject once the AbortSignal fires.
          init?.signal?.addEventListener("abort", () => {
            reject(new DOMException("The operation was aborted.", "AbortError"));
          });
        })
    );

    const pending = apiClient.get("/metrics/");
    const assertion = expect(pending).rejects.toBeInstanceOf(RequestTimeoutError);

    await vi.advanceTimersByTimeAsync(30_000);

    await assertion;
  });

  it("does not touch fetch's own AbortSignal wiring for a request that resolves before the timeout", async () => {
    vi.spyOn(globalThis, "fetch").mockResolvedValue(mockResponse(200, { ok: true }));

    await expect(apiClient.get("/metrics/")).resolves.toEqual({ ok: true });
  });

  // GitHub #445: real LLM calls (compressed bundle export, AI decomposition,
  // ...) legitimately take far longer than 30s. Requests to these paths must
  // survive the normal 30s window instead of being killed mid-response.
  it("does not abort a known long-running LLM path at the normal 30s timeout", async () => {
    let aborted = false;
    vi.spyOn(globalThis, "fetch").mockImplementation(
      (_url, init?: RequestInit) =>
        new Promise((resolve, reject) => {
          init?.signal?.addEventListener("abort", () => {
            aborted = true;
            reject(new DOMException("The operation was aborted.", "AbortError"));
          });
          // Resolves well past 30s but comfortably inside the 290s AI
          // budget for long-running paths.
          setTimeout(() => resolve(mockResponse(200, { drafts: [] })), 90_000);
        })
    );

    const pending = apiClient.post(
      "/requirements/11111111-1111-1111-1111-111111111111/decompose-next-level/",
      {}
    );

    await vi.advanceTimersByTimeAsync(30_000);
    expect(aborted).toBe(false);

    await vi.advanceTimersByTimeAsync(60_000);
    await expect(pending).resolves.toEqual({ drafts: [] });
    expect(aborted).toBe(false);
  });

  it("aborts a known long-running LLM path once it exceeds the 290s AI budget", async () => {
    vi.spyOn(globalThis, "fetch").mockImplementation(
      (_url, init?: RequestInit) =>
        new Promise((_resolve, reject) => {
          init?.signal?.addEventListener("abort", () => {
            reject(new DOMException("The operation was aborted.", "AbortError"));
          });
        })
    );

    const pending = apiClient.get(
      "/architecture/22222222-2222-2222-2222-222222222222/requirement-bundle/?mode=compressed"
    );
    const assertion = expect(pending).rejects.toBeInstanceOf(RequestTimeoutError);

    // T9: above every server budget (T3 = 180 s, T11 = 120 s), so the backend
    // always gives up before the browser does.
    await vi.advanceTimersByTimeAsync(290_000);

    await assertion;
  });

  it("an explicit timeoutMs overrides both the 30s default and the long-running-path default", async () => {
    vi.spyOn(globalThis, "fetch").mockImplementation(
      (_url, init?: RequestInit) =>
        new Promise((_resolve, reject) => {
          init?.signal?.addEventListener("abort", () => {
            reject(new DOMException("The operation was aborted.", "AbortError"));
          });
        })
    );

    // A plain CRUD path, but called with a short explicit override — must
    // abort well before the 30s default.
    const pending = apiClient.get("/requirements/1", 5_000);
    const assertion = expect(pending).rejects.toBeInstanceOf(RequestTimeoutError);

    await vi.advanceTimersByTimeAsync(5_000);

    await assertion;
  });
});

// ---------------------------------------------------------------------------
// AI timeout register (issue #2333) -- one row per AI path, regex-matched
// ---------------------------------------------------------------------------

describe("AI_TIMEOUT_REGISTER (issue #2333)", () => {
  const AI_PATHS = [
    "/needs/11111111-1111-1111-1111-111111111111/derive-requirements/",
    "/needs/11111111-1111-1111-1111-111111111111/derive/",
    "/requirements/11111111-1111-1111-1111-111111111111/decompose-next-level/",
    "/requirements/11111111-1111-1111-1111-111111111111/derive-testcase/",
    "/requirements/11111111-1111-1111-1111-111111111111/suggest-architecture/",
    "/architecture/11111111-1111-1111-1111-111111111111/derive-risks/",
    "/workspaces/11111111-1111-1111-1111-111111111111/architecture/decompose/",
    "/workspaces/11111111-1111-1111-1111-111111111111/architecture/decompose/commit/",
    "/adrs/derive-from-decision/",
    "/glossary/derive/",
    "/architecture/11111111-1111-1111-1111-111111111111/requirement-bundle/?mode=compressed",
    "/main-goals/generate/",
    "/interviews/11111111-1111-1111-1111-111111111111/chat/",
    "/workspaces/11111111-1111-1111-1111-111111111111/memory/ask/",
    "/workspaces/11111111-1111-1111-1111-111111111111/quality/assess/",
    "/workspaces/11111111-1111-1111-1111-111111111111/audit/ai-review/",
  ];

  // Paths with no AI budget (or a shorter one) stay on the normal 30s.
  const DEFAULT_PATHS = [
    // Manual persist, no LLM -- despite the similar name.
    "/requirements/11111111-1111-1111-1111-111111111111/derive/",
    // AI-backed reads capped at 20s server-side (T4).
    "/workspaces/11111111-1111-1111-1111-111111111111/summaries/Requirement/refresh/",
    "/artifacts/11111111-1111-1111-1111-111111111111/summary/",
    // Ordinary CRUD.
    "/requirements/",
    "/auth/me/",
  ];

  it.each(AI_PATHS)("gives the AI path %s the AI budget", (path) => {
    expect(defaultTimeoutMsFor(path)).toBe(290_000);
  });

  it.each(DEFAULT_PATHS)("keeps %s on the default budget", (path) => {
    expect(defaultTimeoutMsFor(path)).toBe(30_000);
  });

  it("keeps the AI budget above every server budget", () => {
    // LLM_LONG_RUNNING_TIMEOUT (T3) / Honcho ask (T11) / LLM_SYNC_TIMEOUT (T2):
    // the backend must always be the layer that gives up first.
    expect(290_000).toBeGreaterThan(180_000);
    expect(290_000).toBeGreaterThan(120_000);
    expect(290_000).toBeGreaterThan(60_000);
  });

  it("is first-match-wins", () => {
    for (const path of [...AI_PATHS, ...DEFAULT_PATHS]) {
      const first = AI_TIMEOUT_REGISTER.find((entry) => entry.pattern.test(path));
      expect(first?.timeoutMs ?? 30_000).toBe(defaultTimeoutMsFor(path));
    }
  });

  it("does not match an AI path by a mere substring of its id segment", () => {
    // A path that only LOOKS like an AI action must not get the AI budget:
    // `/requirements/<id>/derive/extra/` is not a registered action.
    expect(defaultTimeoutMsFor("/requirements/1/derive-extra/")).toBe(30_000);
  });
});

/**
 * GitHub #339 / #340 — the SPA swallowed server validation errors on save.
 *
 * `extractApiErrorMessage` is the seam every save/create handler now uses to
 * decide *what* to show: the server's own reason when there is one, otherwise
 * `null` so the caller can fall back to its own localised copy instead of
 * rendering `[object Object]`.
 */
describe("extractApiErrorMessage (#339/#340)", () => {
  it("prefers the field-level detail over the generic top-level message", () => {
    // Shape produced by build_error_response() for a serializer rejection —
    // see backend/rest_api/tests/test_security_hardening_269.py
    // ::test_rejection_uses_the_standard_error_envelope.
    expect(
      extractApiErrorMessage({
        error: {
          code: "VALIDATION_ERROR",
          message: "Validation failed.",
          details: [
            {
              field: "title",
              errors: [
                "contains disallowed content: HTML markup is not permitted in free-text fields.",
              ],
            },
          ],
        },
      })
    ).toBe("title: contains disallowed content: HTML markup is not permitted in free-text fields.");
  });

  it("names the offending field, because the caller renders this detached from it", () => {
    // Regression: the attribute-definition create gate rejects a missing
    // field with the bare message "is required". Every caller shows this as a
    // dialog-level alert, so without the field name the user was told only
    // that *something* was required. `details[0].field` was already on the
    // wire and simply discarded.
    expect(
      extractApiErrorMessage({
        error: {
          code: "VALIDATION_ERROR",
          message: "acceptance_criteria: is required",
          details: [{ field: "acceptance_criteria", errors: ["is required"] }],
        },
      })
    ).toBe("acceptance_criteria: is required");
  });

  it("still returns a bare detail message when the server names no field", () => {
    expect(
      extractApiErrorMessage({
        error: {
          code: "VALIDATION_ERROR",
          message: "Validation failed.",
          details: [{ errors: ["is required"] }],
        },
      })
    ).toBe("is required");
  });

  it("falls back to the top-level message when there are no field details", () => {
    // Shape produced by _service_error_response() for an application-layer
    // ValidationError, e.g. the extended preset's change_reason policy.
    expect(
      extractApiErrorMessage({
        error: {
          code: "VALIDATION_ERROR",
          message: "change_reason required by workspace preset policy",
          details: [],
        },
      })
    ).toBe("change_reason required by workspace preset policy");
  });

  it("returns the message of the typed errors apiFetch itself throws", () => {
    expect(extractApiErrorMessage(new ForbiddenError())).toBe(
      "You do not have permission to perform this action."
    );
  });

  it("returns null for an opaque value so the caller's own copy wins", () => {
    expect(extractApiErrorMessage({ something: "unexpected" })).toBeNull();
    expect(extractApiErrorMessage(undefined)).toBeNull();
  });

  it("extractErrorMessage still always yields a string and never '[object Object]'", () => {
    expect(extractErrorMessage({ nope: true })).toBe("");
    expect(extractErrorMessage({ error: { code: "X", message: "boom", details: [] } })).toBe(
      "boom"
    );
  });
});

// ---------------------------------------------------------------------------
// Keepalive writes — a preference change must survive the page that sent it
// (connection view V.5: toggle the edge switch, reload, the switch stayed on)
// ---------------------------------------------------------------------------

describe("apiClient.patchKeepalive — writes that outlive the document", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    advanceAuthSessionGeneration();
    setUnauthorizedHandler(vi.fn());
    resetUnauthorizedGuard();
    document.documentElement.lang = "en";
  });

  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("sends the PATCH with keepalive: true", async () => {
    const fetchSpy = vi
      .spyOn(globalThis, "fetch")
      .mockResolvedValue(mockResponse(200, { values: { a: false } }));

    const result = await apiClient.patchKeepalive("/users/me/preference-values/", {
      values: { a: false },
    });

    expect(result).toEqual({ values: { a: false } });
    const [url, init] = fetchSpy.mock.calls[0];
    expect(url).toBe("/api/v1/users/me/preference-values/");
    expect(init?.method).toBe("PATCH");
    // The whole point: without this flag the browser aborts the request when
    // the document unloads, and the reload shows the previous value again.
    expect(init?.keepalive).toBe(true);
    expect(init?.body).toBe(JSON.stringify({ values: { a: false } }));
  });

  it("keeps the shared response handling (a 403 stays a ForbiddenError)", async () => {
    vi.spyOn(globalThis, "fetch").mockResolvedValue(
      mockResponse(403, { detail: "CSRF Failed: Origin checking failed." })
    );

    await expect(
      apiClient.patchKeepalive("/users/me/preference-values/", { values: {} })
    ).rejects.toBeInstanceOf(ForbiddenError);
  });

  it("keeps the same handler/notification behaviour on 401 as apiClient.patch", async () => {
    const unauthorizedHandler = vi.fn();
    setUnauthorizedHandler(unauthorizedHandler);
    // Both the write and the refresh fail → one notification, then a typed error.
    vi.spyOn(globalThis, "fetch").mockResolvedValue(mockResponse(401));

    await expect(
      apiClient.patchKeepalive("/users/me/preference-values/", { values: {} })
    ).rejects.toMatchObject({ error: { code: "AUTHENTICATION_REQUIRED" } });
    expect(unauthorizedHandler).toHaveBeenCalledTimes(1);
  });
});

// ---------------------------------------------------------------------------
// R2A-006 — typed errors for every non-2xx status.
//
// The backend now emits a stable `error.{code,message,details}` envelope plus
// a `request_id` on every error. The client must surface all four fields on a
// common `ApiRequestError` base regardless of status, while keeping the
// existing `ForbiddenError` / `UnprocessableEntityError` subclasses (and their
// constructors) intact so no caller's `instanceof` check changes behaviour.
// ---------------------------------------------------------------------------

describe("apiClient — typed error envelope for every status (R2A-006)", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    advanceAuthSessionGeneration();
    resetUnauthorizedGuard();
    document.documentElement.lang = "en";
  });

  afterEach(() => {
    vi.restoreAllMocks();
  });

  const statuses = [
    { status: 400, code: "VALIDATION_ERROR" },
    { status: 403, code: "PERMISSION_DENIED" },
    { status: 404, code: "NOT_FOUND" },
    { status: 422, code: "UNPROCESSABLE_ENTITY" },
    { status: 500, code: "INTERNAL_SERVER_ERROR" },
  ];

  for (const { status, code } of statuses) {
    it(`exposes status/code/details/requestId on ${status}`, async () => {
      vi.spyOn(globalThis, "fetch").mockResolvedValue(
        mockResponse(status, {
          error: {
            code,
            message: `failure ${status}`,
            details: [{ field: "title", errors: ["is required"] }],
          },
          request_id: `req-${status}`,
          ...(status === 422 ? { findings: [{ rule: "I1" }] } : {}),
        })
      );

      let caught: unknown;
      try {
        await apiClient.get("/things/");
      } catch (err) {
        caught = err;
      }

      expect(caught).toBeInstanceOf(ApiRequestError);
      const typed = caught as ApiRequestError;
      expect(typed.status).toBe(status);
      expect(typed.code).toBe(code);
      expect(typed.details).toEqual([{ field: "title", errors: ["is required"] }]);
      expect(typed.requestId).toBe(`req-${status}`);
      // The message extractor prefers the field-level detail from the base.
      expect(extractApiErrorMessage(typed)).toBe("title: is required");
      // The legacy raw envelope stays readable for existing callers.
      expect(typed.error.code).toBe(code);
    });
  }

  it("keeps 403 as a ForbiddenError (and an ApiRequestError)", async () => {
    vi.spyOn(globalThis, "fetch").mockResolvedValue(
      mockResponse(403, {
        detail: "CSRF Failed: Origin checking failed.",
        request_id: "req-403",
      })
    );

    let caught: unknown;
    try {
      await apiClient.get("/things/");
    } catch (err) {
      caught = err;
    }

    expect(caught).toBeInstanceOf(ForbiddenError);
    expect(caught).toBeInstanceOf(ApiRequestError);
    expect((caught as ForbiddenError).status).toBe(403);
    expect((caught as ForbiddenError).requestId).toBe("req-403");
  });

  it("keeps 422 as an UnprocessableEntityError and preserves findings", async () => {
    const findings = [{ rule: "I1", message: "cycle detected" }];
    vi.spyOn(globalThis, "fetch").mockResolvedValue(
      mockResponse(422, {
        error: { code: "AUDIT_REMEDIATION_FAILED", message: "audit failed", details: [] },
        findings,
        request_id: "req-422",
      })
    );

    let caught: unknown;
    try {
      await apiClient.post("/architecture/1/decompose/commit/", {});
    } catch (err) {
      caught = err;
    }

    expect(caught).toBeInstanceOf(UnprocessableEntityError);
    expect(caught).toBeInstanceOf(ApiRequestError);
    const typed = caught as UnprocessableEntityError;
    expect(typed.findings).toEqual(findings);
    expect(typed.requestId).toBe("req-422");
    expect(typed.status).toBe(422);
  });
});

describe("asList — pagination envelope tolerance (INT-05)", () => {
  it("returns a bare array unchanged", () => {
    expect(asList<number>([1, 2, 3])).toEqual([1, 2, 3]);
  });

  it("unwraps the StandardPagination envelope's results", () => {
    const envelope = {
      count: 2,
      next: null,
      previous: null,
      page_size: 25,
      max_page_size: 100,
      results: [{ id: "a" }, { id: "b" }],
    };
    expect(asList<{ id: string }>(envelope)).toEqual([{ id: "a" }, { id: "b" }]);
  });

  it("yields [] for anything that is neither array nor envelope", () => {
    expect(asList(undefined)).toEqual([]);
    expect(asList(null)).toEqual([]);
    expect(asList({ detail: "oops" })).toEqual([]);
    // An object with a non-array `results` must not be mistaken for an envelope.
    expect(asList({ results: "not-an-array" })).toEqual([]);
  });
});

// ---------------------------------------------------------------------------
// getAllPagesWithProgress — progressive full-pagination walk (issue #2104)
// ---------------------------------------------------------------------------

describe("getAllPagesWithProgress (issue #2104)", () => {
  const page = (results: Array<{ id: string }>, next: string | null, count = 3) => ({
    count,
    next,
    previous: null,
    results,
  });

  const envelopeResponse = (body: unknown): Response =>
    ({ ok: true, status: 200, json: async () => body }) as Response;

  beforeEach(() => {
    vi.clearAllMocks();
  });

  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("reports every page as it arrives and resolves the merged set", async () => {
    vi.spyOn(globalThis, "fetch")
      .mockResolvedValueOnce(
        envelopeResponse(page([{ id: "a" }, { id: "b" }], "/api/v1/x/?page=2", 3))
      )
      .mockResolvedValueOnce(envelopeResponse(page([{ id: "c" }], null, 3)));

    const seen: Array<{ loaded: number; total: number; page: number; ids: string[] }> = [];
    const result = await getAllPagesWithProgress<{ id: string }>(
      "/tracelinks/",
      { workspace_id: "ws-1", page_size: "2" },
      (rows, progress) => {
        seen.push({
          loaded: progress.loaded,
          total: progress.total,
          page: progress.page,
          ids: rows.map((r) => r.id),
        });
      }
    );

    expect(result.count).toBe(3);
    expect(result.results.map((r) => r.id)).toEqual(["a", "b", "c"]);
    // Two callbacks, one per page — the first one fires before the walk ends,
    // which is what lets the view paint early.
    expect(seen).toHaveLength(2);
    expect(seen[0]).toMatchObject({ loaded: 2, total: 3, page: 1, ids: ["a", "b"] });
    expect(seen[1]).toMatchObject({ loaded: 3, total: 3, page: 2, ids: ["a", "b", "c"] });
  });

  it("de-duplicates rows across pages before reporting progress", async () => {
    vi.spyOn(globalThis, "fetch")
      .mockResolvedValueOnce(envelopeResponse(page([{ id: "a" }], "/api/v1/x/?page=2", 2)))
      .mockResolvedValueOnce(envelopeResponse(page([{ id: "a" }], null, 2)));

    const loaded: number[] = [];
    const result = await getAllPagesWithProgress<{ id: string }>(
      "/tracelinks/",
      {},
      (_rows, progress) => loaded.push(progress.loaded)
    );

    expect(result.results).toHaveLength(1);
    expect(loaded).toEqual([1, 1]);
  });

  it("works without a progress callback (same contract as getAllPagesWithCount)", async () => {
    vi.spyOn(globalThis, "fetch").mockResolvedValueOnce(
      envelopeResponse(page([{ id: "a" }], null, 1))
    );

    const result = await getAllPagesWithProgress<{ id: string }>("/tracelinks/");
    expect(result.count).toBe(1);
    expect(result.results.map((r) => r.id)).toEqual(["a"]);
  });
});

/**
 * GitHub #2169 — a throttled (429) write must not be dropped silently.
 *
 * The Waterkettle UI flow issues ~669 requests/min and the 9th create of 17
 * came back 429 because the shipped `.env.example` applied the production
 * ceiling to a dev stack. The client now replays a 429 inside a small, fixed
 * budget (at most 2 retries, ~5 s of added wait, `Retry-After` honoured) and
 * then throws the normal typed error.
 */
describe("apiClient — bounded 429 backoff (GitHub #2169)", () => {
  /** Response with a readable `Retry-After` header (the plain mock has none). */
  function throttled(retryAfter?: string, body: unknown = {}) {
    return {
      ok: false,
      status: 429,
      headers: {
        get: (name: string) => (name.toLowerCase() === "retry-after" ? (retryAfter ?? null) : null),
      },
      json: async () => body,
      text: async () => JSON.stringify(body),
    } as unknown as Response;
  }

  beforeEach(() => {
    vi.clearAllMocks();
    advanceAuthSessionGeneration();
    setUnauthorizedHandler(vi.fn());
    resetUnauthorizedGuard();
    document.documentElement.lang = "en";
  });

  afterEach(() => {
    vi.useRealTimers();
    vi.restoreAllMocks();
  });

  it("retries exactly once when a 429 is followed by a 200", async () => {
    const fetchSpy = vi
      .spyOn(globalThis, "fetch")
      .mockResolvedValueOnce(throttled("0"))
      .mockResolvedValueOnce(mockResponse(200, { id: "req-1" }));

    await expect(apiClient.get("/requirements/1")).resolves.toEqual({ id: "req-1" });
    expect(fetchSpy).toHaveBeenCalledTimes(2);
  });

  it("stops after two retries and surfaces the 429 instead of looping", async () => {
    const fetchSpy = vi.spyOn(globalThis, "fetch").mockImplementation(async () => throttled("0"));

    let caught: unknown;
    try {
      await apiClient.patch("/requirements/1", { title: "x" });
    } catch (err) {
      caught = err;
    }

    expect(caught).toBeInstanceOf(ApiRequestError);
    expect((caught as ApiRequestError).status).toBe(429);
    // 1 original + exactly 2 retries — never more, and the failure surfaces.
    expect(fetchSpy).toHaveBeenCalledTimes(3);
  });

  it("does not retry a non-retryable 4xx or 5xx", async () => {
    for (const status of [400, 500]) {
      const fetchSpy = vi.spyOn(globalThis, "fetch").mockResolvedValue(mockResponse(status));

      await expect(apiClient.get("/requirements/1")).rejects.toBeInstanceOf(ApiRequestError);
      expect(fetchSpy, `status ${status}`).toHaveBeenCalledTimes(1);

      vi.restoreAllMocks();
      vi.clearAllMocks();
    }
  });

  it("a 401-triggered retry cannot stack a second 429 budget on top", async () => {
    let originalCalls = 0;
    let refreshCalls = 0;
    vi.spyOn(globalThis, "fetch").mockImplementation(async (url) => {
      if (typeof url === "string" && url.includes("/auth/refresh/")) {
        refreshCalls += 1;
        return mockResponse(200, {});
      }
      originalCalls += 1;
      // 1st: expired session → 401. Then the refreshed retry is throttled.
      return originalCalls === 1 ? mockResponse(401) : throttled("0");
    });

    await expect(apiClient.get("/requirements/1")).rejects.toMatchObject({
      status: 429,
    });

    // Original endpoint: 1 (401) + 1 (retry) + at most 2 × 429 retries.
    expect(originalCalls).toBe(4);
    expect(refreshCalls).toBe(1);
  });

  it("a 429 retry shares the call's total timeout budget instead of restarting it (M-1246)", async () => {
    vi.useFakeTimers();
    let calls = 0;
    vi.spyOn(globalThis, "fetch").mockImplementation((_url, init) => {
      calls += 1;
      if (calls === 1) return Promise.resolve(throttled("1"));
      // The retry hangs until its (inherited) timeout aborts it.
      return new Promise<Response>((_resolve, reject) => {
        init?.signal?.addEventListener("abort", () => reject(new Error("aborted")));
      });
    });

    const pending = apiClient.get("/requirements/1", { timeoutMs: 2000 });
    const assertion = expect(pending).rejects.toBeInstanceOf(RequestTimeoutError);

    await vi.advanceTimersByTimeAsync(1000); // Retry-After elapses, the retry starts
    // The retry inherited only the remaining 1s of the 2s budget; with a fresh
    // full timeout per attempt it would still be pending here.
    await vi.advanceTimersByTimeAsync(1000);
    await assertion;

    expect(calls).toBe(2);
  });

  it("falls back to a short exponential delay when Retry-After is absent", async () => {
    vi.useFakeTimers();
    let calls = 0;
    vi.spyOn(globalThis, "fetch").mockImplementation(async () => {
      calls += 1;
      return calls === 1 ? throttled() : mockResponse(200, { ok: true });
    });

    const pending = apiClient.get("/requirements/1");
    // First fallback delay is 250 ms; advance far enough to release it.
    await vi.advanceTimersByTimeAsync(250);
    await expect(pending).resolves.toEqual({ ok: true });
    expect(calls).toBe(2);
  });
});

/**
 * Issue #2578 — an exhausted 429 budget must be *reported*, not just thrown.
 *
 * The reported defect: a navigation sweep over 28 routes tripped
 * `API_RATE_LIMIT_USER=600/min`, 24 sibling GETs answered 429, and every
 * affected page stayed in its "Laden…" state forever. Throwing the typed error
 * (which #2169 already did) is invisible to a route that has no error branch of
 * its own, so the client additionally reports the dead end through the
 * framework-free rate-limit bus that the shell-level notice consumes.
 *
 * What must NOT happen is just as important: a call that recovered on its first
 * retry, and a plain successful call, must stay completely silent — otherwise
 * every burst of retries would flash a warning at a user whose page is fine.
 */
describe("apiClient — exhausted 429 budget reports through the rate-limit bus (#2578)", () => {
  const received: RateLimitEvent[] = [];
  let unsubscribe: (() => void) | null = null;

  /** A throttled response; `retryAfter` mirrors the server's header. */
  function throttled(retryAfter?: string) {
    return {
      ok: false,
      status: 429,
      headers: {
        get: (name: string) => (name.toLowerCase() === "retry-after" ? (retryAfter ?? null) : null),
      },
      json: async () => ({}),
      text: async () => "{}",
    } as unknown as Response;
  }

  beforeEach(() => {
    vi.clearAllMocks();
    advanceAuthSessionGeneration();
    setUnauthorizedHandler(vi.fn());
    resetUnauthorizedGuard();
    document.documentElement.lang = "en";
    received.length = 0;
    clearRateLimitBus();
    unsubscribe = subscribeRateLimit((event) => received.push(event));
  });

  afterEach(() => {
    unsubscribe?.();
    unsubscribe = null;
    clearRateLimitBus();
    vi.restoreAllMocks();
  });

  it("emits exactly one event when the retry budget is spent and the answer is still 429", async () => {
    const fetchSpy = vi.spyOn(globalThis, "fetch").mockImplementation(async () => throttled("0"));

    await expect(apiClient.get("/preference-values/effective/")).rejects.toMatchObject({
      status: 429,
    });

    // 1 original + exactly 2 retries: the budget really was spent.
    expect(fetchSpy).toHaveBeenCalledTimes(3);
    expect(received).toEqual([{ retryAfterMs: 0, url: "/preference-values/effective/" }]);
  });

  it("emits nothing for a successful request", async () => {
    vi.spyOn(globalThis, "fetch").mockResolvedValue(mockResponse(200, { ok: true }));

    await expect(apiClient.get("/requirements")).resolves.toEqual({ ok: true });

    expect(received).toHaveLength(0);
  });

  it("emits nothing for the intermediate retries of a call that recovers", async () => {
    const fetchSpy = vi
      .spyOn(globalThis, "fetch")
      .mockResolvedValueOnce(throttled("0"))
      .mockResolvedValueOnce(throttled("0"))
      .mockResolvedValueOnce(mockResponse(200, { id: "req-1" }));

    await expect(apiClient.get("/requirements/1")).resolves.toEqual({ id: "req-1" });

    // Two throttled answers were replayed and then it worked — the user's page
    // is fine, so the user is told nothing.
    expect(fetchSpy).toHaveBeenCalledTimes(3);
    expect(received).toHaveLength(0);
  });

  it("reports once per logical call, not once per process", async () => {
    vi.spyOn(globalThis, "fetch").mockImplementation(async () => throttled("0"));

    await expect(apiClient.get("/theme-palettes/")).rejects.toMatchObject({ status: 429 });
    await expect(apiClient.get("/milestones/")).rejects.toMatchObject({ status: 429 });

    expect(received).toEqual([
      { retryAfterMs: 0, url: "/theme-palettes/" },
      { retryAfterMs: 0, url: "/milestones/" },
    ]);
  });

  it("reports Retry-After as null when the server sent no usable header", async () => {
    vi.useFakeTimers();
    try {
      // No header → the client falls back to 250 ms + 500 ms of its own backoff.
      let calls = 0;
      vi.spyOn(globalThis, "fetch").mockImplementation(async () => {
        calls += 1;
        return throttled();
      });

      const pending = apiClient.get("/banner/");
      const assertion = expect(pending).rejects.toMatchObject({ status: 429 });
      await vi.advanceTimersByTimeAsync(1_000);
      await assertion;

      expect(calls).toBe(3);
      expect(received).toEqual([{ retryAfterMs: null, url: "/banner/" }]);
    } finally {
      vi.useRealTimers();
    }
  });
});

describe("parseRetryAfterMs (#2169)", () => {
  it("parses delta-seconds", () => {
    expect(parseRetryAfterMs("0")).toBe(0);
    expect(parseRetryAfterMs("2")).toBe(2000);
    expect(parseRetryAfterMs(" 1 ")).toBe(1000);
  });

  it("parses an HTTP-date relative to now", () => {
    const inTwoSeconds = new Date(Date.now() + 2000).toUTCString();
    const parsed = parseRetryAfterMs(inTwoSeconds);
    expect(parsed).not.toBeNull();
    expect(parsed as number).toBeGreaterThan(0);
    expect(parsed as number).toBeLessThanOrEqual(2000);
  });

  it("returns null for a missing or unparseable value (caller uses its own backoff)", () => {
    expect(parseRetryAfterMs(null)).toBeNull();
    expect(parseRetryAfterMs(undefined)).toBeNull();
    expect(parseRetryAfterMs("")).toBeNull();
    expect(parseRetryAfterMs("soon")).toBeNull();
  });
});
