/**
 * Shared E2E auth state — one API login per `playwright test` invocation.
 *
 * Why this exists: every spec used to log in through the login form
 * (`helpers/auth.ts` → `loginAsAdmin`), i.e. roughly one UI login per test and
 * ~620 per full run. Each of those costs a dev-server page load, a form fill, a
 * password hash verification on the backend and a redirect — and they all hit
 * `POST /api/v1/auth/login/`, which is rate limited (`LOGIN_THROTTLE_RATE`,
 * default 10/min) and therefore also a contention point on a busy shard.
 *
 * The `auth-setup` project (see `tests/auth.setup.ts` and `playwright.config.ts`)
 * logs in ONCE through the API and persists the resulting cookie jar as a
 * Playwright `storageState` file; every browser project replays it via
 * `use: { storageState }`. `loginAsAdmin` then short-circuits when the context
 * already carries a session and still performs a real UI login otherwise
 * (opt-out specs, user switches, explicitly cleared cookies).
 *
 * What `storageState` covers — and what it does not (this matters):
 * - COVERED: cookies (`reqogniloom_access`, `csrftoken`) and localStorage. The
 *   session itself lives entirely in the httpOnly access cookie (REQ-052), so
 *   the cookies alone are enough to be logged in.
 * - DELIBERATELY EXCLUDED: `reqogniloom_refresh`. It is SINGLE-USE (SA-32
 *   rotation with reuse detection, `AuthenticationService.rotate_refresh_token`)
 *   and therefore cannot be shared: N browser contexts replaying one value means
 *   the first rotation spends it and every later replay is treated as theft, so
 *   the whole refresh family is revoked and the run never recovers. The access
 *   token is stateless and stays valid until its own `exp`, which is what a
 *   shared jar can carry safely; `helpers/session-keeper.ts` re-establishes a
 *   session per test when the access token has expired.
 * - NOT COVERED: sessionStorage. The app pins the active workspace in
 *   `sessionStorage["reqflow_workspace_id"]` (frontend `WorkspaceContext`), so
 *   specs keep seeding it per context through `setWorkspaceId` /
 *   `seedWorkspaceId` — `storageState` cannot carry it.
 * - NOT COVERED: pages, console state or per-test storage. Every test still
 *   gets its own browser context and page; only the cookies are pre-loaded.
 *
 * Keeping this module free of imports from `./auth` avoids an import cycle:
 * `auth.ts` imports this file for the fast path, so credentials are passed in.
 */
import fs from 'node:fs';
import path from 'node:path';
import { request, type BrowserContext } from '@playwright/test';

/** Names of the two session cookies set by `POST /api/v1/auth/login/`. */
export const ACCESS_COOKIE_NAME = 'reqogniloom_access';
export const REFRESH_COOKIE_NAME = 'reqogniloom_refresh';

/** `e2e/.auth/` — run artefact, gitignored (see `.gitignore`). */
export const AUTH_DIR = path.join(__dirname, '..', '.auth');

/**
 * Cookie jar written by the `auth-setup` project and replayed by the projects.
 *
 * `E2E_AUTH_STORAGE_STATE` overrides the location. It exists because a LOCAL
 * SHARDED run (scripts/e2e-sharded.sh) starts N independent stacks and runs one
 * `playwright test --shard=i/N` against each: every invocation runs
 * `auth-setup`, and with a single shared path each shard would overwrite the
 * jar the others are replaying. The cookies are host-scoped (`127.0.0.1`), so a
 * jar captured against another shard's backend looks valid but carries a
 * session for a different database — the symptom is a random subset of tests
 * landing on `/login`. One path per shard removes the race entirely.
 */
export const AUTH_STORAGE_STATE_PATH =
  process.env.E2E_AUTH_STORAGE_STATE || path.join(AUTH_DIR, 'admin.json');

export interface AuthCredentials {
  username: string;
  password: string;
}

/**
 * Log in through the API and persist the resulting cookies as a Playwright
 * `storageState` file.
 *
 * Uses an API request context on purpose: it is one HTTP round trip instead of
 * a page load + form fill, and it captures exactly what the browser context
 * needs to replay (cookies for the `localhost` host and the `/api` path).
 *
 * Failures are loud and actionable — a silently missing storage file would make
 * every dependent project fail later with a misleading error (or, worse, run
 * unauthenticated). The response body is deliberately not echoed: it contains a
 * bearer token (deprecated `#696` body token) and must not land in CI logs.
 *
 * @param credentials credentials of the account every test assumes.
 * @param storagePath destination file, defaults to {@link AUTH_STORAGE_STATE_PATH}.
 * @param backendUrl backend origin that serves `/api/v1/auth/login/`.
 */
export async function captureAuthStorageState(
  credentials: AuthCredentials,
  storagePath: string = AUTH_STORAGE_STATE_PATH,
  backendUrl: string = process.env.BACKEND_URL || 'http://localhost:8001'
): Promise<void> {
  const ctx = await request.newContext({ baseURL: backendUrl });
  try {
    const response = await ctx.post('/api/v1/auth/login/', { data: credentials });
    if (!response.ok()) {
      throw new Error(
        `auth-setup: API login for '${credentials.username}' failed with ` +
          `${response.status()} ${await response.text()}. Check BACKEND_URL and ` +
          'E2E_ADMIN_PASSWORD (helpers/auth.ts explains the seed_demo default).'
      );
    }

    const state = await ctx.storageState();
    // Strip the single-use refresh token before the jar is written — see the
    // module docblock and helpers/session-keeper.ts for why a shared jar must
    // never carry it. `reqogniloom_access` + `csrftoken` are what the browser
    // projects replay.
    state.cookies = state.cookies.filter((cookie) => cookie.name !== REFRESH_COOKIE_NAME);
    const cookieNames = state.cookies.map((cookie) => cookie.name);
    if (!cookieNames.includes(ACCESS_COOKIE_NAME)) {
      throw new Error(
        `auth-setup: login succeeded but no '${ACCESS_COOKIE_NAME}' cookie was ` +
          `captured (got: ${cookieNames.join(', ') || 'none'}). The cookie jar ` +
          'cannot be replayed into the browser projects.'
      );
    }

    // Prove the captured cookie actually authenticates before other projects
    // depend on it: this is the same request AuthContext uses to restore a
    // session (GET /auth/me/), so it fails here rather than as a wall of
    // redirect-to-login failures in the shards.
    const me = await ctx.get('/api/v1/auth/me/', {
      headers: { Accept: 'application/json' },
    });
    if (!me.ok()) {
      throw new Error(
        `auth-setup: the captured cookie jar does not authenticate ` +
          `(GET /api/v1/auth/me/ -> ${me.status()}). ` +
          `AUTH_COOKIE_SECURE=${process.env.AUTH_COOKIE_SECURE ?? '(unset)'} — a ` +
          '`Secure` cookie is not stored over plain HTTP.'
      );
    }

    fs.mkdirSync(path.dirname(storagePath), { recursive: true });
    // No leading BOM, no trailing whitespace surprises: plain JSON.
    fs.writeFileSync(storagePath, `${JSON.stringify(state, null, 2)}\n`, 'utf8');
  } finally {
    await ctx.dispose();
  }
}

/**
 * Whether this browser context already carries a session cookie.
 *
 * Only presence is checked, not validity: an expired token is healed by the
 * app's silent refresh (the long-lived `reqogniloom_refresh` cookie), and a
 * genuinely dead session surfaces as a redirect to `/login`, which
 * `loginAsAdmin` treats as "fall back to a real UI login".
 *
 * With `use.storageState` in place every project starts with the cookie, so
 * this is `true` for the ordinary test; specs that opt out
 * (`test.use({ storageState: { cookies: [], origins: [] } })`) or clear cookies
 * get `false` and keep the old UI-login behaviour.
 */
export async function hasAccessCookie(context: BrowserContext): Promise<boolean> {
  const cookies = await context.cookies();
  return cookies.some(
    (cookie) => cookie.name === ACCESS_COOKIE_NAME && cookie.value.length > 0
  );
}

/**
 * Seed `sessionStorage["reqflow_workspace_id"]` for a whole context.
 *
 * `storageState` does not carry sessionStorage, so the pinned workspace is
 * seeded with an init script that runs in every frame/document before any app
 * script. Since #2341 the seeded id is only a *candidate*: `WorkspaceContext`
 * reads it after `GET /workspaces/` resolves and adopts it only when it is in
 * that list (a stale id falls back to the first active readable workspace).
 *
 * Scoped to the context (not a single page) so the pin also holds for a page a
 * spec opens itself, and so `setWorkspaceId(page, id)` can delegate here.
 */
export async function seedWorkspaceId(
  context: BrowserContext,
  workspaceId: string
): Promise<void> {
  await context.addInitScript((id) => {
    try {
      // #2342: the app caches the workspace list in sessionStorage for 30
      // minutes. A pin for a workspace created after that cache was written
      // would be discarded by the #2341 adoption logic (the id must appear in
      // the list), so the pin has to invalidate the cache first.
      sessionStorage.removeItem('reqflow_workspace_list_cache_v1');
      sessionStorage.setItem('reqflow_workspace_id', id);
    } catch {
      // Opaque origin (about:blank / sandboxed frame): nothing to seed.
    }
  }, workspaceId);
}
