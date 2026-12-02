// Visual regression baseline (docs/GESAMTTEST_BERICHT_2026-08-21.md §9.8).
// Real snapshot comparisons via expect(page).toHaveScreenshot(), not ad-hoc
// screenshots. To update the baseline after a deliberate UI change:
//   npx playwright test visual-regression --update-snapshots
// then re-run WITHOUT --update-snapshots and confirm it is 100% green.
import {
  test,
  expect,
  request as pwRequest,
  type Page,
  type Locator,
  type PageAssertionsToHaveScreenshotOptions,
} from '../helpers/test-base';
import { loginAsAdmin, getAuthToken, setWorkspaceId } from '../helpers/auth';
import { openInspectorTab, INSPECTOR_TEST_IDS } from '../helpers/inspector';
import fs from 'fs';
import os from 'os';
import path from 'path';

const FRONTEND_URL = process.env.FRONTEND_URL || 'http://localhost:5173';
const BACKEND_URL = process.env.BACKEND_URL || 'http://localhost:8001';

// ---------------------------------------------------------------------------
// Determinism contract (issue #2146).
//
// A screenshot is only comparable to a committed baseline when *everything*
// that can change the raster is pinned, not just the DOM. Three things were
// unpinned and are now pinned once, here, for every test in this file:
//
//  1. FONTS. The app ships self-hosted IBM Plex (src/index.tsx imports
//     @fontsource/*, tokens.css `--font-sans`). `document.fonts.ready` is not
//     awaited by `page.goto`, so a capture could land while text still
//     rendered in the `system-ui` fallback stack — a whole-page glyph
//     difference that no shift-tolerant comparison can absorb.
//     `settleVisual()` waits for it and *asserts* the family is really
//     loaded instead of silently capturing fallback text.
//
//  2. LAYOUT. A webfont swap (or a late data fetch) reflows boxes after
//     first paint. `settleVisual()` requires several consecutive
//     animation-frames with identical anchor boxes and document height, so
//     the capture cannot race the reflow.
//
//  3. PALETTE (the theme). `ThemeContext` resolves
//     `user preference (server) > tenant default (server) > localStorage >
//     built-in fallback`, i.e. the *colour* tokens come from a per-user
//     server-side preference. On a shared dev/CI stack that preference is
//     owned by whoever last clicked a theme swatch in the UI, which silently
//     re-colours every baseline (`--color-primary` for buttons/links is the
//     visible part). Every committed baseline was rendered with the built-in
//     `default` palette in `light` mode, so `pinVisualTheme()` stubs the two
//     resolution endpoints to exactly that and seeds the same values into
//     localStorage for the pre-auth first paint. This is a test-side pin of a
//     configurable app setting — the app itself is untouched.
//
// `reducedMotion` and the CSS animation/caret freeze in beforeEach stay as
// they were; `expectStableScreenshot()` is the single funnel that applies
// font+layout settling before every capture.
// ---------------------------------------------------------------------------

/** Theme the committed baselines were rendered with (ThemeContext resolves
 * `default` + `light`; both server levels must answer "unset" for that). */
const VISUAL_THEME = { palette_key: null, mode: 'light' } as const;

const THEME_RESOLUTION_ROUTES =
  /\/api\/v1\/(?:users\/me\/theme-preference|system\/theme-default)\/?$/;

/**
 * Pin the theme resolution to the baselines' palette. Read-only: only the two
 * GET endpoints are stubbed, writes (a test changing the theme) pass through.
 */
async function pinVisualTheme(page: Page): Promise<void> {
  await page.route(THEME_RESOLUTION_ROUTES, (route) => {
    if (route.request().method() !== 'GET') return route.continue();
    return route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify(VISUAL_THEME),
    });
  });
}

/**
 * Wait until the text is rendered with the real webfont and the layout has
 * stopped moving. Throws a diagnosable error instead of capturing a frame
 * that no baseline can match.
 */
async function settleVisual(page: Page): Promise<void> {
  // (1) webfonts loaded and actually applied.
  await page.evaluate(() => document.fonts.ready);
  const fonts = await page.evaluate(() => ({
    status: document.fonts.status,
    family: getComputedStyle(document.body).fontFamily,
    plexSansAvailable: document.fonts.check('16px "IBM Plex Sans"'),
  }));
  if (fonts.status !== 'loaded' || !fonts.plexSansAvailable) {
    throw new Error(
      `visual-regression: webfont not usable for capture (status="${fonts.status}", ` +
        `body font-family="${fonts.family}", IBM Plex Sans available=${fonts.plexSansAvailable}). ` +
        'A capture here would diff the system-ui fallback against a webfont baseline.'
    );
  }

  // (2) layout stability: N consecutive identical anchor boxes + document
  // height. Guards against a late font swap or a data-driven reflow between
  // "page looks done" and "screenshot is taken".
  await page.evaluate(async () => {
    const anchors = Array.from(
      document.querySelectorAll<HTMLElement>('nav, main[role="main"], h1, form, table')
    ).slice(0, 8);
    const signature = (): string =>
      anchors
        .map((el) => {
          const r = el.getBoundingClientRect();
          return `${r.x.toFixed(1)},${r.y.toFixed(1)},${r.width.toFixed(1)},${r.height.toFixed(1)}`;
        })
        .join('|') + `||${document.documentElement.scrollHeight}`;
    const nextFrame = (): Promise<void> =>
      new Promise((resolve) => requestAnimationFrame(() => resolve()));

    let previous = signature();
    let stableFrames = 0;
    for (let frame = 0; frame < 90 && stableFrames < 3; frame++) {
      await nextFrame();
      const current = signature();
      stableFrames = current === previous ? stableFrames + 1 : 0;
      previous = current;
    }
    if (stableFrames < 3) {
      throw new Error('visual-regression: layout did not stabilise within 90 frames');
    }
  });
}

/** The one capture funnel: settle first, then compare (masks/ratios from the
 * caller are passed through unchanged). */
async function expectStableScreenshot(
  page: Page,
  name: string,
  options?: PageAssertionsToHaveScreenshotOptions
): Promise<void> {
  await settleVisual(page);
  await expect(page).toHaveScreenshot(name, options);
}

// ---------------------------------------------------------------------------
// Baseline ownership & churn scope — Task 11 (Schnitt 4b).
//
// Owner of every screenshot baseline in this spec: `e2e-tester` (named on each
// test via the `owner` annotation pushed in beforeEach below).
//
// Deliberate churn scope for the trace-footer/tree-width/drawer slices (the
// ~14 baselines called out in the plan). A baseline is only refreshed after a
// deliberate review against a running stack — never overwritten blindly:
//   - 8 editor hosts: needs, requirements, adrs, risks, issues, testcases,
//     goals, architecture (new horizontal trace footer + per-module tree width)
//   - modal: dialog-requirement-create (footer in the modal stacking context)
//   - /traceability + /impact: impact column removed, on-demand drawer instead
//   - mobile: footer back bar + inspector sheet (mobile-sheets.spec.ts captures
//     its own screenshots; none are committed without review)
//   - route-icds (sibling of the architecture/requirements tree views)
//
// In this planning worktree no ReqogniLoom stack is running, so the PNGs are
// intentionally LEFT UNTOUCHED. Regenerate with:
//   npx playwright test visual-regression --update-snapshots
// and re-run without the flag before any baseline is accepted.
// ---------------------------------------------------------------------------
const VISUAL_BASELINE_OWNER = 'e2e-tester';

// ---------------------------------------------------------------------------
// All 24 top-level routes from SidebarNavigation.tsx's NAV_ITEMS (kept in the
// same order/slugs as the pre-existing e2e/design-audit.js ad-hoc audit list,
// so findings from both tools stay easy to cross-reference).
// ---------------------------------------------------------------------------
const ROUTES: Array<[string, string]> = [
  ['dashboard', '/'],
  ['goals', '/goals'],
  ['metrics', '/metrics'],
  ['interviews', '/interviews'],
  ['needs', '/needs'],
  ['requirements', '/requirements'],
  ['adrs', '/adrs'],
  ['risks', '/risks'],
  ['issues', '/issues'],
  ['glossary', '/glossary'],
  ['architecture', '/architecture'],
  ['traceability', '/traceability'],
  ['impact', '/impact'],
  ['icds', '/icds'],
  ['diagrams', '/diagrams'],
  ['testcases', '/testcases'],
  ['test-runs', '/test-runs'],
  ['baselines', '/baselines'],
  ['reviews', '/reviews'],
  ['import', '/import'],
  ['workflows', '/workflows'],
  ['audit', '/audit'],
  ['settings', '/settings'],
  ['system-settings', '/system-settings'],
];

// A brand-new, dedicated workspace (not the populated "Zahnbürste"/demo
// workspace, and not the shared SEEDED_WORKSPACE_ID other specs mutate) so
// the baseline never drifts from unrelated data growth. Created once via API
// with the 'extended' preset so every gated route (baselines, reviews, ...)
// renders its real (empty-state) UI instead of a preset-disabled notice.
let ISOLATED_WORKSPACE_ID: string;

test.beforeAll(async () => {
  const token = await getAuthToken();
  const ctx = await pwRequest.newContext({ baseURL: BACKEND_URL });
  const wsName = `e2e-visual-regression-${Date.now()}`;
  const response = await ctx.post('/api/v1/workspaces/', {
    headers: { Authorization: `Bearer ${token}` },
    data: {
      name: wsName,
      preset: 'extended',
      terminology_profile: 'se_mode',
      language: 'en',
    },
  });
  if (!response.ok()) {
    throw new Error(`Failed to create isolated visual-regression workspace: ${response.status()} ${await response.text()}`);
  }
  const body = await response.json();
  ISOLATED_WORKSPACE_ID = body.id as string;
  await ctx.dispose();
});

test.beforeEach(async ({ page }) => {
  // Name the baseline owner on every screenshot test (Task 11). This is test
  // metadata only; it does not alter what is captured or compared.
  test.info().annotations.push({ type: 'owner', description: VISUAL_BASELINE_OWNER });

  // Disable CSS animations/transitions + native caret blink before any app
  // script runs, and on every subsequent navigation (addInitScript re-runs
  // per document). Playwright's toHaveScreenshot already freezes CSS
  // animations/transitions to their end state by default ("animations:
  // disabled") — this additionally covers JS-timer-driven restarts and the
  // native text-cursor blink, which that built-in does not touch.
  await page.emulateMedia({ reducedMotion: 'reduce' });
  await page.addInitScript(() => {
    // Seed the pinned visual-test theme before any app script runs: the first
    // paint uses it (no dark->light flash) and ThemeContext keeps it until the
    // stubbed resolution endpoints answer (see pinVisualTheme). Guarded because
    // storage can be unavailable in hardened browser configs.
    try {
      localStorage.setItem('reqflow-theme-palette', 'default');
      localStorage.setItem('reqflow-theme-mode', 'light');
    } catch {
      /* storage lockout: the stubbed endpoints still pin the theme */
    }
    const install = (): void => {
      const style = document.createElement('style');
      style.setAttribute('data-e2e-visual-freeze', 'true');
      style.textContent = `
        *, *::before, *::after {
          animation-duration: 0s !important;
          animation-delay: 0s !important;
          transition-duration: 0s !important;
          transition-delay: 0s !important;
          scroll-behavior: auto !important;
        }
        input, textarea, [contenteditable="true"] {
          caret-color: transparent !important;
        }
        /*
         * The Dashboard's workspace-list is tenant-wide, not scoped to this
         * spec's isolated workspace (see the "dashboard route" test below) —
         * its real DOM height therefore depends on how many workspaces this
         * shared environment has accumulated across every prior E2E run ever
         * executed against it (observed: 3 on a fresh CI DB, 53+ on a
         * long-lived local dev stack). Even though the container itself is
         * masked (solid overlay) in the two tests that reference it, an
         * *unbounded* mask still changes the screenshot: a taller container
         * pushes the mask rectangle's bottom edge further down (or off-page
         * entirely for the viewport-clipped dashboard shot, or inflates the
         * total document height for the full-page create-workspace-modal
         * shot), which is exactly what caused both tests to fail with
         * ~40-46% pixel diffs regardless of which environment generated the
         * baseline. Capping the container to a fixed height makes the
         * masked rectangle's geometry constant no matter how many
         * workspaces exist, so only the actually-interesting chrome around
         * it (header, sidebar, dialog) is under test.
         */
        [data-testid="workspace-list"] {
          max-height: 240px !important;
          overflow: hidden !important;
        }
      `;
      document.head.appendChild(style);
    };
    // `addInitScript` runs via CDP's Page.addScriptToEvaluateOnNewDocument,
    // i.e. before the HTML parser has produced ANY nodes — `document.head`
    // (and `document.documentElement`) are still `null` at this point, so
    // appending synchronously throws and is silently swallowed by
    // Playwright (this had been true of the pre-existing animation/caret
    // freeze rules too; nobody had noticed because Playwright's own
    // built-in "animations: disabled" already covers the common case).
    // Defer to DOMContentLoaded, which — for a Vite/ESM app whose bundle
    // scripts are deferred `type="module"` — still fires well before React
    // renders anything, so this remains effectively as early as intended.
    if (document.head) {
      install();
    } else {
      document.addEventListener('DOMContentLoaded', install, { once: true });
    }
  });

  await pinVisualTheme(page);
  await setWorkspaceId(page, ISOLATED_WORKSPACE_ID);
  await loginAsAdmin(page);
});

/**
 * Locators masked out (solid overlay, layout untouched) on every screenshot:
 * build/version indicator (deployed commit, changes every deploy), any native
 * <time> element, and the SE-metrics "Last update" timestamp (rendered as a
 * plain <span>, so the `time` selector alone does not catch it — it reflects
 * the current computation time and drifts on every run).
 */
function volatileMasks(page: Page): Locator[] {
  return [
    page.locator('[data-testid="build-version-indicator"]'),
    page.locator('time'),
    page.locator('[data-testid="metric-last-update"]'),
    // The /metrics scope footer prints "Timeframe: P30D · Workspace: <uuid>".
    // The visual spec runs in an isolated workspace created fresh by this very
    // run, so that UUID differs on every execution and can never match a
    // committed baseline (the same class of volatility the dashboard's
    // workspace-list mask handles).
    page.locator('[data-testid="metrics-scope-footer"]'),
    // The KPI tiles themselves print *computed* values ("Not calculated" vs a
    // number, a red vs green status dot). Which state a workspace is in depends
    // on whether the SE-metrics rollup has run by the time the screenshot is
    // taken, which is not deterministic across runs (observed drift 0.05 and
    // 0.08 two runs apart on the same commit). Mask the volatile values while
    // the surrounding chrome (header, filter, refresh, sidebar) stays covered;
    // the tile *layout* is regression-tested at unit level in
    // src/test/responsive-card-grids.test.ts and MetricsDashboard.test.tsx.
    page.locator('[data-testid="metrics-tile-grid"]'),
  ];
}

async function gotoAndSettle(page: Page, route: string): Promise<void> {
  await page.goto(`${FRONTEND_URL}${route}`, { waitUntil: 'domcontentloaded' });
  // Lazy-loaded route chunks render a Suspense fallback first — wait for it
  // to be gone rather than a fixed sleep.
  await expect(page.locator('[data-testid="route-suspense-fallback"]')).toHaveCount(0, { timeout: 15000 });
  await expect(page.locator('main[role="main"]')).toBeVisible({ timeout: 10000 });
  await page.waitForLoadState('networkidle', { timeout: 15000 }).catch(() => {
    // Some routes keep a long-poll/websocket-ish connection open; the
    // Suspense-fallback + main-visible waits above are the real gate.
  });
}

test.describe('[VISUAL] Route screenshots (isolated empty workspace)', () => {
  for (const [slug, route] of ROUTES) {
    if (slug === 'dashboard') {
      // The dashboard lists ALL workspaces for the tenant (DashboardViews.tsx
      // -> useDashboardData), not just the isolated one — it is not scoped
      // by active-workspace selection. Across repeated E2E-suite runs this
      // list grows without bound (3 to 50+ workspaces observed across CI
      // and local dev runs), so a full-page screenshot of it can never be
      // stable: new cards grow the container's real DOM height even though
      // it is masked, which shifts the mask rectangle's geometry and fails
      // the pixel diff regardless of environment. Mitigation: clip to the
      // viewport (fullPage: false, constant image dimensions), cap the
      // container's height via the beforeEach CSS injection so its mask
      // footprint is constant too, and mask the count text next to it — so
      // the route chrome (header, sidebar, nav) is still regression-tested
      // while the volatile card list/count never affect the diff.
      test(`[VISUAL] ${slug} route renders consistently`, async ({ page }) => {
        await gotoAndSettle(page, route);
        await expect(page.locator('[data-testid="workspace-list"]')).toBeVisible({ timeout: 10000 });
        await expectStableScreenshot(page, `route-${slug}.png`, {
          fullPage: false,
          // page-header-count renders "N workspace(s) available." — same
          // tenant-wide, ever-growing count as workspace-list (see the CSS
          // cap in beforeEach), so it is masked here too rather than only
          // in the generic volatileMasks() used by every other route.
          mask: [
            ...volatileMasks(page),
            page.locator('[data-testid="workspace-list"]'),
            page.locator('[data-testid="page-header-count"]'),
            // Issue #2131: the KPI strip reports TENANT-wide totals
            // (open requirements/issues/CRs across every workspace), so its
            // numbers grow with unrelated E2E-created artifacts exactly like
            // the card list above. Mask the strip; its presence and geometry
            // stay covered by the snapshot's unmasked chrome.
            page.locator('[data-testid="dashboard-stats-bar"]'),
          ],
          // Residual anti-aliasing/font-rendering variance across CI runs,
          // see the comment above (this route can never be pixel-perfect
          // stable). The global default is now 0.04 too (main run
          // 34635050759 showed other routes drifting ~0.03); kept explicit
          // here to document the worst case.
          maxDiffPixelRatio: 0.04,
        });
      });
      continue;
    }

    test(`[VISUAL] ${slug} route renders consistently`, async ({ page }) => {
      await gotoAndSettle(page, route);
      await expectStableScreenshot(page, `route-${slug}.png`, {
        fullPage: true,
        mask: volatileMasks(page),
      });
    });
  }
});

test.describe('[VISUAL] Dialog screenshots', () => {
  test('[VISUAL] requirement create quick-form dialog', async ({ page }) => {
    await gotoAndSettle(page, '/requirements');
    await page.locator('[data-testid="create-req-btn"]').click();
    await expect(page.locator('[data-testid="req-new-title-input"]')).toBeVisible({ timeout: 10000 });
    await expectStableScreenshot(page, 'dialog-requirement-create.png', {
      fullPage: true,
      mask: volatileMasks(page),
    });
  });

  test('[VISUAL] create workspace modal dialog', async ({ page }) => {
    await gotoAndSettle(page, '/');
    await expect(page.locator('[data-testid="create-workspace-btn"]')).toBeVisible({ timeout: 10000 });
    await page.locator('[data-testid="create-workspace-btn"]').click();
    await expect(page.locator('[data-testid="create-workspace-modal"]')).toBeVisible({ timeout: 5000 });
    await expectStableScreenshot(page, 'dialog-workspace-create.png', {
      fullPage: true,
      // The dashboard behind the modal overlay is the same tenant-wide,
      // ever-growing workspace list (+ its "N workspace(s) available."
      // count) as the dashboard route test above — mask both so the modal
      // itself is the only thing under test.
      mask: [
        ...volatileMasks(page),
        page.locator('[data-testid="workspace-list"]'),
        page.locator('[data-testid="page-header-count"]'),
        // Issue #2131: tenant-wide KPI totals behind the overlay — same
        // volatility as the card list, see the dashboard route test above.
        page.locator('[data-testid="dashboard-stats-bar"]'),
      ],
    });
  });

  test('[VISUAL] csv import panel — initial (no file selected)', async ({ page }) => {
    await gotoAndSettle(page, '/import');
    await expect(page.locator('[data-testid="csv-import-page"]')).toBeVisible({ timeout: 10000 });
    await expectStableScreenshot(page, 'dialog-csv-import-initial.png', {
      fullPage: true,
      mask: volatileMasks(page),
    });
  });

  test('[VISUAL] csv import panel — file selected', async ({ page }) => {
    await gotoAndSettle(page, '/import');
    await expect(page.locator('[data-testid="csv-import-page"]')).toBeVisible({ timeout: 10000 });

    const tmpDir = os.tmpdir();
    const csvPath = path.join(tmpDir, 'e2e-visual-regression-fixture.csv');
    fs.writeFileSync(
      csvPath,
      'title,description,category,status\nVisual Regression Fixture Req,Deterministic fixture row,functional,draft\n',
      'utf-8'
    );
    try {
      await page.locator('[data-testid="csv-file-input"]').setInputFiles(csvPath);
      await expect(page.locator('[data-testid="csv-drop-zone"]')).toContainText('e2e-visual-regression-fixture.csv');
      await expectStableScreenshot(page, 'dialog-csv-import-file-selected.png', {
        fullPage: true,
        mask: volatileMasks(page),
      });
    } finally {
      fs.unlinkSync(csvPath);
    }
  });

  test('[VISUAL] trace link create dialog', async ({ page }) => {
    // RequirementEditors uses its own older inline ReqTraceLinkPanel (no
    // modal) — the unified CreateTraceLinkDialog (data-testid
    // "create-trace-link-dialog") only exists in the shared TraceLinkPanel,
    // which is used by Adr/Architecture/Issue/Need/Risk editors instead.
    // Risks is the simplest of those quick-create flows.
    await gotoAndSettle(page, '/risks');
    await page.locator('[data-testid="create-risk-btn"]').click();
    // Save is disabled until a title is entered.
    await page.locator('[data-testid="risk-new-title-input"]').fill('Visual Regression Fixture Risk');
    await page.locator('[data-testid="risk-new-save-btn"]').click();

    // #1762 M2: the trace-link panel now lives in the inspector's Links tab.
    // #1827: the risk route still mounts the stacked `TraceLinkPanel` in the
    // detail form (it owns delete), so this testid exists twice on the page.
    // Target the tab's button explicitly — scoping keeps the locator strict
    // and points at the surface this test is about.
    await openInspectorTab(page, 'links');
    const openTraceLinkDialog = page
      .getByTestId(INSPECTOR_TEST_IDS.panel('links'))
      .locator('[data-testid="trace-link-panel-open-dialog"]');
    await expect(openTraceLinkDialog).toBeVisible({ timeout: 10000 });
    await openTraceLinkDialog.click();
    await expect(page.locator('[data-testid="create-trace-link-dialog"]')).toBeVisible({ timeout: 5000 });
    await expectStableScreenshot(page, 'dialog-trace-link-create.png', {
      fullPage: true,
      mask: volatileMasks(page),
    });
  });
});
