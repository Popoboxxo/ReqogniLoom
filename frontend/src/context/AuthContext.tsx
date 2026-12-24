/**
 * ARCH-L1-001 ReactFrontend — Authentication Context.
 *
 * leaf_id: COMP-RF-001 (NavigationShell / AuthGate / TokenManager)
 * req_id:  REQ-L2-RF-010 (auth), REQ-L3-RF001-001, REQ-052 (httpOnly-cookie XSS-fix)
 *
 * The access token lives in an httpOnly cookie the browser attaches
 * automatically (REQ-052) — it is never stored in sessionStorage/JS, closing
 * the XSS token-theft vector. Consequently:
 * - On mount the session is restored by calling GET /auth/me/ (not storage).
 *   A "restoring" status prevents a login-flash on reload.
 * - On login the server sets the cookie; the body token is ignored — the field
 *   is deprecated server-side (#696) and not declared in `LoginResponse`, so
 *   the SPA cannot depend on it.
 * - On logout the server clears the cookie via POST /auth/logout/.
 * - On 401/403 the API client clears state and the caller redirects to /login.
 */

import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from "react";
import {
  advanceAuthSessionGeneration,
  apiClient,
  resetUnauthorizedGuard,
  setUnauthorizedHandler,
} from "../api/client";
import { ApiRequestError } from "../api/errors";
import { mfaApi } from "../api/mfa";
import { purgePwaCaches } from "../pwa/register";
const AUTH_TRANSITION_TIMEOUT_MS = 30_000;

/**
 * Issue #2345: the mount-time session restore (`GET /auth/me/`) gets its own
 * deadline instead of inheriting the API client's generic 30 s request
 * timeout. A hanging proxy or an unanswered backend used to leave the
 * "restoring" first paint up for up to 30 s with no error state and no way out.
 */
export const RESTORE_SESSION_TIMEOUT_MS = 8_000;

/**
 * After this long a still-running restore is announced as *slow* (with
 * retry/login actions) while it keeps running until the deadline above.
 */
export const RESTORE_SLOW_HINT_MS = 5_000;

/**
 * Why a login attempt failed, so the form can name the actual cause instead of
 * telling every user "invalid credentials" (a 502 proxy outage, a 429 lockout
 * and a wrong password all looked identical before — usability review H1).
 */
export type LoginFailureKind = "invalid" | "rate_limited" | "server" | "network";

export class LoginRequestError extends Error {
  constructor(
    readonly kind: LoginFailureKind,
    readonly status?: number
  ) {
    super(kind);
    this.name = "LoginRequestError";
  }
}

// ---------------------------------------------------------------------------
// Types
// ---------------------------------------------------------------------------

export interface AuthUser {
  id: string;
  username: string;
  email: string;
  first_name: string;
  last_name: string;
  is_active: boolean;
  tenant_id: string | null;
  roles: string[];
}

/** Editable subset of the user profile (REQ-006). */
export interface ProfileUpdate {
  first_name: string;
  last_name: string;
}

export interface LoginCredentials {
  username: string;
  password: string;
}

/**
 * Outcome of the password step (Plan E / WP E3.8, #1308).
 *
 * Under a second-factor policy the server does NOT issue a session on the
 * password alone. `login()` therefore reports what the caller must do next:
 * - `authenticated` — the session cookie is set, navigate on.
 * - `mfa`            — present `challenge` plus a TOTP/recovery code.
 * - `enroll`         — the account must enroll a device first.
 */
export type LoginOutcome =
  | { kind: "authenticated" }
  | { kind: "mfa"; challenge: string; methods: string[] }
  | { kind: "enroll"; challenge: string };

/** Exactly one second factor for `completeMfaLogin`. */
export type MfaFactor = { code: string } | { recoveryCode: string };

/**
 * Shape returned by POST /api/v1/auth/login/ — identity only.
 *
 * The backend additionally returns a `token` field for API/CI tooling. That
 * field is DEPRECATED (#696), can be switched off server-side with
 * `AUTH_LOGIN_INCLUDE_BODY_TOKEN=False`, and is deliberately NOT declared here
 * so TypeScript rejects any attempt to read or persist it — storing it in JS
 * would re-open the XSS token-theft vector REQ-052 closed. The SPA
 * authenticates through the httpOnly cookie the login response sets.
 */
export interface LoginResponse {
  user: AuthUser;
  tenant_id: string;
  roles: string[];
  is_tenant_admin: boolean;
}

/**
 * Session restore lifecycle:
 * - "restoring"     — GET /auth/me/ in flight; AuthGate must not redirect yet.
 * - "authenticated" — a valid session cookie resolved to a user.
 * - "anonymous"     — no/invalid session.
 */
export type AuthStatus = "restoring" | "authenticated" | "anonymous";

/**
 * Lifecycle of the session restore itself (issue #2345), independent of
 * {@link AuthStatus}:
 * - "pending" — the probe is running under its deadline.
 * - "slow"    — 5 s elapsed without an answer; the UI may offer actions.
 * - "failed"  — the deadline expired, the server answered 5xx/transport
 *               failure, or it throttled the probe with 429. The status is
 *               then "anonymous" for the first two, but this is *not* the
 *               same as "not logged in": the UI must not silently redirect
 *               to /login. A throttle keeps the status untouched (see
 *               {@link RestoreFailure}) because it is no verdict about the
 *               session at all.
 * - "idle"    — the probe settled (success, 401/403 or retry reset).
 */
export type RestorePhase = "pending" | "slow" | "failed" | "idle";

/**
 * Why the restore failed: HTTP 5xx (`server`), deadline/transport (`network`)
 * or HTTP 429 (`rate_limited`).
 *
 * `rate_limited` is deliberately its own kind (issue #2597): the server
 * refused to answer for now, which says nothing about whether the session
 * cookie is valid. Folding it into the generic 4xx branch made the app drop
 * to the login page after a throttle burst (a fake logout) even though the
 * session was still valid and worked again a minute later.
 */
export type RestoreFailure = "server" | "network" | "rate_limited";

export interface RestoreState {
  phase: RestorePhase;
  failure: RestoreFailure | null;
  /** Re-runs the restore with a fresh deadline; aborts the previous probe. */
  retry: () => void;
}

/** The state half of {@link RestoreState}; `retry` is a stable callback. */
type RestoreProgress = Omit<RestoreState, "retry">;

/** Rejection of the restore deadline race (issue #2345). */
class RestoreDeadlineError extends Error {
  constructor() {
    super(`Session restore did not settle within ${RESTORE_SESSION_TIMEOUT_MS}ms`);
    this.name = "RestoreDeadlineError";
  }
}

/**
 * Transport-level restore failure: the deadline abort or a fetch rejection
 * (offline, DNS, proxy down). Deliberately NOT an `ApiRequestError` — a 401 is
 * the normal anonymous path and a 5xx is classified separately.
 */
function isRestoreTransportFailure(error: unknown): boolean {
  if (error instanceof RestoreDeadlineError) return true;
  if (error instanceof TypeError) return true;
  return (
    typeof error === "object" &&
    error !== null &&
    (error as { name?: unknown }).name === "AbortError"
  );
}

/** Shape returned by GET /auth/me/ and POST /auth/login/. */
interface IdentityPayload {
  user: AuthUser;
  tenant_id: string | null;
  roles: string[];
  /**
   * Multi-user management design spec: whether the caller holds an active
   * tenant-admin role (`TenantRole`) — a tenant-wide concept distinct from
   * the workspace-scoped `roles` above. Optional/defaulted for backward
   * compatibility with any caller/mock that predates this field.
   */
  is_tenant_admin?: boolean;
}

export interface AuthState {
  isAuthenticated: boolean;
  status: AuthStatus;
  user: AuthUser | null;
  tenantId: string | null;
  roles: string[];
  /** Whether the caller holds an active tenant-admin role (`TenantRole`) —
   * gates the tenant-admin-only User Management surface. UX-only: real
   * enforcement lives server-side (`UserViewSet` / MCP `users` tool group). */
  isTenantAdmin: boolean;
  /**
   * Session-restore state (issue #2345): slow hint, failure classification
   * and retry. `status` stays the three-valued {@link AuthStatus}; this object
   * adds the "why" without conflating a 5xx/timeout with "not logged in".
   */
  restore: RestoreState;
  /** POST /api/v1/auth/login/ — resolves with the next step on success */
  login: (credentials: LoginCredentials) => Promise<LoginOutcome>;
  /** POST /api/v1/auth/login/mfa/ — finish the two-step login (#1308) */
  completeMfaLogin: (challenge: string, factor: MfaFactor) => Promise<void>;
  /** PATCH /api/v1/auth/me/ — update editable profile fields (REQ-006) */
  updateProfile: (update: ProfileUpdate) => Promise<void>;
  /**
   * POST /api/v1/auth/password/change/ — self-service password change
   * (GitHub #1739). Rejects with an ``ApiError`` whose ``error.code`` is
   * ``INVALID_CURRENT_PASSWORD`` or ``PASSWORD_POLICY_VIOLATION``; the calling
   * session stays valid while every other session is revoked server-side.
   */
  changePassword: (currentPassword: string, newPassword: string) => Promise<void>;
  logout: () => void;
}

// ---------------------------------------------------------------------------
// Context
// ---------------------------------------------------------------------------

// Exported (not just via the `useAuth` hook) so ThemeContext can read it
// with `useContext` directly and tolerate being rendered without an
// AuthProvider ancestor (existing unit tests render `<ThemeProvider>`
// standalone) — see ThemeContext.tsx for why that fallback is safe.
export const AuthContext = createContext<AuthState | null>(null);

export function AuthProvider({
  children,
  onUnauthorized,
}: {
  children: ReactNode;
  onUnauthorized?: () => void;
}): JSX.Element {
  const [status, setStatus] = useState<AuthStatus>("restoring");
  const [user, setUser] = useState<AuthUser | null>(null);
  const [tenantId, setTenantId] = useState<string | null>(null);
  const [roles, setRoles] = useState<string[]>([]);
  const [isTenantAdmin, setIsTenantAdmin] = useState<boolean>(false);
  // Issue #2345: the restore's own state (slow/failed/idle) plus the attempt
  // counter that re-runs its effect on retry.
  const [restoreProgress, setRestoreProgress] = useState<RestoreProgress>({
    phase: "pending",
    failure: null,
  });
  const [restoreAttempt, setRestoreAttempt] = useState(0);
  const authGeneration = useRef(0);
  const cookieTransitionInFlight = useRef(0);
  const cookieTransitionTail = useRef<Promise<void>>(Promise.resolve());
  const loginAbortController = useRef<AbortController | null>(null);

  const clearAuth = useCallback(() => {
    setUser(null);
    setTenantId(null);
    setRoles([]);
    setIsTenantAdmin(false);
    setStatus("anonymous");
    // Idempotent on purpose: a login/401 chain may clear an already-idle
    // restore, and an identical state object makes React bail out.
    setRestoreProgress((current) =>
      current.phase === "idle" && current.failure === null
        ? current
        : { phase: "idle", failure: null }
    );
  }, []);

  const invalidateAuth = useCallback(() => {
    authGeneration.current += 1;
    clearAuth();
  }, [clearAuth]);

  const enqueueCookieTransition = useCallback(<T,>(operation: () => Promise<T>): Promise<T> => {
    const transition = cookieTransitionTail.current.then(async () => {
      cookieTransitionInFlight.current += 1;
      try {
        return await operation();
      } finally {
        cookieTransitionInFlight.current = Math.max(0, cookieTransitionInFlight.current - 1);
      }
    });
    cookieTransitionTail.current = transition.then(
      () => undefined,
      () => undefined
    );
    return transition;
  }, []);

  const applyIdentity = useCallback((data: IdentityPayload, generation: number) => {
    if (generation !== authGeneration.current) return;
    advanceAuthSessionGeneration();
    setUser(data.user);
    setTenantId(data.tenant_id ?? null);
    setRoles(data.roles ?? []);
    setIsTenantAdmin(data.is_tenant_admin ?? false);
    setStatus("authenticated");
    setRestoreProgress((current) =>
      current.phase === "idle" && current.failure === null
        ? current
        : { phase: "idle", failure: null }
    );
    resetUnauthorizedGuard();
  }, []);

  // Restore the session from the httpOnly cookie via GET /auth/me/ (REQ-052).
  // A 401 (no/expired cookie) simply resolves to the anonymous state.
  //
  // Issue #2345: the probe runs under its own deadline instead of the
  // client's generic timeout, and reports *why* it ended through `restore`:
  // - 200                      → authenticated / restore idle
  // - 401/403/other 4xx        → anonymous / restore idle (normal login path)
  // - 5xx                      → anonymous / restore failed(server)
  // - 429                      → state kept / restore failed(rate_limited)
  //                              (issue #2597: throttled is not logged out)
  // - deadline / network error → anonymous / restore failed(network)
  // The deadline is a Promise.race instead of signal propagation into the
  // silent refresh: that refresh is single-flight (client.ts), so aborting it
  // from one caller would kill the shared refresh of every parallel caller.
  // weather, retry joins the still-running refresh and only gets a new 8 s
  // state window. A 5xx on the silent refresh itself surfaces as a 401 →
  // anonymous/idle (limitation R2, pinned by T4c).
  // Because a caller signal overrides the client timeout (client.ts), this
  // race is the only deadline for the /auth/me/ fetch; on expiry the
  // controller is aborted. Late results are dropped by the cancelled and
  // generation guards below.
  useEffect(() => {
    let cancelled = false;
    const generation = authGeneration.current;
    const controller = new AbortController();
    let deadlineReject: ((reason: unknown) => void) | null = null;
    const deadline = new Promise<never>((_resolve, reject) => {
      deadlineReject = reject;
    });

    const slowTimer = setTimeout(() => {
      if (cancelled || generation !== authGeneration.current) return;
      setRestoreProgress((current) =>
        current.phase === "pending" ? { phase: "slow", failure: null } : current
      );
    }, RESTORE_SLOW_HINT_MS);
    const deadlineTimer = setTimeout(() => {
      if (cancelled) return;
      controller.abort();
      deadlineReject?.(new RestoreDeadlineError());
    }, RESTORE_SESSION_TIMEOUT_MS);

    void (async () => {
      try {
        const data = await Promise.race([
          apiClient.get<IdentityPayload>("/auth/me/", {
            signal: controller.signal,
            suppressUnauthorizedNotification: true,
          }),
          deadline,
        ]);
        if (cancelled) return;
        if (generation !== authGeneration.current) return;
        if (data?.user) applyIdentity(data, generation);
        else clearAuth();
      } catch (error) {
        if (cancelled || generation !== authGeneration.current) return;
        if (isRestoreTransportFailure(error)) {
          clearAuth();
          setRestoreProgress({ phase: "failed", failure: "network" });
        } else if (error instanceof ApiRequestError && error.status >= 500) {
          clearAuth();
          setRestoreProgress({ phase: "failed", failure: "server" });
        } else if (error instanceof ApiRequestError && error.status === 429) {
          // Issue #2597: a throttle is transient and says nothing about the
          // session -- the cookie is untouched, the server merely refused to
          // answer right now. The generic 4xx branch below (clearAuth →
          // "anonymous" → AuthGate redirects to /login) produced the reported
          // fake logout. Keep the current identity (there is none at mount, so
          // status stays "restoring") and surface a retryable failure instead;
          // the AuthGate then offers retry, and a retry needs no new login
          // once the limit has passed.
          setRestoreProgress({ phase: "failed", failure: "rate_limited" });
        } else {
          // 401/403/other 4xx: "not logged in" is the normal anonymous path.
          clearAuth();
        }
      } finally {
        clearTimeout(slowTimer);
        clearTimeout(deadlineTimer);
      }
    })();

    return () => {
      // Unmount or retry: real cancellation of this probe.
      cancelled = true;
      clearTimeout(slowTimer);
      clearTimeout(deadlineTimer);
      controller.abort();
    };
  }, [applyIdentity, clearAuth, restoreAttempt]);

  /** Re-runs the restore with a fresh deadline; the effect cleanup aborts the
   * previous probe (issue #2345). */
  const retryRestore = useCallback(() => {
    setStatus("restoring");
    setRestoreProgress({ phase: "pending", failure: null });
    setRestoreAttempt((attempt) => attempt + 1);
  }, []);

  // Wire 401/403 handler (REQ-L2-RF-010)
  useEffect(() => {
    setUnauthorizedHandler(() => {
      if (cookieTransitionInFlight.current > 0) return;
      advanceAuthSessionGeneration();
      invalidateAuth();
      onUnauthorized?.();
    });
  }, [onUnauthorized, invalidateAuth]);

  const login = useCallback(
    (credentials: LoginCredentials): Promise<LoginOutcome> => {
      advanceAuthSessionGeneration();
      loginAbortController.current?.abort();
      const controller = new AbortController();
      loginAbortController.current = controller;
      const generation = authGeneration.current + 1;
      authGeneration.current = generation;
      return enqueueCookieTransition(async () => {
        let timedOut = false;
        const timeout = setTimeout(() => {
          timedOut = true;
          controller.abort();
        }, AUTH_TRANSITION_TIMEOUT_MS);
        try {
          const response = await fetch("/api/v1/auth/login/", {
            method: "POST",
            credentials: "same-origin",
            headers: {
              "Content-Type": "application/json",
              Accept: "application/json",
            },
            body: JSON.stringify(credentials),
            signal: controller.signal,
          });

          if (!response.ok) {
            // 401 is a credential problem; 429 a lockout; 5xx/anything else a
            // server problem (the request never reached a credential decision).
            const kind: LoginFailureKind =
              response.status === 401
                ? "invalid"
                : response.status === 429
                  ? "rate_limited"
                  : response.status >= 500
                    ? "server"
                    : "invalid";
            throw new LoginRequestError(kind, response.status);
          }

          const data = (await response.json()) as LoginResponse & {
            mfa_required?: boolean;
            mfa_enrollment_required?: boolean;
            mfa_challenge?: string;
            methods?: string[];
          };
          if (generation !== authGeneration.current) {
            throw new Error("Login request superseded");
          }
          // Plan E / WP E3.8 (#1308): the password step answered with a
          // second-factor challenge instead of a session — no cookie is set.
          if (data.mfa_enrollment_required && data.mfa_challenge) {
            return { kind: "enroll", challenge: data.mfa_challenge };
          }
          if (data.mfa_required && data.mfa_challenge) {
            return {
              kind: "mfa",
              challenge: data.mfa_challenge,
              methods: data.methods ?? ["totp", "recovery_code"],
            };
          }
          applyIdentity(
            {
              user: data.user,
              tenant_id: data.tenant_id ?? null,
              roles: data.roles ?? [],
              is_tenant_admin: data.is_tenant_admin ?? false,
            },
            generation
          );
          return { kind: "authenticated" };
        } catch (error) {
          if (timedOut) {
            if (generation === authGeneration.current) {
              try {
                await apiClient.post("/auth/logout/", {});
              } catch {
                void 0;
              }
            }
            const timeoutError = new LoginRequestError("network");
            (timeoutError as Error & { cause?: unknown }).cause = error;
            throw timeoutError;
          }
          if (error instanceof TypeError) {
            // fetch rejected: offline, DNS, proxy down — not a credential.
            throw new LoginRequestError("network");
          }
          throw error;
        } finally {
          clearTimeout(timeout);
          if (loginAbortController.current === controller) loginAbortController.current = null;
        }
      });
    },
    [applyIdentity, enqueueCookieTransition]
  );

  /**
   * Finishes the two-step login (Plan E / WP E3.8, #1308) with exactly one
   * second factor. On success the server sets the session cookies and this
   * applies the returned identity exactly like `applyIdentity` does after a
   * plain login.
   */
  const completeMfaLogin = useCallback(
    async (challenge: string, factor: MfaFactor): Promise<void> => {
      const generation = authGeneration.current;
      const identity = await mfaApi.loginMfa({
        mfa_challenge: challenge,
        ...("code" in factor ? { code: factor.code } : { recovery_code: factor.recoveryCode }),
      });
      if (generation !== authGeneration.current) return;
      applyIdentity(
        {
          user: identity.user,
          tenant_id: identity.tenant_id ?? null,
          roles: identity.roles ?? [],
          is_tenant_admin: identity.is_tenant_admin ?? false,
        },
        generation
      );
    },
    [applyIdentity]
  );

  /** Updates the current user's profile via PATCH /api/v1/auth/me/ (REQ-006). */
  const updateProfile = useCallback(async (update: ProfileUpdate): Promise<void> => {
    const generation = authGeneration.current;
    const data = await apiClient.patch<{ user: AuthUser }>("/auth/me/", update);
    if (generation !== authGeneration.current) return;
    setUser(data.user);
  }, []);

  /**
   * Changes the current user's password via POST /auth/password/change/.
   *
   * Deliberately does not touch the auth state: the server keeps this
   * session's refresh family and revokes only the others, so the caller stays
   * signed in. Errors propagate unchanged so the form can map
   * `INVALID_CURRENT_PASSWORD` / `PASSWORD_POLICY_VIOLATION` to its own copy.
   */
  const changePassword = useCallback(
    async (currentPassword: string, newPassword: string): Promise<void> => {
      await apiClient.post("/auth/password/change/", {
        current_password: currentPassword,
        new_password: newPassword,
      });
    },
    []
  );

  const logout = useCallback(() => {
    advanceAuthSessionGeneration();
    loginAbortController.current?.abort();
    loginAbortController.current = null;
    invalidateAuth();
    // REQ-214: never leave cached artifact data on a shared device.
    void purgePwaCaches();
    void enqueueCookieTransition(async () => {
      try {
        await apiClient.post("/auth/logout/", {});
      } catch {
        return;
      }
    });
  }, [enqueueCookieTransition, invalidateAuth]);

  const value = useMemo<AuthState>(
    () => ({
      isAuthenticated: user !== null,
      status,
      user,
      tenantId,
      roles,
      isTenantAdmin,
      restore: {
        phase: restoreProgress.phase,
        failure: restoreProgress.failure,
        retry: retryRestore,
      },
      login,
      completeMfaLogin,
      updateProfile,
      changePassword,
      logout,
    }),
    [
      status,
      user,
      tenantId,
      roles,
      isTenantAdmin,
      restoreProgress,
      retryRestore,
      login,
      completeMfaLogin,
      updateProfile,
      changePassword,
      logout,
    ]
  );

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}

export function useAuth(): AuthState {
  const ctx = useContext(AuthContext);
  if (!ctx) throw new Error("useAuth must be used within AuthProvider");
  return ctx;
}
