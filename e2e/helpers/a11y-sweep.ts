/**
 * Shared core of the automated accessibility gate — REQ-056 / A11Y-002.
 *
 * Origin: `docs/plans/Archive/2026-10-15-frontend-audit-fixes.md` (§Phase 6
 * "Entscheidung 2", §Tooling-Lücken, §Phase 8 step 5). Before that spec the repo
 * had axe-core only as a *manual* script (`e2e/a11y-followup.js`, deliberately
 * "NOT part of the Playwright test suite") plus `eslint-plugin-jsx-a11y` — i.e.
 * no automated axe gate in CI.
 *
 * Why this file exists (split, 2026-12-01)
 * ---------------------------------------
 * The 32-route × 5-theme sweep used to be five `test()` bodies inside a single
 * `for (const theme of THEMES)` loop in `a11y-smoke.spec.ts`. Five sweeps at
 * 119-148 s each serialised to ~10 min in ONE file, and Playwright's `--shard`
 * cannot split inside a file, so the matrix needed a CI-level grep hack to get
 * two independent runners. The sweeps now live in five spec files
 * (`a11y-sweep-<theme>.spec.ts`), each of which gets its own Playwright test
 * group and therefore shards natively. The constants, the theme application and
 * the blocking-violation gate are shared here exactly ONCE, so the five sweeps
 * cannot drift apart.
 *
 * Assertion policy (UNCHANGED by the split)
 * -----------------------------------------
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
} from './auth';

export const FRONTEND_URL = process.env.FRONTEND_URL || 'http://localhost:5173';
export const BACKEND_URL = process.env.BACKEND_URL || 'http://localhost:8001';

/**
 * WCAG tag set: WCAG 2.0 A + AA, WCAG 2.1 AA and WCAG 2.2 AA. Kept exactly as
 * before — `wcag22aa` is already present (it was never the gap A11Y-002 named,
 * the gap was 3 states × 1 theme). `best-practice` is deliberately excluded:
 * this is a WCAG conformance gate, not a style linter.
 */
export const AXE_TAGS = ['wcag2a', 'wcag2aa', 'wcag21aa', 'wcag22aa'];

/** axe impact levels this gate treats as release-blocking. */
export const BLOCKING_IMPACTS = new Set(['serious', 'critical']);

/** Deliberately empty — see the file header. */
export const KNOWN_EXEMPT_RULES: Array<{ rule: string; reason: string; ref: string }> = [];

/**
 * The top-level routes from `SidebarNavigation.tsx::NAV_ITEMS` (all 30), plus
 * the dynamic change-request detail route, mirrored from
 * `visual-regression.spec.ts` so the a11y sweep and the screenshot baseline
 * cover the identical surface. When a nav route is added, add it here too —
 * A11Y-08 (2026-12-04) found seven that had drifted out of the sweep.
 */
export const CURATED_ROUTES: Array<[string, string]> = [
  ['dashboard', '/'],
  ['goals', '/goals'],
  ['metrics', '/metrics'],
  ['memory', '/memory'],
  ['interviews', '/interviews'],
  ['needs', '/needs'],
  ['requirements', '/requirements'],
  ['adrs', '/adrs'],
  ['risks', '/risks'],
  ['issues', '/issues'],
  ['documents', '/documents'],
  ['glossary', '/glossary'],
  ['architecture', '/architecture'],
  ['traceability', '/traceability'],
  ['connections', '/connections'],
  ['impact', '/impact'],
  ['icds', '/icds'],
  ['diagrams', '/diagrams'],
  ['testcases', '/testcases'],
  ['test-runs', '/test-runs'],
  ['baselines', '/baselines'],
  ['reviews', '/reviews'],
  // #2670 F9: the sidebars expose these approval surfaces, so the route
  // matrix has to exercise them too (no unverified navigation route).
  ['test-plans', '/test-plans'],
  ['change-requests', '/change-requests'],
  // #2670 F9: routable suggestion/inbox aliases of the review surface.
  ['suggestions', '/suggestions'],
  ['inbox', '/inbox'],
  // Plan S6.13: the CR detail route is dynamic, so the sweep exercises it
  // without a fixture — the view renders its `not-found` state (still the real
  // shell, header and EmptyState). A populated CR scan belongs to the E2E
  // slice (S6.15), which can seed one.
  ['change-request-detail', '/change-requests/00000000-0000-0000-0000-000000000000'],
  ['import', '/import'],
  ['data-transfer', '/data-transfer'],
  ['workflows', '/workflows'],
  ['audit', '/audit'],
  ['settings', '/settings'],
  ['link-types', '/settings/link-types'],
  ['system-settings', '/system-settings'],
  ['attributes', '/attributes'],
  ['user-management', '/user-management'],
];

export interface ThemeDef {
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
export const THEMES: ThemeDef[] = [
  { id: 'dark', palette: 'default', mode: 'dark', dataTheme: 'dark' },
  { id: 'light', palette: 'default', mode: 'light', dataTheme: 'light' },
  { id: 'bauhaus', palette: 'bauhaus', mode: 'dark', dataTheme: 'bauhaus' },
  { id: 'nordic', palette: 'nordic', mode: 'dark', dataTheme: 'nordic' },
  { id: 'sepia', palette: 'sepia', mode: 'light', dataTheme: 'sepia' },
];

/**
 * Time budget for ONE 32-route theme sweep — every theme walks the same 32
 * routes. Measured warm on the dev stack: dark 159.7s, light 156.3s, bauhaus
 * 154.2s, nordic 158.0s, sepia 153.4s, i.e. 153-160s — 86-89% of a 180s budget,
 * so nothing was left for a cold Vite dev server: the first sweep pays the
 * module-graph transform and overran 180s inside `AxeBuilder.analyze` while the
 * four successors passed in the same run. 240s gives ~50% headroom over the warm
 * measurement and absorbs that cold start. Unchanged by the split — each of the
 * five sweep spec files applies the same budget to its own single sweep. Time
 * only — no assertion is relaxed by it.
 */
export const SWEEP_BUDGET_MS = 240_000;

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
export async function putThemePreference(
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
 * the 160-scan sweep so a route holding a websocket open cannot burn 15s × 32
 * × 5; the Suspense-fallback + main-visible waits remain the real gate.
 */
export async function settle(page: Page, networkIdleMs = 3000): Promise<void> {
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
export async function setTheme(page: Page, theme: ThemeDef): Promise<void> {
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

export interface AxeSummary {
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

export function summarize(results: Awaited<ReturnType<AxeBuilder['analyze']>>): AxeSummary {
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
export async function expectNoBlockingViolations(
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

/** The suite title every sweep file shares, so `--grep=@a11y` keeps matching. */
export const A11Y_GATE_TITLE = '[REQ-056] Automated axe gate (Phase 6.8) @a11y';

/** Login + workspace pin, used by each sweep file's `beforeEach`. */
export async function prepareA11yPage(page: Page): Promise<void> {
  await setWorkspaceId(page, SEEDED_WORKSPACE_ID);
  await loginAsAdmin(page);
}

export interface ThemePreferenceSnapshot {
  palette_key?: string | null;
  mode?: string | null;
}

/**
 * Read the admin user's current theme preference so a sweep can restore it.
 * Lives in the helper because five independent spec files each need it — the
 * sweeps SHARE one per-user server-side preference, so every one of them must
 * put it back.
 */
export async function captureThemePreference(): Promise<
  ThemePreferenceSnapshot | undefined
> {
  const token = await getAuthToken();
  const ctx = await pwRequest.newContext({ baseURL: BACKEND_URL });
  try {
    const resp = await ctx.get('/api/v1/users/me/theme-preference/', {
      headers: { Authorization: `Bearer ${token}` },
    });
    return resp.ok() ? ((await resp.json()) as ThemePreferenceSnapshot) : undefined;
  } finally {
    await ctx.dispose();
  }
}

/** Put the captured preference back — see `captureThemePreference`. */
export async function restoreThemePreference(
  originalPref: ThemePreferenceSnapshot | undefined
): Promise<void> {
  if (!originalPref) return;
  // `palette_key` is NOT NULL (admin_ops/models.py:344). When no preference row
  // existed before the sweep, GET returned `{palette_key: null, mode: null}` and
  // writing that null back produced HTTP 500 (IntegrityError), which threw here,
  // closed the browser context and cascaded into "Target page, context or
  // browser has been closed" failures across the shard. There is no DELETE
  // endpoint on UserThemePreferenceView (GET/PUT only), so the cleanest
  // achievable restore of a previously-absent row is the built-in fallback
  // "default"/dark — exactly what the frontend resolves to when no preference
  // exists. A real prior preference is restored verbatim.
  const palette =
    typeof originalPref.palette_key === 'string' && originalPref.palette_key.length > 0
      ? originalPref.palette_key
      : 'default';
  await putThemePreference(palette, originalPref.mode === 'light' ? 'light' : 'dark');
}

/** Look a theme up by id, failing loudly rather than scanning the default. */
export function getTheme(themeId: string): ThemeDef {
  const theme = THEMES.find((t) => t.id === themeId);
  if (!theme) {
    throw new Error(
      `unknown a11y sweep theme "${themeId}" — expected one of ${THEMES.map((t) => t.id).join(', ')}`
    );
  }
  return theme;
}

/**
 * Walk the 32 curated routes under one theme and fail on any `serious`/
 * `critical` violation.
 *
 * The caller (one of the five `a11y-sweep-<theme>.spec.ts` files) owns the
 * `test()` declaration and the `test.setTimeout(SWEEP_BUDGET_MS)`: declaring the
 * test here would make Playwright attribute it to this helper file, and all five
 * sweeps would collapse into ONE shard group again — the very thing the split
 * exists to avoid (verified via `playwright test --list`: 5 files, 5 tests).
 *
 * Not `test.describe.serial` anywhere: each sweep is an independent test group
 * with its own context/page and its own theme-preference save/restore, so
 * sharding — and, should `workers` ever rise above 1 and `fullyParallel` be
 * enabled, parallelisation — stays safe.
 */
export async function runThemeSweep(
  page: Page,
  testInfo: TestInfo,
  themeId: string
): Promise<void> {
  const theme = getTheme(themeId);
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
}
