import { defineConfig, devices } from '@playwright/test';
import { AUTH_STORAGE_STATE_PATH } from './helpers/auth-storage';

/**
 * Cookie jar captured ONCE per `playwright test` invocation by the `auth-setup`
 * project (`tests/auth.setup.ts` -> `helpers/auth-storage.ts`) and replayed into
 * every browser project via `use.storageState`.
 *
 * Why: every spec used to drive the login form (`loginAsAdmin`), i.e. ~620 UI
 * logins per full run, each a page load + form fill + password hash + redirect,
 * all against the rate-limited `POST /api/v1/auth/login/`
 * (`LOGIN_THROTTLE_RATE`, default 10/min). A full run therefore both cost time
 * and competed for the login throttle.
 *
 * The path comes from `helpers/auth-storage.ts` so there is exactly ONE
 * definition: a local sharded run (`scripts/e2e-sharded.sh`) sets
 * `E2E_AUTH_STORAGE_STATE` per shard, because N concurrent invocations that
 * share one file overwrite the jar each other is replaying.
 *
 * The file is a run artefact: `e2e/.auth/` is gitignored. Path is absolute on
 * purpose so it does not depend on the process working directory.
 */
const AUTH_STORAGE_STATE = AUTH_STORAGE_STATE_PATH;

export default defineConfig({
  timeout: 60000,
  // GH-682: hard ceiling for the whole shard run.
  //
  // The `e2e` job in .github/workflows/playwright.yml has a job-level
  // `timeout-minutes` budget. When the test run overruns it, GitHub *cancels*
  // the job — which kills the `if: always()` "Upload Playwright report" step
  // too, so the run produces no HTML report, no traces and no screenshots.
  // That is what turned a handful of broken tests into "no E2E visibility on
  // main at all" (run 32472920554: shard 2 cancelled after 20m, and the run's
  // artifact list contains reports 1/3/4 but nothing for shard 2).
  //
  // `globalTimeout` makes Playwright stop itself *before* the job cap, so the
  // reporter still finalises and the artifact still uploads. Sizing: the
  // pre-test setup steps (pip install + migrate + seed + playwright install +
  // docker build) cost ~5-8 min, the slowest shard's test phase is currently
  // ~4 min, and the job cap is 25 min — 10 min leaves headroom on both sides.
  globalTimeout: process.env.CI ? 10 * 60 * 1000 : undefined,
  expect: {
    timeout: 15000,
    // Visual regression (visual-regression.spec.ts): tolerate minor
    // font-rendering/anti-aliasing noise across machines/CI runners instead
    // of failing on single-pixel differences. `animations: 'disabled'` is
    // already Playwright's default for toHaveScreenshot (finishes/cancels
    // CSS animations+transitions before capture).
    //
    // Raised 0.02 -> 0.04 after main run 34635050759: the same UI that was
    // green two hours earlier failed three route/dialog snapshots at ratio
    // 0.03 (route-impact, route-metrics, dialog-requirement-create) with no
    // structural change — pure cross-runner AA drift. 0.04 matches the
    // worst-case route (dashboard) precedent below.
    toHaveScreenshot: { maxDiffPixelRatio: 0.04 },
  },
  testDir: './tests',
  // Issue #947: verify the bootstrap preconditions once per run (stack up,
  // `seed_demo` present, global attribute definitions bootstrapped) so a
  // missing seed fails with one actionable message instead of cascading into
  // dozens of "No global attribute definition ..." / navigation-timeout
  // failures. See helpers/preconditions.ts.
  globalSetup: './helpers/global-setup.ts',
  fullyParallel: false,
  forbidOnly: !!process.env.CI,
  // #2670 F5: one retry is enough to absorb a transient flake without hiding
  // a persistently broken test behind three attempts.
  retries: process.env.CI ? 1 : 0,
  workers: 1,
  reporter: [
    ['html', { outputFolder: 'playwright-report' }],
    ['json', { outputFile: 'playwright-report/results.json' }],
    ['list'],
  ],
  use: {
    baseURL: process.env.FRONTEND_URL || 'http://localhost:5173',
    // GH-682: Playwright defaults `actionTimeout`/`navigationTimeout` to 0,
    // i.e. *no* limit — a locator action that can never become actionable
    // (classic case: `.click()` on a button that stays `disabled`) silently
    // burns the entire 60s `timeout` above, then does it twice more via
    // `retries: 2`. Three minutes per test, and the reported error is the
    // useless generic "Test timeout of 60000ms exceeded" instead of naming
    // the element.
    //
    // That is exactly how GH-682 played out: `createRequirementViaQuickForm`
    // clicked `req-new-save-btn` without filling the title, and that button is
    // `disabled={isCreating || !newTitle.trim()}` (RequirementEditors.tsx).
    // All 7 tests in requirement-editor.spec.ts hung 1.0 min x 3 attempts
    // (~21 min) and blew the shard's job budget. The helper was fixed in
    // c7f18d7; these two caps stop the *next* such breakage from escalating
    // from "one red spec" to "one dead shard with no report".
    //
    // 15s matches `expect.timeout` above: one coherent budget for "an
    // interaction must resolve". Navigation gets 30s because
    // `page.goto`/`page.waitForLoadState('networkidle')` (used ~40x in the
    // suite) also inherit it and legitimately wait on a cold Vite dev server.
    // Both are still well under the 60s test timeout, so a breach fails with a
    // precise, actionable message.
    actionTimeout: 15000,
    navigationTimeout: 30000,
    trace: 'on-first-retry',
    screenshot: 'only-on-failure',
    video: 'on-first-retry',
  },
  projects: [
    // One API login per run, then the shards replay the cookie jar.
    //
    // Sharding: this project is a dependency of every browser project, so
    // Playwright runs it in full for EVERY `--shard=i/n` invocation before the
    // sharded tests start. That is the intended cost model — one login per
    // shard (~4 extra logins per CI matrix) instead of one per test.
    //
    // `testMatch` keeps it out of the browser projects: the default pattern is
    // `**/*.@(spec|test).?(c|m)[jt]s?(x)`, which does not match
    // `auth.setup.ts`.
    {
      name: 'auth-setup',
      testMatch: /auth\.setup\.ts/,
    },
    // Desktop stays the default for the four existing CI shards. Mobile
    // smoke tests are tagged `@mobile` and run only in the two device
    // projects (the dedicated fifth CI shard) — see mobile-smoke.spec.ts.
    {
      name: 'chromium',
      dependencies: ['auth-setup'],
      use: { ...devices['Desktop Chrome'], storageState: AUTH_STORAGE_STATE },
      grepInvert: /@mobile/,
    },
    {
      name: 'mobile-chrome',
      dependencies: ['auth-setup'],
      use: { ...devices['Pixel 7'], storageState: AUTH_STORAGE_STATE },
      grep: /@mobile/,
    },
    {
      name: 'mobile-safari',
      dependencies: ['auth-setup'],
      // CI installs Chromium only (`npx playwright install --with-deps
      // chromium`), so keep the iPhone 13 viewport/UA emulation but force the
      // installed browser. iOS is emulated, not real Safari (documented limit).
      use: {
        ...devices['iPhone 13'],
        browserName: 'chromium',
        storageState: AUTH_STORAGE_STATE,
      },
      grep: /@mobile/,
    },
  ],
});
