// Issue #2108 (beta.8 UI audit S2-03) — touch targets below 44x44 CSS px.
//
// MEASURED DEFECT (headless Chromium 151, dpr 1, `getBoundingClientRect`):
//   burger 36x36 · primary buttons h36 · tabs h32 · row actions 24x24 ·
//   checkboxes 13x13 (inside a ~15px label row) · toolbar filters h32.
//
// The repo already gates the WCAG 2.2 AA floor of 24x24 — as CSS declarations
// (frontend/src/test/*hit-targets*.test.ts) and as rendered boxes
// (target-size.spec.ts). This spec closes the *touch* half: it measures the
// same targets against the 44px platform recommendation (WCAG 2.5.5 /
// Material & Apple HIG), on a coarse-pointer device, where the fix lives.
//
// WHY A REAL BOX AND NOT A DECLARATION
// ------------------------------------
// A `min-height` in a stylesheet can lose to a module rule of equal
// specificity (that is exactly how the 13px checkbox and the 24px row action
// survived): source order decides, and only layout knows who won. So this
// spec reads `locator.boundingBox()` — the browser's own layout result — and
// no `page.evaluate` geometry shortcut is used anywhere.
//
// WHAT IS MEASURED (named categories, never a blanket sweep)
// ---------------------------------------------------------
// Per route, inside `<main role="main">`:
//   1. `button`          — enabled buttons (primary, icon-only, ghost/tab).
//   2. `checkbox/radio`  — the LABEL ROW, not the raw input (ENT-G4=A: the
//                          glyph stays 13px; the row the finger hits must be
//                          44px).
//   3. `link`            — standalone links (inline prose is excepted, same
//                          containers as target-size.spec.ts).
//   4. `input/select`    — the field standard (search + filter controls).
// Plus the two app-shell controls the audit named explicitly (sidebar burger,
// interview dock toggle), which live outside `<main>`.
//
// FALSIFIABILITY
// --------------
// A measurement gate that cannot go red is worthless, so the same
// `measure`/`violationOf` functions are also driven against synthetic DOM
// (`page.setContent`): a 36x36 button must be reported, a 44x44 button must
// not, and a 13px checkbox inside a 44px label row must pass through the
// label-row path — while the raw glyph alone would have failed.
//
// LOCAL STACK CAVEAT
// ------------------
// `make up` runs a PREBUILT frontend image. If that image predates the fix,
// this spec measures the old bundle. Point `FRONTEND_URL` at a dev server
// (`npm run dev` in `frontend/`) before trusting a local red; CI builds from
// source.
import { test, expect, devices, type Locator, type Page } from '../helpers/test-base';
import { loginAsAdmin, setWorkspaceId, SEEDED_WORKSPACE_ID } from '../helpers/auth';

const FRONTEND_URL = process.env.FRONTEND_URL || 'http://localhost:5173';

/** The platform touch recommendation this issue asks for (WCAG 2.5.5 / HIG). */
const MIN_TOUCH_TARGET_PX = 44;

/** The authenticated content landmark every in-main measurement is scoped to. */
const MAIN = 'main[role="main"]';

/** The viewport family the audit measured small targets on (issue #2108). */
test.use({ ...devices['Pixel 7'], viewport: { width: 390, height: 844 } });

/** Containers whose links fall under the WCAG 2.5.8 inline-prose exception. */
const INLINE_PROSE_LINK_CONTEXTS = ['[data-testid="artifact-field-description"]', '[class*="prose"]'];

const LINK_SELECTOR = `${MAIN} a[href]${INLINE_PROSE_LINK_CONTEXTS.map(
  (container) => `:not(${container} a)`
).join('')}`;

/**
 * The twelve core routes of the audit, with the categories each must render —
 * a category count is asserted, not assumed, so a route that silently renders
 * an empty state cannot make the sweep vacuous.
 */
const ROUTES: ReadonlyArray<{
  path: string;
  label: string;
  minCounts: Partial<Record<Category, number>>;
}> = [
  { path: '/', label: 'Dashboard', minCounts: { button: 2 } },
  { path: '/requirements', label: 'Requirements', minCounts: { button: 3, input: 3 } },
  { path: '/architecture', label: 'Architecture', minCounts: { button: 3 } },
  { path: '/testcases', label: 'Test cases', minCounts: { button: 3, input: 3 } },
  { path: '/traceability', label: 'Traceability', minCounts: { button: 2 } },
  { path: '/needs', label: 'Stakeholder needs', minCounts: { button: 2 } },
  { path: '/adrs', label: 'ADRs', minCounts: { button: 3 } },
  { path: '/risks', label: 'Risks', minCounts: { button: 3 } },
  { path: '/issues', label: 'Issues', minCounts: { button: 3 } },
  { path: '/settings', label: 'Workspace settings', minCounts: { button: 6, 'checkbox/radio': 1 } },
  { path: '/system-settings', label: 'System settings', minCounts: { button: 3 } },
  { path: '/audit', label: 'Audit', minCounts: { button: 2 } },
];

type Category = 'button' | 'checkbox/radio' | 'link' | 'input';

const CATEGORIES: ReadonlyArray<{
  name: Category;
  selector: string;
  /** `label-row` measures the wrapping <label>, i.e. the real hit area. */
  measure: 'self' | 'label-row';
}> = [
  {
    name: 'button',
    // `[role="button"]` is included because the artifact rows are divs with
    // that role, and they are pointer targets like any button.
    selector: `${MAIN} button:not([disabled]):not([aria-disabled="true"]), ${MAIN} [role="button"]:not([aria-disabled="true"])`,
    measure: 'self',
  },
  {
    name: 'checkbox/radio',
    selector: `${MAIN} input[type="checkbox"]:not([disabled]), ${MAIN} input[type="radio"]:not([disabled])`,
    measure: 'label-row',
  },
  {
    name: 'link',
    selector: LINK_SELECTOR,
    measure: 'self',
  },
  {
    name: 'input',
    selector:
      `${MAIN} select:not([disabled]), ` +
      `${MAIN} input:not([type="checkbox"]):not([type="radio"]):not([type="hidden"]):not([disabled])`,
    measure: 'self',
  },
];

/**
 * App-shell controls the audit named explicitly. They are outside `<main>`
 * (a fixed header/foot dock), so they are probed by test id in their own list
 * instead of being folded into the in-main sweep.
 */
const SHELL_CONTROLS: ReadonlyArray<{ name: string; selector: string }> = [
  { name: 'sidebar burger (#2108: measured 36x36)', selector: '[data-testid="sidebar-burger"]' },
  { name: 'interview dock toggle (#2108: measured 40x40)', selector: '[data-testid="interview-widget-toggle"]' },
];

interface Measurement {
  name: string;
  width: number;
  height: number;
}

/** `null` when the box clears the touch floor, else a named failure line. */
function violationOf(measurement: Measurement, minimum = MIN_TOUCH_TARGET_PX): string | null {
  // Compare at one decimal place: a box authored as 44px renders as 43.996 at
  // a fractional device pixel ratio (Pixel 7 = 2.625), and a bare `<` would
  // then reject the exact value the fix sets.
  const width = round(measurement.width);
  const height = round(measurement.height);
  if (width >= minimum && height >= minimum) return null;
  return (
    `${measurement.name}: ${width} x ${height} CSS px ` +
    `is below the ${minimum} x ${minimum} touch minimum`
  );
}

function round(value: number): number {
  return Number(value.toFixed(1));
}

/**
 * The nearest `<label>` ancestor of a control (the row a finger actually
 * hits), else its parent element — the same documented fallback
 * target-size.spec.ts uses.
 */
async function labelRowOf(control: Locator): Promise<Locator> {
  const label = control.locator('xpath=ancestor-or-self::label[1]');
  if ((await label.count()) > 0) return label;
  return control.locator('xpath=..');
}

/** Measure one target; `null` when it is not rendered at all. */
async function measure(locator: Locator, name: string): Promise<Measurement | null> {
  if ((await locator.count()) === 0) return null;
  if (!(await locator.first().isVisible())) return null;
  const box = await locator.first().boundingBox();
  if (box === null) return { name, width: 0, height: 0 };
  return { name, width: box.width, height: box.height };
}

/** Identify a control by test id / aria-label / class for the failure line. */
async function describeTarget(control: Locator, category: Category, index: number): Promise<string> {
  const parts: string[] = [`[${category} #${index}]`];
  const testId = await control.getAttribute('data-testid');
  if (testId) parts.push(`data-testid="${testId}"`);
  const ariaLabel = await control.getAttribute('aria-label');
  if (ariaLabel) parts.push(`aria-label="${ariaLabel.slice(0, 40)}"`);
  const classes = ((await control.getAttribute('class')) ?? '').split(/\s+/).filter(Boolean).slice(0, 2);
  if (classes.length > 0) parts.push(`class="${classes.join(' ')}"`);
  const text = (await control.innerText().catch(() => '')).replace(/\s+/g, ' ').trim().slice(0, 30);
  if (text) parts.push(`text="${text}"`);
  return parts.join(' ');
}

/**
 * One structured failure per offending target. This is the single code path
 * that both the route sweep and the synthetic self-checks exercise.
 */
async function collectViolations(
  targets: Locator,
  category: Category,
  options: { measureLabelRow?: boolean } = {}
): Promise<string[]> {
  const measureLabelRow = options.measureLabelRow === true;
  const failures: string[] = [];
  const count = await targets.count();

  for (let index = 0; index < count; index += 1) {
    const control = targets.nth(index);
    const measured = measureLabelRow ? await labelRowOf(control) : control;
    const name = await describeTarget(control, category, index);
    const box = await measure(measured, name);
    if (box === null) continue;
    const violation = violationOf(box);
    if (violation !== null) {
      failures.push(measureLabelRow ? `${violation} (label row measured, not the raw input)` : violation);
    }
  }

  return failures;
}

/** Wait for the lazy route chunk and its data (no fixed sleeps). */
async function settle(page: Page): Promise<void> {
  await expect(page.locator('[data-testid="route-suspense-fallback"]')).toHaveCount(0, { timeout: 20000 });
  await expect(page.locator(MAIN)).toBeVisible({ timeout: 15000 });
  await expect
    .poll(() => page.locator(`${MAIN} button, ${MAIN} a[href], ${MAIN} input`).count(), {
      message: 'route finished loading: at least one interactive element is rendered in <main>',
      timeout: 20000,
    })
    .toBeGreaterThan(0);
  await page.waitForLoadState('networkidle', { timeout: 15000 }).catch(() => {
    // Some routes keep a long-poll connection open; the waits above are the gate.
  });
}

test.describe('Touch targets reach 44x44 on coarse pointers (#2108)', () => {
  test.beforeEach(async ({ page }) => {
    await setWorkspaceId(page, SEEDED_WORKSPACE_ID);
    await loginAsAdmin(page);
  });

  for (const route of ROUTES) {
    test(`${route.path} has no interactive target below 44x44`, async ({ page }, testInfo) => {
      await page.goto(`${FRONTEND_URL}${route.path}`, { waitUntil: 'domcontentloaded' });
      await settle(page);

      const failures: string[] = [];

      for (const category of CATEGORIES) {
        const targets = page.locator(category.selector);
        const minimum = route.minCounts[category.name] ?? 0;
        if (minimum > 0) {
          // Vacuity is asserted: the category must really be on this route.
          await expect
            .poll(() => targets.count(), {
              message:
                `${route.path}: expected at least ${minimum} ${category.name} target(s); ` +
                'an empty page would make the touch sweep pass for the wrong reason',
              timeout: 20000,
            })
            .toBeGreaterThanOrEqual(minimum);
        }
        failures.push(
          ...(await collectViolations(targets, category.name, {
            measureLabelRow: category.measure === 'label-row',
          }))
        );
      }

      expect(
        failures,
        `#2108 touch-target regressions on ${route.path} (${route.label}):\n` +
          failures.map((line) => `  - ${line}`).join('\n')
      ).toEqual([]);

      // Evidence: state what was measured, so a green run is not "nothing there".
      // Best-effort only — an evidence read must never turn a passing sweep red
      // (the route may navigate or unmount between the assertion and this read).
      const measured = await page
        .evaluate((mainSelector) => {
          const main = document.querySelector(mainSelector);
          if (!main) return { total: 0 };
          const zones = [
            main.querySelectorAll('button, [role="button"]').length,
            main.querySelectorAll('input[type="checkbox"], input[type="radio"]').length,
            main.querySelectorAll('a[href]').length,
            main.querySelectorAll('select, input:not([type="checkbox"]):not([type="radio"]):not([type="hidden"])').length,
          ];
          return { total: zones.reduce((sum, count) => sum + count, 0) };
        }, MAIN)
        .catch(() => ({ total: -1 }));
      await testInfo.attach('touch-target-scope', {
        body: JSON.stringify({ route: route.path, measuredTargets: measured.total }, null, 2),
        contentType: 'application/json',
      });
    });
  }

  test('app-shell controls (burger, interview dock) are >= 44x44', async ({ page }) => {
    await page.goto(`${FRONTEND_URL}/requirements`, { waitUntil: 'domcontentloaded' });
    await settle(page);

    const failures: string[] = [];
    for (const control of SHELL_CONTROLS) {
      const box = await measure(page.locator(control.selector), control.name);
      if (box === null) continue; // not rendered at this viewport is not a target
      const violation = violationOf(box);
      if (violation !== null) failures.push(violation);
    }

    expect(failures, failures.join('\n')).toEqual([]);
  });

  /**
   * Tablet width. The audit measured 768x1024 too, and it is the viewport where
   * the filter row is tightest: five controls share one line, so a select that
   * only has a height floor collapses to ~37px WIDE — below the floor on the
   * other axis. This case pins the horizontal half of the contract.
   */
  test('768x1024: the squeezed filter row still renders 44x44 controls', async ({ page }) => {
    await page.setViewportSize({ width: 768, height: 1024 });
    await page.goto(`${FRONTEND_URL}/requirements`, { waitUntil: 'domcontentloaded' });
    await settle(page);

    const filters = page.locator(
      `${MAIN} [data-testid^="req-list-filter-"], ${MAIN} [data-testid="req-list-sort-select"], ${MAIN} [data-testid="req-list-search-input"]`
    );
    await expect.poll(() => filters.count(), { timeout: 20000 }).toBeGreaterThanOrEqual(3);

    const failures: string[] = [];
    const count = await filters.count();
    for (let index = 0; index < count; index += 1) {
      const control = filters.nth(index);
      if (!(await control.isVisible())) continue;
      const box = await control.boundingBox();
      if (box === null) continue;
      const violation = violationOf({ name: `filter control #${index}`, width: box.width, height: box.height });
      if (violation !== null) failures.push(violation);
    }

    expect(failures, failures.join('\n')).toEqual([]);
  });
});

/**
 * Falsifiability: the SAME measurement path, driven against synthetic DOM
 * (no app, no login), so the gate is proven able to go red.
 */
test.describe('the touch-target measurement is falsifiable', () => {
  test('reports a 36x36 button (the pre-fix primary size)', async ({ page }) => {
    await page.setContent('<button class="small" style="width:36px;height:36px">x</button>');
    const failures = await collectViolations(page.locator('button.small'), 'button');
    expect(failures).toHaveLength(1);
    expect(failures[0]).toContain('36 x 36');
    expect(failures[0]).toContain('below the 44 x 44 touch minimum');
  });

  test('accepts a 44x44 button (the floor)', async ({ page }) => {
    await page.setContent(
      '<button class="ok" style="width:44px;height:44px;box-sizing:border-box;border:0">x</button>'
    );
    expect(await collectViolations(page.locator('button.ok'), 'button')).toEqual([]);
  });

  test('measures the 13px checkbox through its 44px label row (ENT-G4=A)', async ({ page }) => {
    await page.setContent(
      '<label class="row" style="display:flex;align-items:center;min-height:44px">' +
        '<input type="checkbox" class="glyph" />' +
        '<span>Include deleted</span>' +
        '</label>'
    );
    const control = page.locator('input.glyph');

    // The painted glyph alone is below the floor …
    const raw = await measure(control, 'raw glyph');
    expect(raw).not.toBeNull();
    expect(violationOf(raw!)).not.toBeNull();

    // … but the row the user actually hits satisfies it, and the sweep says so.
    expect(await collectViolations(control, 'checkbox/radio', { measureLabelRow: true })).toEqual([]);

    const row = await measure(await labelRowOf(control), 'label row');
    expect(round(row!.height)).toBeGreaterThanOrEqual(MIN_TOUCH_TARGET_PX);
    expect(row!.height).toBeGreaterThan(raw!.height);
  });
});
