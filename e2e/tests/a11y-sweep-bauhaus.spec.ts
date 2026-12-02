/**
 * Automated accessibility gate — REQ-056 / A11Y-002 — theme `bauhaus`.
 *
 * One of five 24-route theme sweeps (dark, light, bauhaus, nordic, sepia). They
 * live in separate spec files so Playwright `--shard` can distribute them;
 * previously all five ran back-to-back inside ONE file (~10 min, unsplittable).
 * The route list, tag set, blocking-impact gate and budget are shared once from
 * `helpers/a11y-sweep.ts` — nothing is duplicated or relaxed here.
 *
 * The `test()` is declared in this file on purpose: declaring it in the helper
 * would make Playwright attribute it to `helpers/a11y-sweep.ts` and collapse all
 * five sweeps back into a single shard group.
 */
import { test } from '../helpers/test-base';
import {
  A11Y_GATE_TITLE,
  SWEEP_BUDGET_MS,
  captureThemePreference,
  prepareA11yPage,
  restoreThemePreference,
  runThemeSweep,
} from '../helpers/a11y-sweep';

test.describe(A11Y_GATE_TITLE, () => {
  let originalPref: Awaited<ReturnType<typeof captureThemePreference>>;

  test.beforeAll(async () => {
    originalPref = await captureThemePreference();
  });

  test.afterAll(async () => {
    await restoreThemePreference(originalPref);
  });

  test.beforeEach(async ({ page }) => {
    await prepareA11yPage(page);
  });

  test('[A11Y] 24-route axe sweep — theme=bauhaus', async ({ page }, testInfo) => {
    // 24 sequential AxeBuilder.analyze() calls exceed the 60s default once the
    // trace footer + separator add DOM on every route. See SWEEP_BUDGET_MS for
    // the measured warm durations and why the budget is 240s. More time only —
    // the blocking-violation gate inside runThemeSweep is unchanged.
    test.setTimeout(SWEEP_BUDGET_MS);
    await runThemeSweep(page, testInfo, 'bauhaus');
  });
});
