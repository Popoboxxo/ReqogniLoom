/**
 * Issue #2104 — `/traceability` render performance budget.
 *
 * The route used to render the workspace's *entire* trace-link graph in one
 * commit: 7,063 links on the SysEng demo workspace, each row rendering its two
 * endpoints as interactive elements → 13,833 `<button>` nodes, 137,113 DOM
 * nodes, 38.4 s to first content (25.9 s in the issue report).
 *
 * Two contracts are pinned here, both derived from measurements:
 *
 *  1. **Interactive-element cap ≤ 1,500.** `document.querySelectorAll('button')`
 *     counts every rendered `<button>`. The view renders one page of
 *     `TRACEABILITY_PAGE_SIZE = 100` rows (2 endpoint buttons each) plus list
 *     chrome → ~220 measured. The 1,500 ceiling is deliberately generous: it
 *     leaves room for future row actions while still failing loudly if an
 *     unbounded render comes back (it would be 13,833).
 *
 *  2. **First content < 5,000 ms after the first link page has arrived.**
 *     The budget is measured from the first `/api/v1/tracelinks/` *response*
 *     to the first rendered trace-link row, i.e. the view's own render
 *     latency. A navigation-relative number would be dominated by the Vite
 *     dev-server boot (~4-9 s for the SPA module graph, before any view code
 *     runs) and could not distinguish this view's cost from app boot.
 *
 *     Before the fix this measurement was ≥ 20 s: the view awaited the whole
 *     15-page link walk before painting anything, so the first page response
 *     sat unused until the last one landed, and *then* 13.8k buttons were
 *     rendered in one commit. After it, rows are painted from the first page
 *     (measured: ~30-300 ms from response to row). A navigation-relative
 *     sanity bound (20 s) is asserted too, so a total stall still fails.
 *
 * Run: npx playwright test tests/traceability-performance.spec.ts
 */

import { test, expect } from '@playwright/test';
import { loginAsAdmin, setWorkspaceId, SEEDED_WORKSPACE_ID } from '../helpers/auth';

const FRONTEND_URL = process.env.FRONTEND_URL || 'http://localhost:5173';

/**
 * Workspace under test.
 *
 * Defaults to the seeded demo workspace, like every other traceability spec.
 * `TRACEABILITY_PERF_WORKSPACE_ID` lets a local run point at a *large* one
 * (the SysEng demo workspace: 7,063 links) so the pagination path and the
 * "one page, not the whole graph" assertion are actually exercised — CI's
 * seeded workspace may hold only a handful of links.
 */
const WORKSPACE_ID =
  process.env.TRACEABILITY_PERF_WORKSPACE_ID || SEEDED_WORKSPACE_ID;

/** Documented cap — see the file header for the derivation. */
const MAX_INTERACTIVE_ELEMENTS = 1500;

/** Documented view-latency budget (first link response → first rendered row). */
const FIRST_CONTENT_BUDGET_MS = 5000;

/**
 * Generous absolute bound: navigation start → first row, including SPA boot on
 * the (unbundled) dev server. Pre-fix this route needed 25.9-38.4 s.
 */
const NAVIGATION_BOUND_MS = 20000;

test.describe('[COMP-RF-005] /traceability render budget (#2104)', () => {
  test.beforeEach(async ({ page }) => {
    await setWorkspaceId(page, WORKSPACE_ID);
    await loginAsAdmin(page);
  });

  test('[#2104] bounds rendered buttons and paints first content within budget', async ({
    page,
  }) => {
    const navigationStart = Date.now();
    // The view's first trace-link page. Waiting for the *response* (not the
    // request) is what makes the latency measurement the view's own render
    // cost: the early "no links yet" empty state that a fresh mount renders
    // before the workspace resolves must not be mistaken for content.
    const firstLinkResponse = page.waitForResponse(
      (response) =>
        response.request().method() === 'GET' &&
        response.url().includes('/api/v1/tracelinks/?') &&
        response.url().includes('workspace_id='),
      { timeout: NAVIGATION_BOUND_MS }
    );

    await page.goto(`${FRONTEND_URL}/traceability`);

    const linkPage = await firstLinkResponse;
    const dataAt = Date.now();
    let linkCount = 0;
    try {
      linkCount = Number((await linkPage.json())?.count ?? 0);
    } catch {
      linkCount = 0;
    }

    // A workspace with no links renders the empty state — that is content, and
    // not a performance failure.
    const content =
      linkCount > 0
        ? page.locator('[data-testid="tracelink-item"]').first()
        : page.locator('[data-testid="traceability-empty"]');
    await expect(content).toBeVisible({ timeout: NAVIGATION_BOUND_MS });
    const firstContentAt = Date.now();

    const renderLatency = firstContentAt - dataAt;
    expect(
      renderLatency,
      `first link response → first content within ${FIRST_CONTENT_BUDGET_MS} ms`
    ).toBeLessThan(FIRST_CONTENT_BUDGET_MS);

    const navigationToContent = firstContentAt - navigationStart;
    expect(
      navigationToContent,
      `navigation → first content within ${NAVIGATION_BOUND_MS} ms`
    ).toBeLessThan(NAVIGATION_BOUND_MS);

    // Let the background walk finish so the count covers the fully populated
    // page (endpoint cells only become buttons once the entity index arrives).
    await page
      .waitForFunction(
        () => !document.querySelector('[data-testid="traceability-progress"]'),
        undefined,
        { timeout: NAVIGATION_BOUND_MS }
      )
      .catch(() => undefined);
    await page.waitForLoadState('networkidle');

    const buttonCount = await page.evaluate(
      () => document.querySelectorAll('button').length
    );
    expect(
      buttonCount,
      `rendered buttons must stay under ${MAX_INTERACTIVE_ELEMENTS}`
    ).toBeLessThanOrEqual(MAX_INTERACTIVE_ELEMENTS);

    // The list renders at most one page of rows, never the whole graph.
    const renderedRows = await page.evaluate(
      () =>
        Number(
          document
            .querySelector('[data-testid="traceability-list"]')
            ?.getAttribute('data-rendered-rows') ?? 0
        )
    );
    if (renderedRows > 0) {
      expect(renderedRows).toBeLessThanOrEqual(100);
    }

    console.log(
      `[#2104] buttons=${buttonCount} navigation→content=${navigationToContent}ms ` +
        `response→content=${renderLatency}ms renderedRows=${renderedRows}`
    );
  });

  test('[#2104] paginates the trace-link list (page change replaces, not appends)', async ({
    page,
  }) => {
    await page.goto(`${FRONTEND_URL}/traceability`);

    const pagination = page.locator('[data-testid="tracelink-pagination"]');
    // A workspace small enough to fit one page has no pager; nothing to prove.
    if (!(await pagination.isVisible().catch(() => false))) {
      test.info().annotations.push({
        type: 'note',
        description: 'workspace fits on a single page — pagination not exercised',
      });
      return;
    }

    const items = page.locator('[data-testid="tracelink-item"]');
    const status = page.locator('[data-testid="tracelink-pagination-status"]');

    await expect(status).toContainText('Seite 1');
    const firstPageRows = await items.count();
    const firstPageFirstRow = await items.first().innerText();

    await page.locator('[data-testid="tracelink-pagination-next"]').click();

    await expect(status).toContainText('Seite 2');
    // Replacement, not accumulation: the row count stays bounded.
    const secondPageRows = await items.count();
    expect(secondPageRows).toBeLessThanOrEqual(firstPageRows);
    expect(secondPageRows).toBeLessThanOrEqual(100);
    expect(await items.first().innerText()).not.toBe(firstPageFirstRow);

    // Still under the interactive-element cap on page 2.
    const buttonCount = await page.evaluate(
      () => document.querySelectorAll('button').length
    );
    expect(buttonCount).toBeLessThanOrEqual(MAX_INTERACTIVE_ELEMENTS);
  });
});
