import { Page, expect, request } from '@playwright/test';
// #2169: unchecked writes are silent losses; see helpers/write-response.mjs.
import { assertWriteOk } from './write-response.mjs';
import { hasAccessCookie, seedWorkspaceId } from './auth-storage';

const BASE_URL = process.env.BACKEND_URL || 'http://localhost:8001';
const FRONTEND_URL = process.env.FRONTEND_URL || 'http://localhost:5173';

/**
 * Resolve the one and only E2E admin password (#2148).
 *
 * `seed_demo` seeds the demo admin with the `SYSTEM_ADMIN_PASSWORD` of the
 * stack (falling back to its built-in demo default), so the password is
 * environment state — not a constant a spec may guess. There is deliberately
 * **no literal fallback**: a silent default is what made a local `.env` with
 * its own `SYSTEM_ADMIN_PASSWORD` surface as an unrelated 401 deep inside a
 * spec (docs/SYSTEMAUDIT_2026-08-18.md BUG-17). Failing here names the cause
 * once instead.
 *
 * Read lazily (via the getter below), not at module load, so `playwright
 * --list` and specs that never log in still work without the variable.
 */
export function resolveAdminPassword(): string {
  const password = process.env.E2E_ADMIN_PASSWORD;
  if (!password) {
    throw new Error(
      [
        'E2E_ADMIN_PASSWORD is not set.',
        '',
        'The E2E suite has exactly one credential source (helpers/auth.ts) and',
        'no literal fallback. CI sets it at the job level; locally export the',
        'password your stack was seeded with:',
        '',
        '  export E2E_ADMIN_PASSWORD=<SYSTEM_ADMIN_PASSWORD of your stack>',
        '',
        'The seed_demo demo default and the CI value are documented in',
        'e2e/TESTING.md ("Suite-integrity rules").',
      ].join('\n')
    );
  }
  return password;
}

/**
 * The shared E2E admin account.
 *
 * Import this instead of typing credentials into a spec. `password` is a getter
 * so the variable is only required when a test actually authenticates.
 */
export const TEST_USER = {
  username: process.env.E2E_ADMIN_USER || 'admin',
  get password(): string {
    return resolveAdminPassword();
  },
};

/**
 * Ensure the page is logged in as {@link TEST_USER}.
 *
 * Fast path: every project is seeded with a logged-in cookie jar
 * (`playwright.config.ts` → `use.storageState`, captured once per run by the
 * `auth-setup` project). When the context already carries the httpOnly access
 * cookie the login form must not be driven again — the session it would create
 * is the one we already hold, and re-authenticating per test was both slow and a
 * contention point on the rate-limited `POST /auth/login/`
 * (`LOGIN_THROTTLE_RATE`). The post-condition stays the same as the UI path:
 * the app is rendered and the URL is no longer `/login`, because callers rely
 * on it.
 *
 * Otherwise: log in through the UI on the /login page, with the real selectors
 * (`#username-input`, `#password-input`, `button[type="submit"]`). That path is
 * kept, unchanged, for the cases that genuinely need it:
 * - specs that opt out with
 *   `test.use({ storageState: { cookies: [], origins: [] } })`,
 * - specs that clear cookies or log out and log back in (other user, MFA),
 * - a stale/dead seeded session (a 401 the silent refresh cannot heal).
 */
export async function loginAsAdmin(page: Page): Promise<void> {
  if ((await hasAccessCookie(page.context())) && (await resumeSeededSession(page))) {
    return;
  }

  await page.goto(`${FRONTEND_URL}/login`);
  await page.fill('#username-input', TEST_USER.username);
  await page.fill('#password-input', TEST_USER.password);
  await page.click('button[type="submit"]');
  // Wait for redirect away from /login
  await page.waitForURL((url) => !url.pathname.includes('/login'), { timeout: 10000 });
}

/**
 * Land on the app root with the replayed session.
 *
 * @returns `true` when the app accepted the seeded session, `false` when it
 *   bounced to `/login` — the caller then falls back to a real UI login instead
 *   of leaving the test on the login form.
 */
async function resumeSeededSession(page: Page): Promise<boolean> {
  try {
    await page.goto(`${FRONTEND_URL}/`);
    await page.waitForURL((url) => !url.pathname.includes('/login'), { timeout: 10000 });
    return true;
  } catch {
    return false;
  }
}

/**
 * Get a JWT token directly via API (no browser needed).
 */
export async function getAuthToken(): Promise<string> {
  const ctx = await request.newContext({ baseURL: BASE_URL });
  const response = await ctx.post('/api/v1/auth/login/', {
    data: { username: TEST_USER.username, password: TEST_USER.password },
  });
  if (!response.ok()) {
    throw new Error(`Login failed: ${response.status()} ${await response.text()}`);
  }
  const body = await response.json();
  await ctx.dispose();
  // Token field may be 'token' or 'access' depending on backend implementation
  return body.token || body.access || body.access_token;
}

/**
 * Resolve a workspace ID for the logged-in user by explicit identity.
 *
 * Issue #1115: this used to return `items[0]` from `/api/v1/workspaces/`, i.e.
 * whatever the list happened to return first. That list is ordered by
 * `-modified_at` and paginated (25/page) — see
 * `backend/application/workspace_service.py::list_workspaces` — so on a
 * developer database littered with leftover `e2e-*` workspaces the first row
 * is almost always a test remnant. Such a remnant has no `draft -> in_review`
 * workflow edge, which then breaks unrelated specs (`review-workflow.spec.ts`,
 * `user-profile.spec.ts`) with "Transition not allowed". List order is not a
 * contract, so match the explicitly expected workspace id instead and walk all
 * pages of the list (an old seeded workspace is not on page 1 of a polluted
 * tenant); if the workspace is absent, fail with a diagnostic instead of
 * silently picking an arbitrary row.
 *
 * @param token JWT of the authenticated user.
 * @param expectedWorkspaceId Workspace UUID to resolve. Defaults to the
 *   workspace `seed_demo` creates for the demo tenant.
 */
export async function getWorkspaceId(
  token: string,
  expectedWorkspaceId: string = SEEDED_WORKSPACE_ID
): Promise<string> {
  const ctx = await request.newContext({ baseURL: BASE_URL });
  try {
    // `page_size=100` (the documented maximum) keeps the number of requests
    // low while remaining correct for tenants with far more workspaces.
    let url: string | null = '/api/v1/workspaces/?page_size=100';
    const visited = new Set<string>();
    const sample: string[] = [];
    while (url && !visited.has(url)) {
      visited.add(url);
      const resp = await ctx.get(url, {
        headers: { Authorization: `Bearer ${token}` },
      });
      if (!resp.ok()) {
        // Workspace listing unavailable (e.g. older deployment) — keep the
        // documented fallback to the seeded id for this case only.
        return expectedWorkspaceId;
      }
      const body = await resp.json();
      const items: Array<{ id?: string; name?: string }> = Array.isArray(body)
        ? body
        : body.results ?? [];
      if (items.some((item) => item.id === expectedWorkspaceId)) {
        return expectedWorkspaceId;
      }
      for (const item of items.slice(0, 10)) {
        sample.push(`${item.name ?? '(unnamed)'} [${item.id ?? 'no-id'}]`);
      }
      const next = Array.isArray(body) ? null : (body.next as string | null | undefined);
      url = next ?? null;
    }
    throw new Error(
      `getWorkspaceId: no workspace with id '${expectedWorkspaceId}' among the ` +
        `workspaces visible to this user (checked ${visited.size} page(s)` +
        (sample.length ? `; e.g. ${sample.slice(0, 10).join('; ')}` : '') +
        `). Pass the intended workspace id explicitly or re-seed the demo workspace.`
    );
  } finally {
    await ctx.dispose();
  }
}

/**
 * Create a brand-new, empty workspace via the API and return its ID.
 *
 * Used by specs that need a workspace with no pre-existing architecture root
 * (or other singleton state), so they don't collide with other specs sharing
 * SEEDED_WORKSPACE_ID.
 *
 * `preset` selects the rigor tier at creation time (default: the backend's
 * own "standard" default). It is written through `POST /workspaces/`, which
 * accepts the bare tier string (`WorkspaceViewSet.create` →
 * `extract_preset_tier`). At least the `approver` role assignment is
 * preset-gated: `AuthorizationService._APPROVER_ENABLED_PRESETS` is
 * `{"extended"}`, so a spec that needs an Approver member must create its
 * workspace at `extended` — otherwise the assignment answers 400
 * (baselines-rollback.spec.ts, F4.5 review B-01).
 */
export async function createIsolatedWorkspace(
  token: string,
  name?: string,
  preset?: WorkspacePresetName
): Promise<string> {
  const ctx = await request.newContext({ baseURL: BASE_URL });
  const wsName = name || `e2e-isolated-${Date.now()}-${Math.random().toString(36).slice(2, 8)}`;
  const response = await ctx.post('/api/v1/workspaces/', {
    headers: { Authorization: `Bearer ${token}` },
    data: preset === undefined ? { name: wsName } : { name: wsName, preset },
  });
  if (!response.ok()) {
    throw new Error(`Workspace creation failed: ${response.status()} ${await response.text()}`);
  }
  const body = await response.json();
  await ctx.dispose();
  return body.id as string;
}

/**
 * Best-effort hard-delete of a workspace created by a spec.
 *
 * `POST /api/v1/workspaces/{id}/delete/` is the admin hard-delete and requires
 * the workspace name as a captcha (`{"confirmation": "<name>"}`, REQ-L1-042).
 *
 * Cleanup must never turn a green test red, so failures are logged (with the
 * response body, which distinguishes a captcha mismatch from a `409
 * baselines_immutable`) and swallowed. Callers therefore keep unique,
 * non-colliding workspace names as their primary isolation mechanism; this only
 * keeps the dev database from filling up with one throwaway workspace per run
 * (see the litter note on `getWorkspaceId`, issue #1115).
 *
 * Issues #1347/#1348 were both caused by *fixed* isolated-workspace names
 * ("already exists" on the second run). Names are now unique per run and the
 * workspaces are removed afterwards.
 *
 * GH-1084: the hard delete is refused with `409 CONFLICT`
 * (`details.code == "baselines_immutable"`) while the workspace still holds
 * baselines. A spec that created baselines must therefore call
 * {@link purgeWorkspaceBaselines} first and, if the delete is still refused,
 * fall back to {@link closeWorkspace} — this function returns `false` in that
 * case so the caller can. It never fails a test by itself.
 *
 * @returns whether the workspace is gone (hard-deleted or already absent).
 */
export async function deleteWorkspace(
  token: string,
  workspaceId: string,
  name: string
): Promise<boolean> {
  const ctx = await request.newContext({ baseURL: BASE_URL });
  try {
    const response = await ctx.post(`/api/v1/workspaces/${workspaceId}/delete/`, {
      headers: { Authorization: `Bearer ${token}` },
      data: { confirmation: name },
    });
    if (response.ok()) {
      return true;
    }
    if (response.status() !== 404) {
      console.warn(
        `deleteWorkspace(${workspaceId}) cleanup failed: ` +
          `${response.status()} ${await response.text()}`
      );
    }
    // 404 means the row is already gone — that is the desired end state too.
    return response.status() === 404;
  } catch (err) {
    console.warn(`deleteWorkspace(${workspaceId}) cleanup failed: ${(err as Error).message}`);
    return false;
  } finally {
    await ctx.dispose();
  }
}

/**
 * Remove every baseline of a workspace through the audited admin route
 * (`DELETE /api/v1/baselines/{id}/purge/`, GH-1199).
 *
 * A workspace that still holds baselines cannot be hard-deleted — the
 * `_confirmed_hard_delete` path answers `409 CONFLICT` with
 * `details.code == "baselines_immutable"` (GH-1084) instead of cascading, so a
 * spec that created baselines in an isolated workspace must purge them first
 * or it leaves the workspace behind forever. Purge is the *only* route that
 * removes a baseline (baselines stay content-immutable otherwise) and it is
 * admin-only, which matches the admin token every teardown here uses.
 *
 * @returns how many baselines were purged.
 */
export async function purgeWorkspaceBaselines(
  token: string,
  workspaceId: string
): Promise<number> {
  const ctx = await request.newContext({ baseURL: BASE_URL });
  let purged = 0;
  try {
    const listResponse = await ctx.get('/api/v1/baselines/', {
      headers: { Authorization: `Bearer ${token}` },
      params: { workspace_id: workspaceId, page_size: '100' },
    });
    if (!listResponse.ok()) {
      console.warn(
        `purgeWorkspaceBaselines(${workspaceId}): list failed with ` +
          `${listResponse.status()} ${await listResponse.text()}`
      );
      return 0;
    }
    const body = (await listResponse.json()) as unknown;
    const rows: Array<{ id?: string }> = Array.isArray(body)
      ? (body as Array<{ id?: string }>)
      : (((body as { results?: Array<{ id?: string }> }).results ?? []) as Array<{
          id?: string;
        }>);
    for (const row of rows) {
      if (!row.id) continue;
      const purge = await ctx.delete(`/api/v1/baselines/${row.id}/purge/`, {
        headers: { Authorization: `Bearer ${token}` },
      });
      if (purge.ok()) {
        purged += 1;
      } else if (purge.status() !== 404) {
        console.warn(
          `purgeWorkspaceBaselines(${workspaceId}): purge of ${row.id} failed with ` +
            `${purge.status()} ${await purge.text()}`
        );
      }
    }
  } catch (err) {
    console.warn(
      `purgeWorkspaceBaselines(${workspaceId}) cleanup failed: ${(err as Error).message}`
    );
  } finally {
    await ctx.dispose();
  }
  return purged;
}

/**
 * Soft-close a workspace (`POST /api/v1/workspaces/{id}/close/`, REQ-L1-042).
 *
 * The fallback teardown for a workspace whose hard delete was refused: a
 * closed workspace is out of every list and out of every UI flow instead of
 * lingering as a live orphan, and it stays recoverable
 * (`POST .../reactivate/`) — which is the correct behaviour for a governance
 * row that cannot be removed.
 *
 * @returns whether the workspace is now closed.
 */
export async function closeWorkspace(
  token: string,
  workspaceId: string
): Promise<boolean> {
  const ctx = await request.newContext({ baseURL: BASE_URL });
  try {
    const response = await ctx.post(`/api/v1/workspaces/${workspaceId}/close/`, {
      headers: { Authorization: `Bearer ${token}` },
    });
    if (response.ok()) {
      return true;
    }
    console.warn(
      `closeWorkspace(${workspaceId}) cleanup failed: ` +
        `${response.status()} ${await response.text()}`
    );
    return false;
  } catch (err) {
    console.warn(`closeWorkspace(${workspaceId}) cleanup failed: ${(err as Error).message}`);
    return false;
  } finally {
    await ctx.dispose();
  }
}

/**
 * Ids of the caller's unread notifications (`GET /api/v1/notifications/`).
 *
 * Why specs need this: the shell's interview widget renders its unread badge
 * as a `role="status"` live region and only *hides* it while the count is 0
 * (`InterviewWidget.tsx`, `hidden={unread === 0}`). Several specs assert the
 * page-wide invariant "the loading indicator is the only *visible*
 * `[role="status"]`" (`baselines-view`, `baselines-tags`, `icd-ui`,
 * `stakeholder-needs`, …), and Playwright counts an element with a bounding
 * box — so a spec that leaves the shared `admin` user with an unread
 * notification (any workflow transition by *another* user notifies the
 * workspace's editor/admin roles) silently breaks every later spec in its
 * shard. Take a snapshot with this before driving such transitions and hand it
 * back to {@link markNotificationsRead} afterwards.
 */
export async function unreadNotificationIds(token: string): Promise<string[]> {
  const ctx = await request.newContext({ baseURL: BASE_URL });
  try {
    const response = await ctx.get('/api/v1/notifications/', {
      headers: { Authorization: `Bearer ${token}` },
      // The feed is capped at 200 by the service; the default page size is 50.
      params: { unread_only: 'true', limit: '200' },
    });
    if (!response.ok()) {
      console.warn(
        `unreadNotificationIds(): feed unavailable (${response.status()}) — ` +
          'skipping notification cleanup'
      );
      return [];
    }
    const body = (await response.json()) as {
      notifications?: Array<{ id?: string; read?: boolean }>;
    };
    return (body.notifications ?? [])
      .filter((row) => row.read !== true)
      .map((row) => row.id)
      .filter((id): id is string => typeof id === 'string' && id !== '');
  } catch (err) {
    console.warn(`unreadNotificationIds() failed: ${(err as Error).message}`);
    return [];
  } finally {
    await ctx.dispose();
  }
}

/**
 * Mark exactly the given notifications read (`POST .../read/` per id).
 *
 * Delta-based on purpose: a spec restores the *shared* user's unread state to
 * what it was when the spec started, instead of clearing notifications another
 * (possibly concurrently running) spec has just created.
 *
 * @returns how many ids were marked read.
 */
export async function markNotificationsRead(
  token: string,
  ids: readonly string[]
): Promise<number> {
  if (ids.length === 0) return 0;
  const ctx = await request.newContext({ baseURL: BASE_URL });
  let marked = 0;
  try {
    for (const id of ids) {
      const response = await ctx.post(`/api/v1/notifications/${id}/read/`, {
        headers: { Authorization: `Bearer ${token}` },
      });
      if (response.ok()) {
        marked += 1;
      } else if (response.status() !== 404) {
        console.warn(
          `markNotificationsRead(): marking ${id} read failed with ` +
            `${response.status()} ${await response.text()}`
        );
      }
    }
  } finally {
    await ctx.dispose();
  }
  return marked;
}

/**
 * Mark every notification *created since* the given snapshot as read.
 *
 * Combines {@link unreadNotificationIds} and {@link markNotificationsRead} and
 * returns the remaining unread ids (should be empty). Safe to call twice.
 */
export async function clearNotificationsSince(
  token: string,
  before: readonly string[]
): Promise<string[]> {
  const seen = new Set(before);
  const created = (await unreadNotificationIds(token)).filter((id) => !seen.has(id));
  await markNotificationsRead(token, created);
  return created;
}

/**
 * Inject JWT token and workspace ID into sessionStorage so tests skip the
 * login UI and the WorkspaceContext picks up the real workspace.
 */
export async function setAuthToken(page: Page, token: string): Promise<void> {
  await page.addInitScript((t) => {
    sessionStorage.setItem('reqflow_token', t);
  }, token);
}

/**
 * Inject workspace ID into sessionStorage before page load so WorkspaceContext
 * uses the real workspace instead of the default zero-UUID mock.
 *
 * Delegates to {@link seedWorkspaceId} (context-level init script): `storageState`
 * — the mechanism that now carries the login — cannot hold sessionStorage, so
 * the workspace pin stays a per-context init script. Seeding the context (not
 * just this page) keeps the pin for pages the spec opens itself, and is
 * byte-for-byte equivalent for the page it is called on.
 */
export async function setWorkspaceId(page: Page, workspaceId: string): Promise<void> {
  await seedWorkspaceId(page.context(), workspaceId);
}

/**
 * Wait until the app has adopted the pinned workspace for THIS document.
 *
 * `WorkspaceContext` only adopts `sessionStorage["reqflow_workspace_id"]`
 * after `GET /workspaces/` resolved (issue #2341), and the shell publishes the
 * settled state as `data-workspace-ready` on `app-shell`. Views mount against
 * the placeholder id while the bootstrap is still `loading`; interacting in
 * that window loses UI state when the validated id arrives (a typed search
 * filter is reset, the allocation graph's edit mode remounts back to view) and
 * fires requests against the placeholder id. On a tenant with hundreds of
 * workspaces the list walk is several round trips, so the window is wide.
 *
 * Call this after every full page load (`page.goto`) and before the first
 * interaction.
 */
export async function waitForWorkspaceReady(page: Page): Promise<void> {
  await expect
    .poll(
      () => page.getByTestId('app-shell').getAttribute('data-workspace-ready'),
      { timeout: 30000 }
    )
    .toBe('true');
}

/**
 * Workspace preset tier name as accepted by PATCH /api/v1/workspaces/{id}/preset/.
 */
export type WorkspacePresetName = 'minimal' | 'standard' | 'extended';

/**
 * Reset the seeded workspace's active preset via API.
 *
 * The REQ-L0-002 preset switcher test mutates the seeded workspace's preset
 * (extended → minimal → extended) and its UI-driven cleanup is not always
 * reliable as a state reset for downstream tests. Tests that depend on a
 * specific preset (e.g. REQ-L0-012 smoke test, which requires the extended
 * preset so /api/v1/baselines/ returns 200) call this helper in their
 * beforeEach to guarantee a known starting preset regardless of file order
 * or test isolation state.
 */
export async function setWorkspacePreset(preset: WorkspacePresetName): Promise<void> {
  const token = await getAuthToken();
  const ctx = await request.newContext({ baseURL: BASE_URL });
  const response = await ctx.patch(
    `/api/v1/workspaces/${SEEDED_WORKSPACE_ID}/preset/`,
    {
      headers: { Authorization: `Bearer ${token}` },
      data: { preset },
    }
  );
  await ctx.dispose();
  if (!response.ok()) {
    throw new Error(
      `Failed to set workspace preset to '${preset}': ${response.status()} ${await response.text()}`
    );
  }
}

/**
 * Read the *persisted* preset tier of a workspace via API.
 *
 * Companion to {@link setWorkspacePreset} for specs that must prove an actual
 * state change instead of only that a click did not throw (issue #947): the
 * seeded workspace's preset is tenant-wide shared state, so "the radio is
 * checked" alone is a weaker claim than "the backend reports this tier".
 *
 * `GET /api/v1/workspaces/{id}/` returns `preset` either as a plain string
 * ("extended") or as a blob ({"name": "extended", "tier": "extended", ...}),
 * depending on whether the row was written through the preset endpoint or the
 * generic update path — both shapes are normalized here, mirroring
 * `frontend/src/context/WorkspaceContext.tsx::normalizePreset`.
 *
 * The caller passes the token so this can be used inside `expect.poll`
 * without a fresh login per poll iteration (see
 * stakeholder-needs.spec.ts REQ-L0-002).
 */
export async function getWorkspacePreset(
  token: string,
  workspaceId: string = SEEDED_WORKSPACE_ID
): Promise<WorkspacePresetName> {
  const ctx = await request.newContext({ baseURL: BASE_URL });
  try {
    const response = await ctx.get(`/api/v1/workspaces/${workspaceId}/`, {
      headers: { Authorization: `Bearer ${token}` },
    });
    if (!response.ok()) {
      throw new Error(
        `Failed to read workspace preset for '${workspaceId}': ${response.status()} ${await response.text()}`
      );
    }
    const body = await response.json();
    const raw = body.preset as unknown;
    if (typeof raw === 'string') {
      return raw as WorkspacePresetName;
    }
    if (raw && typeof raw === 'object') {
      const blob = raw as { name?: string; tier?: string };
      return (blob.name ?? blob.tier) as WorkspacePresetName;
    }
    throw new Error(
      `Workspace '${workspaceId}' has no usable preset field: ${JSON.stringify(raw)}`
    );
  } finally {
    await ctx.dispose();
  }
}

/**
 * Name markers that identify API keys created by the E2E test suite.
 * Only keys whose name contains one of these substrings are eligible for
 * automatic cleanup — real/manually-created keys are never touched.
 */
const E2E_API_KEY_MARKERS = [
  'E2E',
  'REQ129',
  'REQ-129',
  'REQ134',
  'REQ-134',
  'REQ-127',
  'MCP-REQ',
  'MCP test key',
  'UI-REQ',
  'Hermes-',
];

/**
 * Revoke stale *E2E-test-created* API keys for the authenticated user.
 *
 * The backend enforces a hard cap of 10 *active* API keys per user
 * (VALIDATION_ERROR "User already has the maximum of 10 active API keys.").
 * The API-key E2E tests create fresh keys in their `beforeAll` hooks but never
 * clean them up, so across repeated runs the active-key count climbs until the
 * cap is hit. Once capped, `POST /api/v1/api-keys/` returns 400 and the created
 * key id / plaintext becomes undefined — which cascades into non-deterministic
 * failures in any test that depends on that key (REQ-129 MCP tools/list,
 * REQ-134 list/retrieve).
 *
 * Calling this in a `beforeAll` before creating new keys keeps the active-key
 * count under the cap. Cleanup is scoped by name marker: only keys created by
 * the E2E suite (see {@link E2E_API_KEY_MARKERS}) are revoked — user-owned or
 * manually-created keys are left untouched. Revoking (DELETE) marks a key
 * inactive, which frees a slot against the cap.
 *
 * Pagination (fix F2, deliverable 5): the list request has to walk every page.
 * DELETE only *soft*-revokes a key, so rows accumulate forever (287 rows were
 * observed on a developer database) while `GET /api/v1/api-keys/` keeps its
 * default page size of 25 — and those rows are ordered such that the soft-
 * revoked ones come first, so the single unpaged request only ever saw rows
 * that were already inactive and revoked nothing. The active keys sat beyond
 * page 1 and kept climbing towards the cap. This now requests the documented
 * maximum (`page_size=100`) and follows `next`, the same walk
 * {@link getWorkspaceId} already uses for its list.
 */
export async function revokeAllApiKeys(token: string): Promise<void> {
  const ctx = await request.newContext({ baseURL: BASE_URL });
  try {
    const keys: Array<{ id: string; name?: string; revoked?: boolean }> = [];
    const visited = new Set<string>();
    let url: string | null = '/api/v1/api-keys/';
    let params: Record<string, string> | undefined = { page_size: '100' };
    while (url && !visited.has(url)) {
      visited.add(url);
      const response = params
        ? await ctx.get(url, { headers: { Authorization: `Bearer ${token}` }, params })
        : await ctx.get(url, { headers: { Authorization: `Bearer ${token}` } });
      if (!response.ok()) {
        return; // listing unavailable — nothing this function can meaningfully do
      }
      const body = await response.json();
      const page: Array<{ id: string; name?: string; revoked?: boolean }> = Array.isArray(
        body
      )
        ? body
        : body.results ?? [];
      keys.push(...page);
      // `next` carries its own query string, so the follow-up requests send no params.
      url = Array.isArray(body) ? null : (body.next ?? null);
      params = undefined;
    }
    for (const key of keys) {
      if (key.revoked) {
        continue; // already inactive — does not count against the cap
      }
      const name = key.name ?? '';
      const isE2eKey = E2E_API_KEY_MARKERS.some((marker) => name.includes(marker));
      if (!isE2eKey) {
        continue; // not created by the E2E suite — never touch it
      }
      await assertWriteOk(
        await ctx.delete(`/api/v1/api-keys/${key.id}/`, {
          headers: { Authorization: `Bearer ${token}` },
        }),
        'DELETE',
        'revoke leftover E2E API key'
      );
    }
  } finally {
    await ctx.dispose();
  }
}

// ---------------------------------------------------------------------------
// Seeded workspace ID — matches what seed_demo creates for the demo tenant.
// Resolved once at module load via a synchronous env var or hardcoded fallback.
// The real value is discovered by running:
//   docker-compose exec backend python manage.py shell -c "..."
// and captured here as a constant so API tests can use it without async setup.
// ---------------------------------------------------------------------------
export const SEEDED_WORKSPACE_ID = '6d20f0b9-d2cf-46a0-b916-79f8b417210f';
