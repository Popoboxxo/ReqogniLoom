/**
 * The suite's shared `test` — `@playwright/test` plus the session keeper.
 *
 * Every spec imports `test`/`expect` from here instead of `@playwright/test`:
 *
 * ```ts
 * import { test, expect } from '../helpers/test-base';
 * ```
 *
 * Everything from `@playwright/test` (`expect`, `request`, `defineConfig`,
 * `devices`, the `Page`/`Route`/`APIRequestContext` types, …) is re-exported
 * unchanged, so the swap is a one-specifier change per file and no spec had to
 * be rewritten. The only behavioural difference is the auto-use fixture below.
 *
 * WHY A SHARED BASE RATHER THAN `loginAsAdmin()` PER SPEC
 * ------------------------------------------------------
 * The cookie jar in `use: { storageState }` is a *snapshot*; its access token
 * expires after `AUTH_JWT_TTL_SECONDS`. `helpers/session-keeper.ts` explains why
 * the SPA's own silent refresh cannot heal that in a shared jar (single-use
 * refresh token -> reuse detection -> the whole family is revoked). The keeper
 * probes each context once and re-logs-in at the HTTP level only when the
 * snapshot is dead, so a long run never turns into a per-test UI login.
 *
 * Opt-out specs keep working untouched: a context seeded with
 * `test.use({ storageState: { cookies: [], origins: [] } })` carries no session
 * cookie, the keeper returns immediately (`action: 'skipped'`) and
 * `loginAsAdmin()` still drives the real UI login there.
 */
import { test as base } from '@playwright/test';
import { TEST_USER } from './auth';
import { ensureSession } from './session-keeper';

// Re-export the entire Playwright test API; the explicit `test` below wins over
// the star-exported one, so consumers get the extended fixture set.
export * from '@playwright/test';

export const test = base.extend<{ sessionKeeper: void }>({
  /**
   * Auto-use: runs before every test body, after the context has been created
   * from the project's `storageState`.
   *
   * Cost when the session is valid: one `GET /api/v1/auth/me/` request. No page
   * load, no reload, no assertion change.
   *
   * `E2E_SESSION_KEEPER=0` disables the probe (diagnostics only — it exists so
   * the keeper's effect can be measured against a run without it; a normal run
   * never sets it).
   */
  sessionKeeper: [
    async ({ context }, use) => {
      if (process.env.E2E_SESSION_KEEPER !== '0') {
        await ensureSession(context, TEST_USER);
      }
      await use();
    },
    { auto: true },
  ],
});
