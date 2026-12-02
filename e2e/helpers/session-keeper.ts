/**
 * Session keeper — heals the shared E2E cookie jar inside a live browser
 * context, cheaply, and without a UI login.
 *
 * WHY THIS EXISTS
 * ---------------
 * `playwright.config.ts` captures ONE cookie jar per run (`tests/auth.setup.ts`
 * -> `helpers/auth-storage.ts`) and replays it into every browser context via
 * `use: { storageState }`. That is what removed ~620 UI logins per run.
 *
 * The jar, however, is a snapshot: its access token expires after
 * `AUTH_JWT_TTL_SECONDS` (1 h by default). Without a keeper a run longer than
 * that degrades in one of two ways, both wrong:
 *
 * - the SPA tries its silent refresh (`POST /api/v1/auth/refresh/`) with the
 *   *shared* refresh cookie — and that token is SINGLE-USE (SA-32,
 *   `AuthenticationService.rotate_refresh_token`). The first context that
 *   rotates it wins; every other context still holds the spent value, and the
 *   second exchange is treated as token theft: the whole refresh FAMILY is
 *   revoked (`reason="reuse_detected"`). The run never recovers — this is the
 *   observed "144x 401 over 90 min, app stuck on Loading…" failure.
 * - every spec falls back to `loginAsAdmin()` -> a full UI login per test on
 *   the rate-limited login endpoint, i.e. straight back to the cost this design
 *   removed.
 *
 * So the jar is healed per test, at the HTTP level:
 *
 *   1. ONE cheap `GET /api/v1/auth/me/` with the context's current cookies
 *      (the same request the SPA's `AuthContext` makes on mount);
 *   2. on `401`/`403` a single API login re-establishes a session, and the
 *      fresh cookies are injected with `context.addCookies()` — no page reload,
 *      no form fill, no redirect;
 *   3. the freshly minted cookies are cached in this worker, so the *next*
 *      context that finds a stale jar reuses them instead of logging in again
 *      (a 90-min run costs ~one login per token lifetime, not one per test).
 *
 * The refresh cookie is deliberately NOT part of what the keeper shares: it is
 * single-use, so handing the same value to two contexts is precisely the
 * cascade described above. Only the access token (stateless, valid until `exp`)
 * and the CSRF cookie are shared.
 *
 * Opt-out specs (`auth.spec.ts`, `auth-api.spec.ts`, `mfa-totp.spec.ts` and any
 * spec using `test.use({ storageState: { cookies: [], origins: [] } })`) carry
 * no access cookie at all; the keeper skips them and `loginAsAdmin()` keeps
 * driving the real UI login there.
 */
import { request, type BrowserContext } from '@playwright/test';
import { ACCESS_COOKIE_NAME, REFRESH_COOKIE_NAME, type AuthCredentials } from './auth-storage';

const BACKEND_URL = process.env.BACKEND_URL || 'http://localhost:8001';
const FRONTEND_URL = process.env.FRONTEND_URL || 'http://localhost:5173';

/**
 * Structural subset of Playwright's cookie shape (the `Cookie` type itself is
 * not re-exported by `@playwright/test`) — exactly what `addCookies()` accepts.
 */
interface KeeperCookie {
  name: string;
  value: string;
  domain: string;
  path: string;
  expires?: number;
  httpOnly?: boolean;
  secure?: boolean;
  sameSite?: 'Strict' | 'Lax' | 'None';
}

/** Counters, per worker, for reporting (exported for evidence/tests). */
export interface SessionKeeperStats {
  /** Contexts that already carried a session cookie and were probed. */
  probes: number;
  /** Contexts left untouched because their session still authenticated. */
  valid: number;
  /** Contexts re-logged-in through the API by this keeper. */
  logins: number;
  /** Contexts healed from the worker-local cached session (no login). */
  cachedInjections: number;
  /** Contexts skipped because they carry no session (opt-out specs). */
  skipped: number;
}

const stats: SessionKeeperStats = {
  probes: 0,
  valid: 0,
  logins: 0,
  cachedInjections: 0,
  skipped: 0,
};

/** Most recent fresh session, reused by later contexts of this worker. */
let cachedSession: KeeperCookie[] | null = null;

/** Snapshot of the keeper counters (per worker; copy, not a live view). */
export function sessionKeeperStats(): SessionKeeperStats {
  return { ...stats };
}

export type KeeperAction = 'skipped' | 'valid' | 'healed-cached' | 'healed-login';

export interface KeeperResult {
  action: KeeperAction;
  /** HTTP status of the first `GET /auth/me/` probe. */
  probeStatus?: number;
}

/**
 * Ensure the browser context holds a working session.
 *
 * Cheap when the session is valid (exactly one HTTP request) and bounded when
 * it is not (one login attempt, then a loud failure naming what to check).
 *
 * @param context Browser context of the running test; its cookie jar is the
 *   state this function repairs in place.
 * @param credentials Account the jar was captured for (`TEST_USER`).
 * @returns which path was taken, for logging/diagnostics.
 */
export async function ensureSession(
  context: BrowserContext,
  credentials: AuthCredentials
): Promise<KeeperResult> {
  const cookies = await context.cookies();
  if (!cookies.some((c) => c.name === ACCESS_COOKIE_NAME && c.value.length > 0)) {
    // Opt-out spec (empty storageState) or a context that logged itself out
    // before this hook ran: `loginAsAdmin()` owns that flow, not the keeper.
    stats.skipped += 1;
    return { action: 'skipped' };
  }

  stats.probes += 1;
  const probeStatus = await probeSession(cookies);
  if (probeStatus === 200) {
    stats.valid += 1;
    return { action: 'valid', probeStatus };
  }
  if (probeStatus !== 401 && probeStatus !== 403) {
    // Not an auth problem (backend down, 5xx, throttled). Healing would only
    // log in against the same broken endpoint, so leave the test to report it.
    console.warn(
      `[session-keeper] GET /api/v1/auth/me/ answered ${probeStatus}; ` +
        'not an expired session — keeping the context as is.'
    );
    return { action: 'valid', probeStatus };
  }

  // --- stale session: reuse the worker's fresh cookies if they still work ---
  if (cachedSession && (await probeSession(cachedSession)) === 200) {
    await injectSession(context, cachedSession);
    stats.cachedInjections += 1;
    console.log(
      '[session-keeper] stale cookie jar healed from the worker-local session ' +
        `(probe was ${probeStatus}, no login needed)`
    );
    return { action: 'healed-cached', probeStatus };
  }

  // --- one login attempt, then fail loudly --------------------------------
  const fresh = await loginOnce(credentials);
  const freshStatus = await probeSession(fresh);
  if (freshStatus !== 200) {
    throw new Error(
      `[session-keeper] re-login for '${credentials.username}' did not produce a ` +
        `working session: GET ${BACKEND_URL}/api/v1/auth/me/ -> ${freshStatus} ` +
        'with the cookies of the fresh login. Check BACKEND_URL and ' +
        'E2E_ADMIN_PASSWORD (see helpers/auth.ts for the seed_demo default).'
    );
  }
  cachedSession = fresh;
  await injectSession(context, fresh);
  stats.logins += 1;
  console.log(
    `[session-keeper] stale cookie jar (probe was ${probeStatus}) re-established ` +
      'through one API login — the test continues on the fresh session'
  );
  return { action: 'healed-login', probeStatus };
}

/**
 * `GET /api/v1/auth/me/` with exactly the given cookies.
 *
 * Returns the HTTP status; throws when the backend cannot be reached at all
 * (that is not a session problem and healing it would only hide the cause).
 */
async function probeSession(cookies: readonly KeeperCookie[]): Promise<number> {
  const ctx = await request.newContext({ baseURL: BACKEND_URL });
  try {
    const response = await ctx.get('/api/v1/auth/me/', {
      headers: { Cookie: cookieHeader(cookies), Accept: 'application/json' },
    });
    return response.status();
  } catch (err) {
    throw new Error(
      `[session-keeper] cannot reach ${BACKEND_URL}/api/v1/auth/me/ to verify the ` +
        `E2E session: ${(err as Error).message}`
    );
  } finally {
    await ctx.dispose();
  }
}

/** One API login, returning the cookies that can be shared between contexts. */
async function loginOnce(credentials: AuthCredentials): Promise<KeeperCookie[]> {
  const ctx = await request.newContext({ baseURL: BACKEND_URL });
  try {
    const response = await ctx.post('/api/v1/auth/login/', { data: credentials });
    if (!response.ok()) {
      throw new Error(
        `[session-keeper] API login for '${credentials.username}' failed with ` +
          `${response.status()} ${await response.text()}. Check BACKEND_URL and ` +
          'E2E_ADMIN_PASSWORD (helpers/auth.ts explains the seed_demo default).'
      );
    }
    const state = await ctx.storageState();
    return toShareableCookies(state.cookies);
  } finally {
    await ctx.dispose();
  }
}

/**
 * Project cookies onto the frontend origin and drop the single-use refresh
 * token.
 *
 * The browser context lives on the FRONTEND origin (`localhost:5173`, or
 * `127.0.0.1:<port>` for a shard stack) while the cookies are minted by the
 * BACKEND origin; cookies ignore the port, but the host must match the page
 * that reads them, so the domain is re-pinned the same way
 * `helpers/smoke-setup.ts` does it.
 */
function toShareableCookies(
  cookies: ReadonlyArray<{
    name: string;
    value: string;
    path?: string;
    expires?: number;
    httpOnly?: boolean;
    secure?: boolean;
    sameSite?: string;
  }>
): KeeperCookie[] {
  const host = new URL(FRONTEND_URL).hostname;
  return cookies
    .filter(
      (c) =>
        c.name !== REFRESH_COOKIE_NAME &&
        (c.name.startsWith('reqogniloom_') || c.name === 'csrftoken') &&
        c.value.length > 0
    )
    .map((c) => ({
      name: c.name,
      value: c.value,
      domain: host,
      path: c.path || '/',
      httpOnly: c.httpOnly,
      secure: c.secure,
      sameSite: c.sameSite as KeeperCookie['sameSite'],
      expires: c.expires,
    }));
}

/** Install the given cookies into the live context (replaces same-name ones). */
async function injectSession(
  context: BrowserContext,
  cookies: readonly KeeperCookie[]
): Promise<void> {
  if (cookies.length === 0) {
    throw new Error(
      '[session-keeper] the fresh login produced no shareable session cookie — ' +
        'refusing to continue with an unauthenticated context.'
    );
  }
  await context.addCookies(cookies.map((c) => ({ ...c })));
}

function cookieHeader(cookies: readonly KeeperCookie[]): string {
  return cookies.map((c) => `${c.name}=${c.value}`).join('; ');
}
