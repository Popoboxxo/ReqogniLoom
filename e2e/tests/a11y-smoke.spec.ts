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
 * The five 24-route theme sweeps are NOT in this file any more: each theme has
 * its own spec (`a11y-sweep-<theme>.spec.ts`) so Playwright can shard them
 * natively instead of serialising ~10 min inside one file. This file keeps the
 * interactive-state checks, the 320px reflow check and the keyboard-order check.
 * The route list, tag set, blocking-impact gate and per-sweep budget are shared
 * exactly once from `helpers/a11y-sweep.ts` — see that file for the assertion
 * policy, the (empty) `KNOWN_EXEMPT_RULES` escape hatch and the theme honesty
 * note (a localStorage-only theme write is silently overridden by the server
 * preference, which is why the sweep applies it through the real REST endpoint).
 *
 * Nearest requirement: REQ-056 (Accessibility-Basisabsicherung).
 *
 * Manual screen-reader testing is documented in
 * `docs/audit/2026-11-16-a11y-manual-protocol.md` and is explicitly PENDING —
 * an automated axe gate is not a WCAG conformance certificate.
 */
import { test, expect } from '../helpers/test-base';
import {
  CURATED_ROUTES,
  FRONTEND_URL,
  expectNoBlockingViolations,
  settle,
} from '../helpers/a11y-sweep';
import { loginAsAdmin, setWorkspaceId, SEEDED_WORKSPACE_ID } from '../helpers/auth';

test.describe('[REQ-056] Automated axe gate (Phase 6.8) @a11y', () => {
  test.beforeEach(async ({ page }) => {
    await setWorkspaceId(page, SEEDED_WORKSPACE_ID);
    await loginAsAdmin(page);
  });

  // -------------------------------------------------------------------------
  // The original three interactive states (unchanged assertions; A11Y-002 no
  // longer "only 3 states" — the 24-route sweeps live in a11y-sweep-*.spec.ts).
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
  // A11Y-002: the curated 24 routes × 5 themes sweeps live in their own spec
  // files (`a11y-sweep-<theme>.spec.ts`), one test each, sharing the route list,
  // the tag set, the blocking-impact gate and SWEEP_BUDGET_MS from
  // `helpers/a11y-sweep.ts`. They were extracted from this file so Playwright's
  // `--shard` can distribute them: five sweeps at ~120-150s each used to
  // serialise to ~10 min inside a single test group that no shard could split.
  // -------------------------------------------------------------------------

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
    // 1280px). 180s is this test's own headroom over that 107.7s loop; the
    // per-theme sweeps carry their own, larger budget (SWEEP_BUDGET_MS in
    // helpers/a11y-sweep.ts). Only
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
