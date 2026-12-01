/**
 * Automated accessibility gate — Phase 6 step 8 of
 * `docs/plans/Archive/2026-10-15-frontend-audit-fixes.md` (§Phase 6, "Entscheidung 2",
 * §Tooling-Lücken, §Phase 8 step 5), expanded for S3.3 / A11Y-002.
 *
 * Before this spec the repo had axe-core only as a *manual* script
 * (`e2e/a11y-followup.js`, invoked via `node`, deliberately "NOT part of the
 * Playwright test suite") plus the `eslint-plugin-jsx-a11y` lint rules — i.e.
 * no automated axe gate in CI. This spec wires `@axe-core/playwright` into the
 * Playwright runner.
 *
 * A11Y-002 expansion (deep-dive audit 2026-11-16): the original gate scanned
 * only three states (nav shell, one dialog, one ArtifactForm). It now also
 * sweeps the 24 curated top-level routes from `visual-regression.spec.ts:21-46`
 * across all five themes, checks 320px reflow (WCAG 1.4.10) and checks keyboard
 * order / trap / Escape / focus restore (2.1.1, 2.4.3, 2.4.11). The expanded
 * matrix is tagged `@a11y` and runs in its own CI shard, so it never starves
 * the four desktop shards of their 10-minute global budget.
 *
 * Nearest requirement: REQ-056 (Accessibility-Basisabsicherung).
 *
 * Assertion policy (UNCHANGED by A11Y-002)
 * ----------------------------------------
 * The gate fails on `serious` and `critical` violations only; `moderate` and
 * `minor` findings are attached to the test as JSON but do not fail the run.
 * This is deliberate: moderate/minor are triaged as attachments, NOT promoted
 * to blocking (the deep-dive finding A11Y-003..006 stays an attachment trail).
 *
 * `KNOWN_EXEMPT_RULES` is intentionally EMPTY. It is the escape hatch for a
 * legitimate blocking finding that is tracked elsewhere: add
 * `{ rule: '<axe-rule-id>', reason: '<why>', ref: '#NNN' }`. Do not add an entry
 * just to make the gate green — fix the violation or file an issue first.
 *
 * Honesty note on themes
 * ----------------------
 * `ThemeProvider` re-resolves the theme from the *server* preference after an
 * authenticated mount and overwrites localStorage (ThemeContext.tsx:144-179).
 * Writing `localStorage['reqflow-theme']` alone — the a11y-followup.js:151,305
 * precedent — is therefore NOT enough: all five "themes" would silently scan
 * the server default. `setTheme()` below writes the localStorage keys (legacy
 * + split) AND the per-user preference through the real REST endpoint, then
 * ASSERTS the applied `data-theme`. A theme that cannot be applied fails loudly
 * instead of producing a fake green matrix.
 *
 * Manual screen-reader testing is documented in
 * `docs/audit/2026-11-16-a11y-manual-protocol.md` and is explicitly PENDING —
 * an automated axe gate is not a WCAG conformance certificate.
 */
import {
  test,
  expect,
  request as pwRequest,
  type Page,
  type TestInfo,
} from '@playwright/test';
import AxeBuilder from '@axe-core/playwright';
import {
  loginAsAdmin,
  setWorkspaceId,
  getAuthToken,
  SEEDED_WORKSPACE_ID,
} from '../helpers/auth';

const FRONTEND_URL = process.env.FRONTEND_URL || 'http://localhost:5173';
const BACKEND_URL = process.env.BACKEND_URL || 'http://localhost:8001';

/**
 * WCAG tag set: WCAG 2.0 A + AA, WCAG 2.1 AA and WCAG 2.2 AA. Kept exactly as
 * before — `wcag22aa` is already present (it was never the gap A11Y-002 named,
 * the gap was 3 states × 1 theme). `best-practice` is deliberately excluded:
 * this is a WCAG conformance gate, not a style linter.
 */
const AXE_TAGS = ['wcag2a', 'wcag2aa', 'wcag21aa', 'wcag22aa'];

/** axe impact levels this gate treats as release-blocking. */
const BLOCKING_IMPACTS = new Set(['serious', 'critical']);

/** Deliberately empty — see the file header. */
const KNOWN_EXEMPT_RULES: Array<{ rule: string; reason: string; ref: string }> = [];

/**
 * The 24 top-level routes from `SidebarNavigation.tsx::NAV_ITEMS`, copied
 * verbatim (same order/slugs) from `visual-regression.spec.ts:21-46` so the
 * a11y sweep and the screenshot baseline cover the identical surface.
 */
const CURATED_ROUTES: Array<[string, string]> = [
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
  // Plan S6.13: the CR detail route is dynamic, so the sweep exercises it
  // without a fixture — the view renders its `not-found` state (still the real
  // shell, header and EmptyState). A populated CR scan belongs to the E2E
  // slice (S6.15), which can seed one.
  ['change-request-detail', '/change-requests/00000000-0000-0000-0000-000000000000'],
  ['import', '/import'],
  ['workflows', '/workflows'],
  ['audit', '/audit'],
  ['settings', '/settings'],
  ['system-settings', '/system-settings'],
];

interface ThemeDef {
  /** Value written into the legacy `reqflow-theme` localStorage key. */
  id: string;
  /** `palette_key` accepted by PUT /api/v1/users/me/theme-preference/. */
  palette: string;
  /** Mode accepted by the same endpoint. */
  mode: 'dark' | 'light';
  /** `document.documentElement.dataset.theme` the app must end up with. */
  dataTheme: string;
}

/**
 * Five themes: the four `a11y-followup.js` variants (dark in Part A, light /
 * bauhaus / nordic / sepia in Part B). Named palettes keep a concrete mode so
 * the correct token set (`dark_tokens` vs `light_tokens`) is applied.
 */
const THEMES: ThemeDef[] = [
  { id: 'dark', palette: 'default', mode: 'dark', dataTheme: 'dark' },
  { id: 'light', palette: 'default', mode: 'light', dataTheme: 'light' },
  { id: 'bauhaus', palette: 'bauhaus', mode: 'dark', dataTheme: 'bauhaus' },
  { id: 'nordic', palette: 'nordic', mode: 'dark', dataTheme: 'nordic' },
  { id: 'sepia', palette: 'sepia', mode: 'light', dataTheme: 'sepia' },
];

/**
 * Time budget for one 24-route theme sweep — all FIVE themes (dark, light,
 * bauhaus, nordic, sepia) walk the same 24 routes. Measured warm on the dev
 * stack: dark 159.7s, light 156.3s, bauhaus 154.2s, nordic 158.0s, sepia
 * 153.4s, i.e. 153-160s — 86-89% of a 180s budget, so nothing was left for a
 * cold Vite dev server: the first sweep pays the module-graph transform and
 * overran 180s inside `AxeBuilder.analyze` while the four successors passed in
 * the same run. 240s gives ~50% headroom over the warm measurement and absorbs
 * that cold start. Shared by all five sweeps because they are one `test()`
 * body inside the `THEMES` loop. Time only — no assertion is relaxed by it.
 */
const SWEEP_BUDGET_MS = 240_000;

/**
 * Write the per-user preference through the real REST endpoint.
 *
 * `palette_key` is NOT NULL in the DB (`admin_ops/models.py:344`) even though
 * GET returns null for "no row yet" and the PUT serializer accepts null — a
 * null write therefore raises IntegrityError -> HTTP 500. The argument is
 * deliberately typed `string` (not `string | null`) so no caller can feed null
 * to the endpoint; callers with no prior value must use the built-in fallback
 * palette ("default"), which is what the frontend resolves to anyway.
 */
async function putThemePreference(
  paletteKey: string,
  mode: 'dark' | 'light'
): Promise<void> {
  const token = await getAuthToken();
  const ctx = await pwRequest.newContext({ baseURL: BACKEND_URL });
  try {
    const resp = await ctx.put('/api/v1/users/me/theme-preference/', {
      headers: { Authorization: `Bearer ${token}` },
      data: { palette_key: paletteKey, mode },
    });
    if (!resp.ok()) {
      throw new Error(
        `theme preference write failed: ${resp.status()} ${await resp.text()}`
      );
    }
  } finally {
    await ctx.dispose();
  }
}

/**
 * Wait for a route to finish its lazy-chunk + network settling, mirroring
 * `visual-regression.spec.ts::gotoAndSettle`. `networkIdleMs` is shortened for
 * the 120-scan sweep so a route holding a websocket open cannot burn 15s × 24
 * × 5; the Suspense-fallback + main-visible waits remain the real gate.
 */
async function settle(page: Page, networkIdleMs = 3000): Promise<void> {
  await expect(page.locator('[data-testid="route-suspense-fallback"]')).toHaveCount(0, {
    timeout: 15000,
  });
  await expect(page.locator('main[role="main"]')).toBeVisible({ timeout: 10000 });
  await page.waitForLoadState('networkidle', { timeout: networkIdleMs }).catch(() => {
    // Some routes keep a long-poll/websocket-ish connection open; the
    // Suspense-fallback + main-visible waits above are the real gate.
  });
}

/** Force a theme and PROVE it actually applied (no silent fallback to default). */
async function setTheme(page: Page, theme: ThemeDef): Promise<void> {
  // (a) The documented/localStorage mechanism (a11y-followup.js:151,305-306),
  //     extended to the current split keys so the pre-auth paint is already
  //     themed. This alone is not sufficient once authenticated — see (b).
  await page.evaluate((t) => {
    const ls = window.localStorage;
    ls.setItem('reqflow-theme', t.id);
    ls.setItem('reqflow-theme-palette', t.palette);
    ls.setItem('reqflow-theme-mode', t.mode);
  }, theme);

  // (b) ThemeProvider overrides localStorage from the server preference after
  //     the authenticated fetch. Force that too, through the real API.
  await putThemePreference(theme.palette, theme.mode);

  // (c) Reload so the app re-resolves, then assert the resolved attribute.
  await page.reload({ waitUntil: 'domcontentloaded' });
  await settle(page);
  await expect(page.locator('html')).toHaveAttribute('data-theme', theme.dataTheme);
}

interface AxeSummary {
  violationCounts: Record<string, number>;
  violations: Array<{
    id: string;
    impact: string | null;
    help: string;
    helpUrl: string;
    nodes: string[];
  }>;
  blocking: string[];
}

function summarize(results: Awaited<ReturnType<AxeBuilder['analyze']>>): AxeSummary {
  const exempt = new Set(KNOWN_EXEMPT_RULES.map((e) => e.rule));
  const violationCounts = results.violations.reduce<Record<string, number>>((acc, v) => {
    const key = v.impact ?? 'unknown';
    acc[key] = (acc[key] ?? 0) + 1;
    return acc;
  }, {});
  const blocking = results.violations
    .filter((v) => BLOCKING_IMPACTS.has(v.impact ?? '') && !exempt.has(v.id))
    .map(
      (v) =>
        `[${v.impact}] ${v.id} — ${v.help} :: ` +
        v.nodes.map((n) => n.target.join(' ')).join(' | ')
    );
  return {
    violationCounts,
    violations: results.violations.map((v) => ({
      id: v.id,
      impact: v.impact,
      help: v.help,
      helpUrl: v.helpUrl,
      nodes: v.nodes.map((n) => n.target.join(' ')),
    })),
    blocking,
  };
}

/**
 * Run axe over the page (optionally scoped to one component), attach the full
 * result as JSON — so moderate/minor stay visible without failing — and assert
 * that no `serious`/`critical` violation remains.
 */
async function expectNoBlockingViolations(
  page: Page,
  testInfo: TestInfo,
  context: string,
  includeSelector?: string
): Promise<void> {
  const builder = new AxeBuilder({ page }).withTags(AXE_TAGS);
  if (includeSelector) builder.include(includeSelector);

  const summary = summarize(await builder.analyze());

  await testInfo.attach(`axe-${context}`, {
    body: JSON.stringify(
      {
        context,
        scope: includeSelector ?? 'document',
        tags: AXE_TAGS,
        blockingImpacts: [...BLOCKING_IMPACTS],
        exemptRules: [...KNOWN_EXEMPT_RULES.map((e) => e.rule)],
        ...summary,
      },
      null,
      2
    ),
    contentType: 'application/json',
  });

  // One readable line per blocking violation: the failing diff names the rule,
  // its impact and the offending node instead of a bare "expected []".
  expect(summary.blocking).toEqual([]);
}

test.describe('[REQ-056] Automated axe gate (Phase 6.8) @a11y', () => {
  /** Restore the admin user's original theme preference after the sweep. */
  let originalPref: { palette_key?: string | null; mode?: string | null } | undefined;

  test.beforeAll(async () => {
    const token = await getAuthToken();
    const ctx = await pwRequest.newContext({ baseURL: BACKEND_URL });
    try {
      const resp = await ctx.get('/api/v1/users/me/theme-preference/', {
        headers: { Authorization: `Bearer ${token}` },
      });
      if (resp.ok()) originalPref = await resp.json();
    } finally {
      await ctx.dispose();
    }
  });

  test.afterAll(async () => {
    if (!originalPref) return;
    // `palette_key` is NOT NULL (admin_ops/models.py:344). When no preference
    // row existed before the sweep, GET returned `{palette_key: null, mode:
    // null}` and writing that null back produced HTTP 500 (IntegrityError),
    // which threw here, closed the browser context and cascaded into
    // "Target page, context or browser has been closed" failures across the
    // shard. There is no DELETE endpoint on UserThemePreferenceView (GET/PUT
    // only), so the cleanest achievable restore of a previously-absent row is
    // the built-in fallback "default"/dark — exactly what the frontend
    // resolves to when no preference exists. A real prior preference is
    // restored verbatim.
    const palette =
      typeof originalPref.palette_key === 'string' && originalPref.palette_key.length > 0
        ? originalPref.palette_key
        : 'default';
    await putThemePreference(palette, originalPref.mode === 'light' ? 'light' : 'dark');
  });

  test.beforeEach(async ({ page }) => {
    await setWorkspaceId(page, SEEDED_WORKSPACE_ID);
    await loginAsAdmin(page);
  });

  // -------------------------------------------------------------------------
  // The original three interactive states (unchanged assertions, A11Y-002 no
  // longer "only 3 states" once the sweep below runs).
  // -------------------------------------------------------------------------
  test('[A11Y] navigation shell has no serious/critical axe violations', async ({
    page,
  }, testInfo) => {
    await page.goto(`${FRONTEND_URL}/`, { waitUntil: 'domcontentloaded' });
    await settle(page);
    const skipLink = page.locator('[data-testid="skip-link"]');
    await expect(skipLink).toBeAttached();
    await expect(page.locator('main#main-content')).toBeVisible();

    // N2/N13 (SC 2.4.11 Focus Not Obscured): focus reveals the skip link; assert
    // it is then genuinely visible and on top, not merely present in the DOM.
    await skipLink.focus();
    await expect(skipLink).toBeVisible();
    const skipLinkBox = await skipLink.boundingBox();
    expect(skipLinkBox).not.toBeNull();
    expect(skipLinkBox!.x).toBeGreaterThanOrEqual(0);
    expect(skipLinkBox!.y).toBeGreaterThanOrEqual(0);
    const skipLinkUnobscured = await skipLink.evaluate((el) => {
      const rect = el.getBoundingClientRect();
      const topmost = document.elementFromPoint(
        rect.left + rect.width / 2,
        rect.top + rect.height / 2
      );
      return topmost === el || (topmost !== null && el.contains(topmost));
    });
    expect(skipLinkUnobscured).toBe(true);

    await expectNoBlockingViolations(page, testInfo, 'navigation-shell');
  });

  test('[A11Y] an open Dialog has no serious/critical axe violations', async ({
    page,
  }, testInfo) => {
    await page.goto(`${FRONTEND_URL}/system-settings`, { waitUntil: 'domcontentloaded' });
    await settle(page);

    await page.locator('[data-testid="system-health-open-btn"]').click();
    const dialog = page.locator('[data-testid="system-health-dialog"]');
    await expect(dialog).toBeVisible();

    await expectNoBlockingViolations(
      page,
      testInfo,
      'dialog',
      '[data-testid="system-health-dialog"]'
    );
  });

  test('[A11Y] an ArtifactForm has no serious/critical axe violations', async ({
    page,
  }, testInfo) => {
    await page.goto(`${FRONTEND_URL}/requirements`, { waitUntil: 'domcontentloaded' });
    await settle(page);

    await page.locator('[data-testid="create-req-btn"]').click();
    await page
      .locator('[data-testid="req-new-title-input"]')
      .fill(`A11Y smoke ${Date.now()}`);
    await page.locator('[data-testid="req-new-save-btn"]').click();

    // Issue #2168: the create dialog and the detail editor are two DIFFERENT
    // ArtifactForm instances, so "an ArtifactForm is visible" says nothing about
    // which one. On the one shared `artifact-form` testid this line passed while
    // the create dialog was still mounted, and the failure surfaced 15 s later
    // on the next line, as "artifact-field-title not found" — the wrong cause.
    //
    // The assertions below can only hold once the dialog is gone and the detail
    // route is mounted: the URL is the created artifact's own route, the DETAIL
    // instance is visible, and the CREATE instance plus the dialog are gone.
    await expect(page).toHaveURL(/\/requirements\/[0-9a-fA-F-]{36}$/, { timeout: 15000 });
    const form = page.locator('[data-testid="artifact-form-detail"]');
    await expect(form).toBeVisible({ timeout: 15000 });
    await expect(page.locator('[data-testid="artifact-form-create"]')).toHaveCount(0);
    await expect(page.locator('[data-testid="req-new-dialog"]')).toHaveCount(0);
    await expect(page.locator('[data-testid="artifact-field-title"]')).toBeVisible({
      timeout: 15000,
    });

    await expectNoBlockingViolations(
      page,
      testInfo,
      'artifact-form',
      '[data-testid="artifact-form-detail"]'
    );
  });

  // -------------------------------------------------------------------------
  // Issue #2124 — one <h1> per route, and a dialog whose own heading follows
  // the page's. `/traceability` was the one curated route without an <h1>
  // while its (long) first trace-link walk ran; `/interviews` is the second
  // route the issue names, via its "New Interview" picker dialog.
  // -------------------------------------------------------------------------
  test('[A11Y] /traceability keeps exactly one <h1> while it is still loading', async ({
    page,
  }) => {
    // Hold the trace-link walk open, so the assertion runs against the exact
    // state the issue reported (pre-first-page paint) instead of the settled
    // page that already had a heading.
    await page.route('**/api/v1/tracelinks**', () => {
      /* never fulfils: the request stays pending for the duration of the test */
    });

    await page.goto(`${FRONTEND_URL}/traceability`, { waitUntil: 'domcontentloaded' });
    await expect(page.locator('[data-testid="traceability-view"]')).toBeVisible({
      timeout: 15000,
    });
    // The view's own pre-first-page marker (role="status" survives any markup
    // change below it; the data-testid pins the #2104 panel when present).
    await expect(page.locator('main').getByRole('status').first()).toBeVisible({
      timeout: 15000,
    });

    const headings = page.getByRole('heading', { level: 1 });
    await expect(headings).toHaveCount(1);
    await expect(headings.first()).not.toBeEmpty();
  });

  test('[A11Y] interview dialog has an accessible name and a valid heading order', async ({
    page,
  }, testInfo) => {
    await page.goto(`${FRONTEND_URL}/interviews`, { waitUntil: 'domcontentloaded' });
    await settle(page);

    // The page owns exactly one <h1>.
    const pageHeadings = page.getByRole('heading', { level: 1 });
    await expect(pageHeadings).toHaveCount(1);

    await page.locator('[data-testid="create-interview-btn"]').click();

    // Named dialog: the name comes from `aria-labelledby` -> its own title.
    // Matched language-agnostically ("Neues Interview" / "New Interview").
    const dialog = page.getByRole('dialog', { name: /interview/i });
    await expect(dialog).toBeVisible({ timeout: 15000 });

    // The dialog's title is the next heading level after the page's <h1> —
    // no skipped level, and the dialog does not introduce a second <h1>.
    const dialogHeading = dialog.getByRole('heading', { level: 2 });
    await expect(dialogHeading).toHaveCount(1);
    await expect(dialogHeading).not.toBeEmpty();
    await expect(page.getByRole('heading', { level: 1 })).toHaveCount(1);

    // No <h3>+ inside the dialog without its <h2> predecessor.
    await expect(dialog.getByRole('heading', { level: 3 })).toHaveCount(0);

    // The choice set is a named group, not a run of unlabelled buttons.
    await expect(
      dialog.getByRole('group', { name: /interviewtyp|interview type/i })
    ).toBeVisible();

    await expectNoBlockingViolations(page, testInfo, 'interview-dialog', '[role="dialog"]');
  });

  // -------------------------------------------------------------------------
  // A11Y-002: curated 24 routes × 5 themes. One test per theme, so a failure
  // names the theme; the 24 scans share one JSON attachment per theme.
  // -------------------------------------------------------------------------
  for (const theme of THEMES) {
    test(`[A11Y] 24-route axe sweep — theme=${theme.id}`, async ({ page }, testInfo) => {
      // 24 sequential AxeBuilder.analyze() calls exceed the 60s default once
      // the trace footer + separator add DOM on every route. See
      // SWEEP_BUDGET_MS for the measured warm durations (153-160s per theme)
      // and why the budget is 240s. More time only — the blocking-violation
      // assertion below stays exactly as strict.
      test.setTimeout(SWEEP_BUDGET_MS);
      await setTheme(page, theme);

      const routes: Array<{ slug: string; route: string } & AxeSummary> = [];
      for (const [slug, route] of CURATED_ROUTES) {
        await page.goto(`${FRONTEND_URL}${route}`, { waitUntil: 'domcontentloaded' });
        await settle(page);
        const summary = summarize(await new AxeBuilder({ page }).withTags(AXE_TAGS).analyze());
        routes.push({ slug, route, ...summary });
      }

      await testInfo.attach(`axe-route-sweep-${theme.id}`, {
        body: JSON.stringify(
          {
            theme,
            tags: AXE_TAGS,
            blockingImpacts: [...BLOCKING_IMPACTS],
            exemptRules: [...KNOWN_EXEMPT_RULES.map((e) => e.rule)],
            routes,
          },
          null,
          2
        ),
        contentType: 'application/json',
      });

      const blocking = routes.flatMap((r) =>
        r.blocking.map((line) => `${r.route} (${r.slug}): ${line}`)
      );
      expect(blocking).toEqual([]);
    });
  }

  // -------------------------------------------------------------------------
  // WCAG 1.4.10 Reflow: 1280px @ 400% ≈ 320 CSS px. No document-level
  // horizontal scroll on any curated route.
  // -------------------------------------------------------------------------
  test('[A11Y] 320px viewport has no document-level horizontal overflow', async ({
    page,
  }, testInfo) => {
    // Issue #2149: this scan walks all 24 curated routes sequentially, and each
    // `settle()` spends up to its `networkIdleMs` (2000ms here) on the
    // network-idle wait alone — 24 x 2s = 48s of the 60s default before a single
    // route has even finished rendering. Measured on the dev stack: 107.7s for
    // the loop, so the test could never pass inside the default budget. What
    // surfaced was only the *shape* of that timeout: the runner killed the test
    // while a `main[role="main"]` wait was pending, which reads like a broken
    // locator at 320px (a transient blank #root from a Vite HMR reload racing
    // `page.goto` looks identical). The layout itself is fine: all 24 routes,
    // /requirements and /architecture included, render `<main role="main">` at
    // 320x720 with scrollWidth == clientWidth == 320 (6/6 attempts at 320 and
    // 1280px). 180s is this test's own headroom over that 107.7s loop; the five
    // theme sweeps above carry their own, larger budget (SWEEP_BUDGET_MS). Only
    // the time changes — the overflow assertion below is untouched.
    test.setTimeout(180_000);
    await page.setViewportSize({ width: 320, height: 720 });
    const measurements: Array<{
      slug: string;
      route: string;
      scrollWidth: number;
      clientWidth: number;
    }> = [];

    for (const [slug, route] of CURATED_ROUTES) {
      await page.goto(`${FRONTEND_URL}${route}`, { waitUntil: 'domcontentloaded' });
      await settle(page, 2000);
      const m = await page.evaluate(() => ({
        scrollWidth: document.documentElement.scrollWidth,
        clientWidth: document.documentElement.clientWidth,
      }));
      measurements.push({ slug, route, ...m });
    }

    await testInfo.attach('reflow-320px', {
      body: JSON.stringify({ viewport: { width: 320, height: 720 }, measurements }, null, 2),
      contentType: 'application/json',
    });

    const overflowing = measurements.filter((m) => m.scrollWidth > m.clientWidth + 1);
    expect(overflowing).toEqual([]);
  });

  // -------------------------------------------------------------------------
  // WCAG 2.1.1 / 2.4.3 / 2.4.11: Tab + Shift-Tab order, focus trap, Escape,
  // and focus restore on the shared Dialog primitive.
  // -------------------------------------------------------------------------
  test('[A11Y] Dialog Tab/Shift-Tab order, trap, Escape and focus restore', async ({
    page,
  }, testInfo) => {
    await page.goto(`${FRONTEND_URL}/system-settings`, { waitUntil: 'domcontentloaded' });
    await settle(page);

    const trigger = page.locator('[data-testid="system-health-open-btn"]');
    await trigger.click();
    const dialog = page.locator('[data-testid="system-health-dialog"]');
    await expect(dialog).toBeVisible();

    const focusables = dialog.locator(
      'button:not([disabled]), [href], input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])'
    );
    const count = await focusables.count();
    expect(count).toBeGreaterThanOrEqual(2);

    // Test ids of every control in the dialog, in DOM order. The close button
    // carries tabIndex={-1} (issue #800): it is programmatically focusable but
    // deliberately excluded from the trap's Tab cycle, so "first focusable in
    // the DOM" is not necessarily "first stop in the trap". Do not assume a
    // specific id/order — assert membership instead.
    const focusableTestIds = await focusables.evaluateAll((els) =>
      els
        .map((el) => el.getAttribute('data-testid'))
        .filter((id): id is string => Boolean(id)),
    );

    const activeInfo = () =>
      page.evaluate(() => {
        const el = document.activeElement as HTMLElement | null;
        return {
          testid: el?.getAttribute('data-testid') ?? null,
          tag: el?.tagName ?? null,
          inDialog: !!el?.closest('[data-testid="system-health-dialog"]'),
        };
      });

    await focusables.first().focus();
    const first = await activeInfo();
    expect(first.inDialog).toBe(true);

    await page.keyboard.press('Tab');
    const second = await activeInfo();
    expect(second.inDialog).toBe(true);
    expect(second.testid).not.toBe(first.testid);

    await page.keyboard.press('Shift+Tab');
    const back = await activeInfo();
    expect(back.inDialog).toBe(true);
    // The close button carries tabIndex={-1} (issue #800): it is
    // programmatically focusable but deliberately excluded from the focus
    // trap's Tab cycle. Starting from it, Tab -> refresh and Shift+Tab
    // therefore wraps to the trap's last stop (done) instead of returning to
    // the close button. That is correct WCAG behaviour — the requirement is
    // that focus stays inside the dialog on a real control, not that it lands
    // on a hard-coded id. Assert membership rather than a fixed order.
    expect(focusableTestIds).toContain(back.testid);
    // Reversibility without assuming a DOM order: inside the trap Tab and
    // Shift+Tab are inverse operations, so pressing Tab again must land back
    // on the element reached by the first Tab. This holds whether the trap
    // wraps or moves natively among its stops.
    await page.keyboard.press('Tab');
    const secondAgain = await activeInfo();
    expect(secondAgain.inDialog).toBe(true);
    expect(secondAgain.testid).toBe(second.testid);

    // Trap: cycling one extra Tab beyond the focusable count must not escape.
    const seen: Array<string | null> = [];
    for (let i = 0; i < count + 1; i += 1) {
      await page.keyboard.press('Tab');
      const active = await activeInfo();
      expect(active.inDialog).toBe(true);
      seen.push(active.testid);
    }

    await testInfo.attach('dialog-keyboard', {
      body: JSON.stringify(
        { count, focusableTestIds, first, second, back, secondAgain, tabCycle: seen },
        null,
        2,
      ),
      contentType: 'application/json',
    });

    await page.keyboard.press('Escape');
    await expect(dialog).toBeHidden();
    await expect(trigger).toBeFocused();
  });
});
