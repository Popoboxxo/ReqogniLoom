/**
 * ARCH-L1-001 ReactFrontend — AuthContext httpOnly-cookie session tests (REQ-052).
 *
 * leaf_id: COMP-RF-001 (AuthGate / session restore)
 * req_id:  REQ-052 (Auth-Token XSS-fix — httpOnly cookie + /auth/me/ bootstrap)
 *
 * Verifies the XSS-hardened auth lifecycle:
 * - mount restores the session via GET /auth/me/ (200 → authenticated,
 *   401 → anonymous) and exposes a "restoring" loading state in between,
 * - the access token is NEVER written to sessionStorage,
 * - the API client sends credentials + X-CSRFToken on unsafe methods.
 */

import { describe, it, expect, beforeEach, afterEach, vi } from "vitest";
import { act, fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter, Route, Routes, useLocation } from "react-router-dom";
import {
  AuthProvider,
  RESTORE_SESSION_TIMEOUT_MS,
  RESTORE_SLOW_HINT_MS,
  useAuth,
  type AuthState,
  type RestoreState,
} from "../context/AuthContext";
import { apiClient, advanceAuthSessionGeneration } from "../api/client";
import { LoginPage } from "../components/NavigationShell/LoginPage";
// Initialises the real i18n instance for the LoginPage integration below.
import "../i18n/index";

function deferred<T>(): { promise: Promise<T>; resolve: (value: T) => void } {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((resolver) => {
    resolve = resolver;
  });
  return { promise, resolve };
}

/** Minimal Response stub for the fetch mocks below. */
function response(body: unknown, status = 200): Response {
  return {
    ok: status >= 200 && status < 300,
    status,
    json: async () => body,
  } as Response;
}

type PathHandler = (init?: RequestInit) => Promise<Response> | Response;

interface PathFetchMock {
  fetchMock: ReturnType<typeof vi.fn>;
  /** Number of requests that hit `path`. */
  calls: (path: string) => number;
  /** The signals passed on each request to `path` (index = call order). */
  signals: (path: string) => (AbortSignal | undefined)[];
}

/**
 * Route fetch by URL path, with per-path call counters and captured signals
 * (issue #2345 test matrix). Unconfigured paths answer 401, like an expired
 * session cookie. The longest configured key wins, so "/auth/login/mfa/"
 * is not swallowed by "/auth/login/".
 */
function mockFetchByPath(handlers: Record<string, PathHandler> = {}): PathFetchMock {
  const counts: Record<string, number> = {};
  const signals: Record<string, (AbortSignal | undefined)[]> = {};
  const fetchMock = vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    const path =
      Object.keys(handlers)
        .sort((a, b) => b.length - a.length)
        .find((candidate) => url.includes(candidate)) ?? new URL(url, "http://localhost").pathname;
    counts[path] = (counts[path] ?? 0) + 1;
    (signals[path] ??= []).push(init?.signal ?? undefined);
    const handler = handlers[path];
    return Promise.resolve(handler ? handler(init) : response({}, 401));
  });
  vi.stubGlobal("fetch", fetchMock as unknown as typeof fetch);
  return {
    fetchMock,
    calls: (path) => counts[path] ?? 0,
    signals: (path) => signals[path] ?? [],
  };
}

const MOCK_USER = {
  id: "u-1",
  username: "tester",
  email: "t@x.test",
  first_name: "Ada",
  last_name: "Lovelace",
  is_active: true,
  tenant_id: "t-1",
  roles: ["admin"],
};

function StatusProbe(): JSX.Element {
  const { status, isAuthenticated, user } = useAuth();
  return (
    <div>
      <span data-testid="status">{status}</span>
      <span data-testid="is-auth">{String(isAuthenticated)}</span>
      <span data-testid="username">{user?.username ?? ""}</span>
    </div>
  );
}

function renderProbe(): void {
  render(
    <AuthProvider>
      <StatusProbe />
    </AuthProvider>
  );
}

describe("AuthContext session restore (REQ-052)", () => {
  afterEach(() => {
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
  });

  it("renders a restoring state, then authenticated on /auth/me/ 200", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(
        async () =>
          ({
            ok: true,
            status: 200,
            json: async () => ({ user: MOCK_USER, tenant_id: "t-1", roles: ["admin"] }),
          }) as unknown as Response
      )
    );

    renderProbe();

    // Loading state is shown before /auth/me/ resolves.
    expect(screen.getByTestId("status").textContent).toBe("restoring");

    expect(await screen.findByText("tester")).toBeInTheDocument();
    expect(screen.getByTestId("status").textContent).toBe("authenticated");
    expect(screen.getByTestId("is-auth").textContent).toBe("true");
  });

  it("resolves to anonymous on /auth/me/ 401", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => ({ ok: false, status: 401, json: async () => ({}) }) as unknown as Response)
    );

    renderProbe();

    await vi.waitFor(() => expect(screen.getByTestId("status").textContent).toBe("anonymous"));
    expect(screen.getByTestId("is-auth").textContent).toBe("false");
  });

  it("never writes the access token to sessionStorage on login", async () => {
    const setItemSpy = vi.spyOn(Storage.prototype, "setItem");
    let loginOptions: RequestInit | undefined;
    const fetchSpy = vi.fn(async (url: string, options?: RequestInit) => {
      if (url.endsWith("/auth/login/")) loginOptions = options;
      if (url.endsWith("/auth/me/")) {
        return { ok: false, status: 401, json: async () => ({}) } as Response;
      }
      // /auth/login/
      return {
        ok: true,
        status: 200,
        json: async () => ({
          token: "secret-jwt",
          user: MOCK_USER,
          tenant_id: "t-1",
          roles: ["admin"],
        }),
      } as Response;
    });
    vi.stubGlobal("fetch", fetchSpy as unknown as typeof fetch);

    let loginFn: AuthState["login"] | null = null;
    function LoginCapture(): JSX.Element {
      loginFn = useAuth().login;
      return <StatusProbe />;
    }
    render(
      <AuthProvider>
        <LoginCapture />
      </AuthProvider>
    );

    await vi.waitFor(() => expect(loginFn).not.toBeNull());
    await loginFn!({ username: "tester", password: "pw" });

    // No sessionStorage write may contain the token key or its value.
    const tokenWrites = setItemSpy.mock.calls.filter(
      ([key, value]) => key === "reqflow_token" || String(value).includes("secret-jwt")
    );
    expect(tokenWrites).toEqual([]);

    // The credential travels as an httpOnly cookie, not through JS state.
    expect(loginOptions?.credentials).toBe("same-origin");
  });

  it("authenticates when the login response body carries no token (#696)", async () => {
    // Post-deprecation shape: the httpOnly cookie carries the credential and
    // the body has no `token` field at all. The SPA must still log in.
    vi.stubGlobal(
      "fetch",
      vi.fn((url: string) => {
        if (url.endsWith("/auth/me/")) {
          // Never settles: the mount-time session restore must not race the
          // login assertion (it would otherwise resolve to anonymous).
          return new Promise<Response>(() => undefined);
        }
        return Promise.resolve({
          ok: true,
          status: 200,
          json: async () => ({
            user: MOCK_USER,
            tenant_id: "t-1",
            roles: ["admin"],
            is_tenant_admin: true,
          }),
        } as Response);
      }) as unknown as typeof fetch
    );

    let loginFn: AuthState["login"] | null = null;
    function LoginCapture(): JSX.Element {
      loginFn = useAuth().login;
      return <StatusProbe />;
    }
    render(
      <AuthProvider>
        <LoginCapture />
      </AuthProvider>
    );

    await vi.waitFor(() => expect(loginFn).not.toBeNull());
    await expect(loginFn!({ username: "tester", password: "pw" })).resolves.toEqual({
      kind: "authenticated",
    });

    await vi.waitFor(() => {
      expect(screen.getByTestId("status").textContent).toBe("authenticated");
    });
    expect(screen.getByTestId("username").textContent).toBe("tester");
  });

  it("returns the MFA challenge outcome without authenticating", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn((url: string) => {
        if (url.endsWith("/auth/me/")) {
          return Promise.resolve({ ok: false, status: 401, json: async () => ({}) } as Response);
        }
        return Promise.resolve({
          ok: true,
          status: 200,
          json: async () => ({
            mfa_required: true,
            mfa_challenge: "signed-challenge",
            methods: ["totp", "recovery_code"],
          }),
        } as Response);
      }) as unknown as typeof fetch
    );

    let loginFn: AuthState["login"] | null = null;
    function LoginCapture(): JSX.Element {
      loginFn = useAuth().login;
      return <StatusProbe />;
    }
    render(
      <AuthProvider>
        <LoginCapture />
      </AuthProvider>
    );

    await vi.waitFor(() => expect(loginFn).not.toBeNull());
    await vi.waitFor(() => {
      expect(screen.getByTestId("status").textContent).toBe("anonymous");
    });
    await expect(loginFn!({ username: "tester", password: "pw" })).resolves.toEqual({
      kind: "mfa",
      challenge: "signed-challenge",
      methods: ["totp", "recovery_code"],
    });
    expect(screen.getByTestId("status").textContent).toBe("anonymous");
    expect(screen.getByTestId("username").textContent).toBe("");
  });

  it("rejects a login superseded by logout without applying the identity", async () => {
    // AuthContext.tsx: a login response whose session generation was
    // invalidated while it was in flight must never be applied. The new
    // contract surfaces that as a rejected promise instead of a silent
    // `return` that callers cannot distinguish from success.
    const login = deferred<Response>();
    const fetchMock = vi.fn((url: string) => {
      if (url.endsWith("/auth/me/")) {
        return Promise.resolve({ ok: false, status: 401, json: async () => ({}) } as Response);
      }
      if (url.endsWith("/auth/login/")) return login.promise;
      if (url.endsWith("/auth/logout/")) {
        return Promise.resolve({ ok: true, status: 200, json: async () => ({}) } as Response);
      }
      return Promise.resolve({ ok: true, status: 200, json: async () => ({}) } as Response);
    });
    vi.stubGlobal("fetch", fetchMock as unknown as typeof fetch);

    let captured: AuthState | null = null;
    function Capture(): JSX.Element {
      captured = useAuth();
      return <StatusProbe />;
    }
    render(
      <AuthProvider>
        <Capture />
      </AuthProvider>
    );

    await vi.waitFor(() => expect(screen.getByTestId("status").textContent).toBe("anonymous"));

    const pendingLogin = captured!.login({ username: "tester", password: "pw" });
    await vi.waitFor(() =>
      expect(fetchMock.mock.calls.some(([url]) => String(url).endsWith("/auth/login/"))).toBe(true)
    );
    captured!.logout();
    login.resolve({
      ok: true,
      status: 200,
      json: async () => ({ user: MOCK_USER, tenant_id: "t-1", roles: ["admin"] }),
    } as Response);

    await expect(pendingLogin).rejects.toThrow("Login request superseded");
    expect(screen.getByTestId("status").textContent).toBe("anonymous");
    expect(screen.getByTestId("username").textContent).toBe("");
  });
});

describe("apiClient CSRF + credentials (REQ-052)", () => {
  beforeEach(() => {
    document.cookie = "csrftoken=csrf-abc";
  });

  afterEach(() => {
    vi.restoreAllMocks();
    document.cookie = "csrftoken=; expires=Thu, 01 Jan 1970 00:00:00 GMT";
  });

  it("sends credentials and X-CSRFToken on POST", async () => {
    const fetchSpy = vi
      .spyOn(globalThis, "fetch")
      .mockResolvedValue({ ok: true, status: 200, json: async () => ({}) } as Response);

    await apiClient.post("/things/", { a: 1 });

    const [, options] = fetchSpy.mock.calls[0] as [string, RequestInit];
    expect(options.credentials).toBe("same-origin");
    expect((options.headers as Record<string, string>)["X-CSRFToken"]).toBe("csrf-abc");
  });

  it("does not send X-CSRFToken on GET", async () => {
    const fetchSpy = vi
      .spyOn(globalThis, "fetch")
      .mockResolvedValue({ ok: true, status: 200, json: async () => ({}) } as Response);

    await apiClient.get("/things/");

    const [, options] = fetchSpy.mock.calls[0] as [string, RequestInit];
    expect(options.credentials).toBe("same-origin");
    expect((options.headers as Record<string, string>)["X-CSRFToken"]).toBeUndefined();
  });
});

// ---------------------------------------------------------------------------
// Session restore deadline + failure state (issue #2345)
// ---------------------------------------------------------------------------

let capturedRestore: RestoreState | null = null;

function RestoreProbe(): JSX.Element {
  const { status, isAuthenticated, user, restore } = useAuth();
  capturedRestore = restore;
  return (
    <div>
      <span data-testid="status">{status}</span>
      <span data-testid="is-auth">{String(isAuthenticated)}</span>
      <span data-testid="username">{user?.username ?? ""}</span>
      <span data-testid="restore-phase">{restore.phase}</span>
      <span data-testid="restore-failure">{restore.failure ?? "none"}</span>
    </div>
  );
}

function renderRestoreProbe(): void {
  render(
    <AuthProvider>
      <RestoreProbe />
    </AuthProvider>
  );
}

function restoreSnapshot(): { phase: string; failure: string } {
  return {
    phase: screen.getByTestId("restore-phase").textContent ?? "",
    failure: screen.getByTestId("restore-failure").textContent ?? "",
  };
}

function retryRestore(): void {
  if (!capturedRestore) throw new Error("retry not captured");
  capturedRestore.retry();
}

describe("AuthContext session restore deadline (#2345)", () => {
  beforeEach(() => {
    vi.useFakeTimers();
    // A hanging silent refresh from an earlier test must not leak in.
    advanceAuthSessionGeneration();
    capturedRestore = null;
  });

  afterEach(() => {
    advanceAuthSessionGeneration();
    vi.useRealTimers();
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
  });

  /** Drain pending microtasks without moving the fake clock. */
  async function flush(): Promise<void> {
    await act(async () => {
      await vi.advanceTimersByTimeAsync(0);
    });
  }

  async function advance(ms: number): Promise<void> {
    await act(async () => {
      await vi.advanceTimersByTimeAsync(ms);
    });
  }

  it("T1: /auth/me/ 200 restores the session and the restore state is idle", async () => {
    mockFetchByPath({
      "/auth/me/": () => response({ user: MOCK_USER, tenant_id: "t-1", roles: ["admin"] }),
    });

    renderRestoreProbe();
    await flush();

    expect(screen.getByTestId("status").textContent).toBe("authenticated");
    expect(screen.getByTestId("username").textContent).toBe("tester");
    expect(restoreSnapshot()).toEqual({ phase: "idle", failure: "none" });
  });

  it("T2: 401 + failed refresh is the normal anonymous path with exactly one refresh", async () => {
    const mock = mockFetchByPath({
      "/auth/me/": () => response({}, 401),
      "/auth/refresh/": () => response({}, 401),
    });

    renderRestoreProbe();
    await flush();

    expect(screen.getByTestId("status").textContent).toBe("anonymous");
    // No error state: 401 is "not logged in", not an outage.
    expect(restoreSnapshot()).toEqual({ phase: "idle", failure: "none" });
    expect(mock.calls("/auth/refresh/")).toBe(1);
  });

  it("T3: a 5xx on /auth/me/ is a server failure, never 'not logged in'", async () => {
    const mock = mockFetchByPath({
      "/auth/me/": () => response({}, 500),
    });

    renderRestoreProbe();
    await flush();

    expect(screen.getByTestId("status").textContent).toBe("anonymous");
    expect(restoreSnapshot()).toEqual({ phase: "failed", failure: "server" });
    // A 5xx must not trigger the silent-refresh machinery.
    expect(mock.calls("/auth/refresh/")).toBe(0);
  });

  it("T3b: a 429 on /auth/me/ is a retryable throttle, never a logout (#2597)", async () => {
    let meCalls = 0;
    mockFetchByPath({
      "/auth/me/": () => {
        meCalls += 1;
        // The original call plus the client's two bounded 429 retries are
        // throttled; afterwards the limit is over and the SAME still-valid
        // session cookie answers.
        return meCalls <= 3
          ? response({}, 429)
          : response({ user: MOCK_USER, tenant_id: "t-1", roles: ["admin"] });
      },
    });

    renderRestoreProbe();
    await flush();
    // The client backs off 250 ms + 500 ms before it gives up and lets the
    // restore classify the final 429.
    await advance(750);

    // Not "not logged in": no anonymous verdict is recorded and the current
    // (here still undecided) auth state is kept for a retry.
    expect(restoreSnapshot()).toEqual({ phase: "failed", failure: "rate_limited" });
    expect(screen.getByTestId("status").textContent).toBe("restoring");
    expect(screen.getByTestId("username").textContent).toBe("");

    act(() => {
      retryRestore();
    });
    await flush();

    // The session was never invalid: the retry authenticates without a login.
    expect(screen.getByTestId("status").textContent).toBe("authenticated");
    expect(screen.getByTestId("username").textContent).toBe("tester");
    expect(restoreSnapshot()).toEqual({ phase: "idle", failure: "none" });
  });

  it("T4: a hanging /auth/me/ fails after 8 s with a network failure and an aborted fetch", async () => {
    const mock = mockFetchByPath({
      "/auth/me/": () => new Promise<Response>(() => undefined),
    });

    renderRestoreProbe();
    await flush();
    expect(screen.getByTestId("status").textContent).toBe("restoring");

    await advance(RESTORE_SESSION_TIMEOUT_MS);

    expect(screen.getByTestId("status").textContent).toBe("anonymous");
    expect(restoreSnapshot()).toEqual({ phase: "failed", failure: "network" });
    expect(mock.signals("/auth/me/")[0]?.aborted).toBe(true);
  });

  it("T4b: 401 + hanging refresh still fails after 8 s (F1 regression)", async () => {
    const mock = mockFetchByPath({
      "/auth/me/": () => response({}, 401),
      "/auth/refresh/": () => new Promise<Response>(() => undefined),
    });

    renderRestoreProbe();
    await flush();
    expect(mock.calls("/auth/refresh/")).toBe(1);

    await advance(RESTORE_SESSION_TIMEOUT_MS);

    // The hanging refresh must not keep the restore state pending forever.
    expect(restoreSnapshot()).toEqual({ phase: "failed", failure: "network" });
  });

  it("T4c: 401 + 5xx refresh resolves anonymous (documented limitation R2)", async () => {
    mockFetchByPath({
      "/auth/me/": () => response({}, 401),
      "/auth/refresh/": () => response({}, 500),
    });

    renderRestoreProbe();
    await flush();

    // doRefresh collapses a 5xx to a failed refresh, apiFetch normalises it to
    // a 401: the login path is the safe exit and there is no crash.
    expect(screen.getByTestId("status").textContent).toBe("anonymous");
    expect(restoreSnapshot()).toEqual({ phase: "idle", failure: "none" });
  });

  it("T4d: a 200 arriving after the deadline is discarded until retry", async () => {
    const late = deferred<Response>();
    let meCalls = 0;
    mockFetchByPath({
      "/auth/me/": () => {
        meCalls += 1;
        return meCalls === 1
          ? late.promise
          : response({ user: MOCK_USER, tenant_id: "t-1", roles: ["admin"] });
      },
    });

    renderRestoreProbe();
    await flush();
    await advance(RESTORE_SESSION_TIMEOUT_MS);
    expect(restoreSnapshot()).toEqual({ phase: "failed", failure: "network" });

    // The probe settles late: the cancelled/generation guard must drop it.
    await act(async () => {
      late.resolve(response({ user: MOCK_USER, tenant_id: "t-1", roles: ["admin"] }));
      await vi.advanceTimersByTimeAsync(0);
    });
    expect(screen.getByTestId("status").textContent).toBe("anonymous");
    expect(restoreSnapshot()).toEqual({ phase: "failed", failure: "network" });

    // Only an explicit retry starts a new probe and may authenticate.
    act(() => {
      retryRestore();
    });
    await flush();
    expect(screen.getByTestId("status").textContent).toBe("authenticated");
    expect(restoreSnapshot()).toEqual({ phase: "idle", failure: "none" });
  });

  it("T5: 5 s without an answer flips to the slow hint but keeps restoring", async () => {
    mockFetchByPath({
      "/auth/me/": () => new Promise<Response>(() => undefined),
    });

    renderRestoreProbe();
    await flush();
    await advance(RESTORE_SLOW_HINT_MS);

    expect(screen.getByTestId("status").textContent).toBe("restoring");
    expect(restoreSnapshot()).toEqual({ phase: "slow", failure: "none" });
  });

  it("T6: retry aborts the old probe and a fresh 200 authenticates", async () => {
    let meCalls = 0;
    const mock = mockFetchByPath({
      "/auth/me/": () => {
        meCalls += 1;
        return meCalls === 1
          ? new Promise<Response>(() => undefined)
          : response({ user: MOCK_USER, tenant_id: "t-1", roles: ["admin"] });
      },
    });

    renderRestoreProbe();
    await flush();
    await advance(RESTORE_SESSION_TIMEOUT_MS);
    expect(restoreSnapshot()).toEqual({ phase: "failed", failure: "network" });
    const firstSignal = mock.signals("/auth/me/")[0];

    act(() => {
      retryRestore();
    });
    await flush();

    expect(firstSignal?.aborted).toBe(true);
    expect(mock.calls("/auth/me/")).toBe(2);
    expect(screen.getByTestId("status").textContent).toBe("authenticated");
    expect(restoreSnapshot()).toEqual({ phase: "idle", failure: "none" });
  });

  it("T6b: retry joins the hanging refresh and only restarts the 8 s state window", async () => {
    const mock = mockFetchByPath({
      "/auth/me/": () => response({}, 401),
      "/auth/refresh/": () => new Promise<Response>(() => undefined),
    });

    renderRestoreProbe();
    await flush();
    expect(mock.calls("/auth/refresh/")).toBe(1);
    await advance(RESTORE_SESSION_TIMEOUT_MS);
    expect(restoreSnapshot()).toEqual({ phase: "failed", failure: "network" });

    act(() => {
      retryRestore();
    });
    await flush();
    // Single-flight: the retry joins the still-hanging refresh.
    expect(mock.calls("/auth/refresh/")).toBe(1);

    // A full new window, not the remainder of the first one.
    await advance(RESTORE_SLOW_HINT_MS);
    expect(restoreSnapshot().phase).toBe("slow");
    await advance(RESTORE_SESSION_TIMEOUT_MS - RESTORE_SLOW_HINT_MS - 1);
    expect(restoreSnapshot().phase).toBe("slow");
    await advance(1);
    expect(restoreSnapshot()).toEqual({ phase: "failed", failure: "network" });
    expect(mock.calls("/auth/refresh/")).toBe(1);
  });
});

// ---------------------------------------------------------------------------
// Login redirect resumes the full state.from (#2142, T8)
// ---------------------------------------------------------------------------

function LocationProbe(): JSX.Element {
  const location = useLocation();
  return (
    <div data-testid="location-probe">
      {location.pathname}
      {location.search}
      {location.hash}
    </div>
  );
}

function renderLoginAt(from: { pathname: string; search: string; hash: string }): void {
  render(
    <MemoryRouter initialEntries={[{ pathname: "/login", state: { from } }]}>
      <AuthProvider>
        <Routes>
          <Route path="/login" element={<LoginPage />} />
          <Route path="*" element={<LocationProbe />} />
        </Routes>
      </AuthProvider>
    </MemoryRouter>
  );
}

describe("login redirect resumes state.from (#2142)", () => {
  afterEach(() => {
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
  });

  /** Auth probe 401 (anonymous), public endpoints quiet, login routed by caller. */
  function mockLoginFlow(loginHandler: PathHandler): PathFetchMock {
    return mockFetchByPath({
      "/auth/me/": () => response({}, 401),
      "/auth/login/mfa/": () => response({ user: MOCK_USER, tenant_id: "t-1", roles: ["admin"] }),
      "/auth/login/": loginHandler,
      "/version/": () => response({ app_version: "1.0.0", commit_short: "abc1234" }),
      "/public/banners/login/": () => response(undefined, 204),
    });
  }

  it("T8: resumes the full state.from after a password login", async () => {
    mockLoginFlow(() => response({ user: MOCK_USER, tenant_id: "t-1", roles: ["admin"] }));
    renderLoginAt({ pathname: "/requirements/x", search: "?tab=1", hash: "#c" });

    fireEvent.change(screen.getByTestId("login-username-input"), { target: { value: "u" } });
    fireEvent.change(screen.getByTestId("login-password-input"), { target: { value: "p" } });
    fireEvent.click(screen.getByTestId("login-submit-button"));

    expect(await screen.findByTestId("location-probe")).toHaveTextContent(
      "/requirements/x?tab=1#c"
    );
  });

  it("T8: resumes the full state.from after an MFA login", async () => {
    mockLoginFlow(() => response({ mfa_required: true, mfa_challenge: "chal", methods: ["totp"] }));
    renderLoginAt({ pathname: "/needs/x", search: "?q=1", hash: "#h" });

    fireEvent.change(screen.getByTestId("login-username-input"), { target: { value: "u" } });
    fireEvent.change(screen.getByTestId("login-password-input"), { target: { value: "p" } });
    fireEvent.click(screen.getByTestId("login-submit-button"));

    fireEvent.change(await screen.findByTestId("login-mfa-code-input"), {
      target: { value: "123456" },
    });
    fireEvent.click(screen.getByTestId("login-mfa-submit"));

    expect(await screen.findByTestId("location-probe")).toHaveTextContent("/needs/x?q=1#h");
  });
});
