import { test, expect, type Page } from '../helpers/test-base';
import { loginAsAdmin, setWorkspaceId, SEEDED_WORKSPACE_ID } from '../helpers/auth';

/**
 * Issue #2121 — horizontal page overflow on narrow viewports.
 *
 * Reported symptom: at 390×844 eight elements overflowed on `/requirements`
 * and `/workflows`; further routes overflowed at 768×1024. The causes fixed by
 * this spec's guard were all of the "a `flex: 1` child that refuses to shrink"
 * family — a full-bleed page whose negative margin was hard-coded to the
 * *desktop* gutter, a fixed-width row that could not stack, a `nowrap` badge
 * wider than the phone viewport, and a table whose content minimum is wider
 * than the card that holds it.
 *
 * Three rules are asserted per route/viewport:
 *
 *   1. The document must not scroll horizontally
 *      (`documentElement.scrollWidth <= innerWidth + 1`).
 *   2. `<main>` itself must not scroll horizontally. Its `overflow: auto` keeps
 *      the *document* clean, so rule 1 alone missed the `/workflows` defect: a
 *      414px-wide full-bleed page inside a 390px `<main>` scrolled sideways
 *      instead of showing a document scrollbar.
 *   3. No visible element may be laid out past the right edge
 *      (`getBoundingClientRect().right <= innerWidth + 1`) — asserted for every
 *      element, with the interactive controls (the set the issue names)
 *      reported separately.
 *
 * Rule 3's one documented exception is the shape the fix deliberately
 * introduces: an element inside a **horizontal scroll container that itself
 * fits the viewport** is reachable by scrolling that container
 * (`overflow-x: auto|scroll` — the workflow canvas, the user-management table).
 * That content is not lost; clipping it would have been the defect. The
 * ancestor walk deliberately stops at `<main>`, otherwise the shell's own
 * `overflow: auto` would excuse every element on every route.
 *
 * No subtree is excluded any more. The `[data-testid="splitview-detail"]` pane
 * used to be skipped because its `min-width` (SplitView.tsx `minWidths[1]`)
 * could push its right edge past 768 (measured 792 at 768: 320 list + 24
 * divider + 448 detail) while the split root's own `overflow: hidden` kept
 * rules 1 and 2 green. That clip was the SplitView `lower`-clamp defect
 * (issue #2105); the clamp has landed, so the pane is asserted like every
 * other element — otherwise the exclusion would hide exactly the region the
 * issue measured.
 */

const FRONTEND_URL = process.env.FRONTEND_URL || 'http://localhost:5173';

/** Phone portrait and the tablet width the report named for other routes. */
const VIEWPORTS = [
  { label: '390x844', width: 390, height: 844 },
  { label: '768x1024', width: 768, height: 1024 },
] as const;

/**
 * Routes the report named, plus every route this fix touched or that shares the
 * same page-shell patterns (split list/detail, toolbars with wrapping action
 * groups, wide tables).
 */
const ROUTES = [
  '/requirements',
  '/workflows',
  '/connections',
  '/reviews',
  '/user-management',
  '/needs',
  '/architecture',
  '/documents',
  '/testcases',
  '/test-runs',
  '/icds',
  '/diagrams',
  '/goals',
  '/interviews',
  '/glossary',
  '/adrs',
  // Issue #2106: the default tab of the tenant-wide settings page (the
  // backup/restore table is what widened the document to 485px at 390px).
  '/system-settings',
] as const;

/** Interactive controls — the subset rule 3 reports separately. */
const INTERACTIVE_SELECTOR = [
  'button',
  'a[href]',
  'input',
  'select',
  'textarea',
  '[role="button"]',
  '[role="tab"]',
  '[role="switch"]',
].join(', ');

interface OverflowReport {
  viewportWidth: number;
  docScrollWidth: number;
  mainScrollWidth: number;
  mainClientWidth: number;
  /** Every element laid out past the right edge with no scroll container to reach it. */
  offenders: Array<{ element: string; right: number }>;
  /** The interactive subset of `offenders` — the check the issue names by name. */
  interactiveOffenders: Array<{ element: string; right: number }>;
}

async function waitForRouteReady(page: Page): Promise<void> {
  await page.waitForSelector('#main-content', { timeout: 30000 });
  // Lazy route chunks mount behind a Suspense fallback; measuring before it
  // clears reports the *previous* route's layout.
  await page
    .waitForFunction(
      () => document.querySelector('[data-testid="route-suspense-fallback"]') === null,
      undefined,
      { timeout: 30000 },
    )
    .catch(() => {
      /* the fallback may never render for a warm chunk — that is not a failure */
    });
  await page.waitForLoadState('networkidle').catch(() => {
    /* long-polling endpoints (notifications, banners) may never go idle */
  });
}

async function collectOverflow(page: Page): Promise<OverflowReport> {
  return page.evaluate(
    ({ interactiveSelector }) => {
      const vw = window.innerWidth;
      const main = document.querySelector('main#main-content');

      const describe = (el: Element): string => {
        const testId = el.getAttribute('data-testid');
        const cls =
          typeof el.className === 'string' && el.className.trim() !== ''
            ? `.${el.className.trim().split(/\s+/).slice(0, 2).join('.')}`
            : '';
        return `${el.tagName.toLowerCase()}${testId ? `[data-testid="${testId}"]` : cls}`;
      };

      /**
       * True when the element sits inside a horizontal scroll container that
       * itself fits the viewport — i.e. the overflow is reachable by scrolling
       * that container (the workflow canvas, a wide table).
       *
       * The walk stops at `<main>`: the shell's own `overflow: auto` would
       * otherwise excuse every element on every route, which is exactly the
       * defect this spec has to catch (a `<main>` that scrolls sideways keeps
       * `documentElement.scrollWidth` clean). `<main>` is checked separately
       * against its own `clientWidth`.
       */
      const reachableByScrolling = (el: Element): boolean => {
        let parent = el.parentElement;
        while (parent !== null && parent !== document.body && parent !== main) {
          const style = window.getComputedStyle(parent);
          if (
            (style.overflowX === 'auto' || style.overflowX === 'scroll') &&
            parent.getBoundingClientRect().right <= vw + 1
          ) {
            return true;
          }
          parent = parent.parentElement;
        }
        return false;
      };

      const offenders: OverflowReport['offenders'] = [];
      const interactiveOffenders: OverflowReport['interactiveOffenders'] = [];

      for (const el of Array.from(document.querySelectorAll('body *'))) {
        if (!(el instanceof HTMLElement)) continue;
        const style = window.getComputedStyle(el);
        if (style.display === 'none' || style.visibility === 'hidden') continue;
        const rect = el.getBoundingClientRect();
        if (rect.width === 0 && rect.height === 0) continue;
        if (rect.right <= vw + 1) continue;
        if (reachableByScrolling(el)) continue;
        const entry = { element: describe(el), right: Math.round(rect.right * 10) / 10 };
        offenders.push(entry);
        if (el.matches(interactiveSelector)) interactiveOffenders.push(entry);
      }

      return {
        viewportWidth: vw,
        docScrollWidth: document.documentElement.scrollWidth,
        mainScrollWidth: main ? main.scrollWidth : 0,
        mainClientWidth: main ? main.clientWidth : 0,
        // Deterministic order keeps failure messages readable (largest overflow
        // first, so the worst offender is the first name in the message).
        offenders: offenders.sort((a, b) => b.right - a.right),
        interactiveOffenders: interactiveOffenders.sort((a, b) => b.right - a.right),
      };
    },
    { interactiveSelector: INTERACTIVE_SELECTOR },
  );
}

/**
 * The three guards, shared by every route/panel assertion below so a new
 * surface cannot accidentally assert only two of them.
 */
function expectNoHorizontalOverflow(
  report: OverflowReport,
  route: string,
  viewportLabel: string,
): void {
  expect(
    report.docScrollWidth,
    `${route} @ ${viewportLabel}: the document must not scroll horizontally ` +
      `(scrollWidth ${report.docScrollWidth} > ${report.viewportWidth})`,
  ).toBeLessThanOrEqual(report.viewportWidth + 1);

  expect(
    report.mainScrollWidth,
    `${route} @ ${viewportLabel}: <main> must not scroll its own content ` +
      `horizontally (scrollWidth ${report.mainScrollWidth} > clientWidth ` +
      `${report.mainClientWidth}) — let the offending sub-region scroll instead`,
  ).toBeLessThanOrEqual(report.mainClientWidth + 1);

  expect(
    report.offenders.slice(0, 10),
    `${route} @ ${viewportLabel}: no element may be laid out past the right edge ` +
      `(${report.viewportWidth}) unless a scroll container below <main> makes it ` +
      `reachable. ${report.offenders.length} offender(s), worst first: ` +
      JSON.stringify(report.offenders.slice(0, 10)),
  ).toEqual([]);

  expect(
    report.interactiveOffenders.slice(0, 10),
    `${route} @ ${viewportLabel}: interactive controls must end inside the viewport ` +
      `(right edge <= ${report.viewportWidth}). ` +
      `${report.interactiveOffenders.length} offender(s), worst first: ` +
      JSON.stringify(report.interactiveOffenders.slice(0, 10)),
  ).toEqual([]);
}

test.describe('Issue #2121 — no horizontal page overflow on narrow viewports', () => {
  test.beforeEach(async ({ page }) => {
    await setWorkspaceId(page, SEEDED_WORKSPACE_ID);
    await loginAsAdmin(page);
  });

  for (const viewport of VIEWPORTS) {
    for (const route of ROUTES) {
      test(`${route} fits ${viewport.label} without horizontal page overflow`, async ({
        page,
      }) => {
        await page.setViewportSize({ width: viewport.width, height: viewport.height });
        await page.goto(`${FRONTEND_URL}${route}`);
        await waitForRouteReady(page);

        expectNoHorizontalOverflow(
          await collectOverflow(page),
          route,
          viewport.label,
        );
      });
    }
  }
});

/**
 * Issue #2106 — `/system-settings` is one route with eight tab panels behind a
 * `?tab=` query param, and the route entry above only ever mounts the default
 * one. Every panel is its own layout surface: a fixed-width inspector next to a
 * list, two wide admin tables, a prompt-variable table that used to clip its
 * right-hand columns, and the backup/restore table the issue measured. Assert
 * each panel at both viewports instead of trusting the landing tab to represent
 * the other seven.
 *
 * The panel is addressed by its own `data-testid` (the shell renders exactly
 * one, `system-settings-panel-<tab>`), so the measurement never races the
 * lazy-loaded section inside it.
 */
const SETTINGS_TABS = [
  'administration',
  'workflow-defaults',
  'attribute-defaults',
  'permission-defaults',
  'display',
  'prompts',
  'memory',
  'vector-store',
] as const;

test.describe('Issue #2106 — every system-settings panel fits narrow viewports', () => {
  test.beforeEach(async ({ page }) => {
    await setWorkspaceId(page, SEEDED_WORKSPACE_ID);
    await loginAsAdmin(page);
  });

  for (const viewport of VIEWPORTS) {
    for (const tab of SETTINGS_TABS) {
      const route = `/system-settings?tab=${tab}`;
      test(`${route} fits ${viewport.label} without horizontal page overflow`, async ({
        page,
      }) => {
        await page.setViewportSize({ width: viewport.width, height: viewport.height });
        await page.goto(`${FRONTEND_URL}${route}`);
        await waitForRouteReady(page);
        // The shell always renders the active panel's `data-testid`; waiting for
        // it (instead of swallowing a timeout) keeps a broken/empty panel from
        // passing the measurement vacuously.
        await expect(
          page.getByTestId(`system-settings-panel-${tab}`),
          `${route}: the ${tab} panel must render before it is measured`,
        ).toBeVisible({ timeout: 30000 });

        expectNoHorizontalOverflow(await collectOverflow(page), route, viewport.label);
      });
    }
  }
});

/**
 * `/workflows` shells the canvas (and its absolutely positioned toolbar) in a
 * scroll container. Without this the graph is either clipped — losing the
 * toolbar's hit-test area — or the document grows a scrollbar.
 */
test.describe('Issue #2121 — workflow canvas scrolls internally', () => {
  test.beforeEach(async ({ page }) => {
    await setWorkspaceId(page, SEEDED_WORKSPACE_ID);
    await loginAsAdmin(page);
  });

  for (const viewport of VIEWPORTS) {
    test(`canvas and toolbar stay inside the viewport at ${viewport.label}`, async ({ page }) => {
      await page.setViewportSize({ width: viewport.width, height: viewport.height });
      await page.goto(`${FRONTEND_URL}/workflows`);
      await waitForRouteReady(page);

      const canvas = page.getByTestId('workflow-canvas');
      await expect(canvas).toBeVisible({ timeout: 20000 });

      const geometry = await canvas.evaluate((el) => {
        const rect = el.getBoundingClientRect();
        const style = window.getComputedStyle(el);
        return {
          left: rect.left,
          right: rect.right,
          width: rect.width,
          overflowX: style.overflowX,
          viewportWidth: window.innerWidth,
        };
      });

      expect(geometry.left).toBeGreaterThanOrEqual(-1);
      expect(
        geometry.right,
        `the canvas itself must fit the viewport (right ${geometry.right} > ${geometry.viewportWidth})`,
      ).toBeLessThanOrEqual(geometry.viewportWidth + 1);
      expect(
        ['auto', 'scroll'],
        'the canvas must be able to scroll internal overflow instead of widening the page',
      ).toContain(geometry.overflowX);
      expect(
        geometry.width,
        'the canvas must keep a usable width at this viewport',
      ).toBeGreaterThan(100);

      // The toolbar is absolutely positioned inside the canvas wrapper. Its
      // buttons must stay within the canvas's *scrollable* area (rect + scroll
      // extent): inside the visible box where it fits, reachable by scrolling
      // where it does not. A button outside that area is unreachable — which is
      // what happened before the wrapper became a scroll container.
      const reach = await canvas.evaluate((el) => {
        const canvasRect = el.getBoundingClientRect();
        const buttons = Array.from(el.querySelectorAll('button')).filter((button) => {
          const style = window.getComputedStyle(button);
          const rect = button.getBoundingClientRect();
          return style.display !== 'none' && style.visibility !== 'hidden' && rect.width > 0;
        });
        return {
          count: buttons.length,
          canvasLeft: canvasRect.left,
          canvasRight: canvasRect.right,
          scrollWidth: el.scrollWidth,
          buttons: buttons.map((button) => {
            const rect = button.getBoundingClientRect();
            return {
              label:
                button.getAttribute('aria-label') ??
                button.getAttribute('data-testid') ??
                (button.textContent ?? '').trim().slice(0, 24),
              left: Math.round(rect.left * 10) / 10,
              right: Math.round(rect.right * 10) / 10,
              // Vertically inside the canvas and horizontally within the
              // scrollable extent (not merely the visible viewport box).
              reachable:
                rect.top >= canvasRect.top - 1 &&
                rect.left >= canvasRect.left - 1 &&
                rect.right <= canvasRect.left + el.scrollWidth + 1,
            };
          }),
        };
      });

      expect(
        reach.count,
        'the canvas toolbar must render at least one reachable button',
      ).toBeGreaterThan(0);

      expect(
        reach.buttons.filter((button) => !button.reachable),
        'every canvas toolbar button must stay inside the canvas scroll area so it remains ' +
          `reachable (canvas ${reach.canvasLeft}..${reach.canvasRight}, ` +
          `scrollWidth ${reach.scrollWidth}): ` +
          JSON.stringify(reach.buttons.filter((button) => !button.reachable)),
      ).toEqual([]);
    });
  }
});
