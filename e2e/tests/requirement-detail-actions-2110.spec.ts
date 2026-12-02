// Issue #2110 [UI][beta.8][MEDIUM]: die Ableiten-/KI-Aktionen liegen weit
// unterhalb des ersten Viewports.
//
// The beta.8 measurement (1440x900, extended/de-DE demo workspace) put
// `req-derive-btn` at y≈4660 and `req-ai-derive-btn` / `req-derive-testcase-btn`
// at y≈4820 — i.e. three screens down the single scrolling detail column
// (`.detailScroll`, 3791px of content in a 718px scrollport), with no sticky or
// toolbar placement to reach them without a long scroll.
//
// This spec is the regression guard for the fix: the three actions now live in
// the route's detail toolbar (`[data-testid="requirement-action-bar"]`, directly
// under the artifact head), so on opening a requirement at the issue's viewport
// each one is inside the viewport AND is the element a click at its centre
// actually hits (an in-viewport rect alone would also pass for a covered or
// clipped button).

import { test, expect, request, type Page } from '../helpers/test-base';
import {
  getAuthToken,
  loginAsAdmin,
  setWorkspaceId,
  SEEDED_WORKSPACE_ID,
} from '../helpers/auth';

const FRONTEND_URL = process.env.FRONTEND_URL || 'http://localhost:5173';
const BACKEND_URL = process.env.BACKEND_URL || 'http://localhost:8001';

/** The issue's own viewport (1440x900). */
const ISSUE_VIEWPORT = { width: 1440, height: 900 };

/** Every action the issue measured, by test id. */
const ACTION_TEST_IDS = [
  'req-derive-btn',
  'req-ai-derive-btn',
  'req-derive-testcase-btn',
] as const;

/**
 * Id of a requirement to open, resolved over the API.
 *
 * Deliberately NOT created through the UI: this spec is about where the actions
 * render, and a browser-side POST would make it depend on the dev server's
 * origin being in the backend's CSRF trust list (a real trap when the local
 * frontend runs on a port other than 5173). The Bearer-token API request has no
 * such dependency, and the seeded workspace always has requirements.
 */
async function firstSeededRequirementId(): Promise<string> {
  const token = await getAuthToken();
  const ctx = await request.newContext({ baseURL: BACKEND_URL });
  try {
    const response = await ctx.get(
      `/api/v1/requirements/?workspace_id=${SEEDED_WORKSPACE_ID}&page_size=1`,
      { headers: { Authorization: `Bearer ${token}` } },
    );
    expect(response.ok(), 'seeded workspace must list requirements').toBeTruthy();
    const body = (await response.json()) as {
      items?: Array<{ id: string }>;
      results?: Array<{ id: string }>;
    };
    const items = body.items ?? body.results ?? [];
    expect(items.length, 'seeded workspace must contain a requirement').toBeGreaterThan(0);
    return items[0].id;
  } finally {
    await ctx.dispose();
  }
}

/** Open one requirement's detail route at the issue's viewport. */
async function openRequirementDetail(page: Page, requirementId: string): Promise<void> {
  await page.goto(`${FRONTEND_URL}/requirements/${requirementId}`);
  // The toolbar is the surface under test — wait for it, not for the form.
  // Generous budget on purpose: a cold Vite dev server has to transform the
  // whole requirement route on first navigation, which regularly exceeds the
  // 15s default `expect` timeout on a fresh server (the second test in a run is
  // warm). This asserts WHERE the actions render, not how fast the server is.
  await expect(page.locator('[data-testid="requirement-action-bar"]')).toBeVisible({
    timeout: 45000,
  });
}

test.describe('[#2110] requirement derive/AI actions are in the first viewport', () => {
  // Cold dev server + the requirement detail route's module graph: see the
  // comment on the toolbar wait below.
  test.describe.configure({ timeout: 90_000 });
  test.use({ viewport: ISSUE_VIEWPORT });

  test.beforeEach(async ({ page }) => {
    await setWorkspaceId(page, SEEDED_WORKSPACE_ID);
    await loginAsAdmin(page);
  });

  test('all three actions render inside the detail toolbar, on screen and clickable', async ({
    page,
  }) => {
    await openRequirementDetail(page, await firstSeededRequirementId());

    const viewportHeight = page.viewportSize()?.height ?? ISSUE_VIEWPORT.height;
    const viewportWidth = page.viewportSize()?.width ?? ISSUE_VIEWPORT.width;
    const bar = page.locator('[data-testid="requirement-action-bar"]');

    for (const testId of ACTION_TEST_IDS) {
      const action = page.locator(`[data-testid="${testId}"]`);
      await expect(action, `${testId} must exist for an editor`).toBeVisible();

      // 1) It is part of the toolbar, not of the long form/trace-link column.
      await expect(bar.locator(`[data-testid="${testId}"]`)).toHaveCount(1);

      // 2) Its rect is fully inside the viewport the issue measured at.
      const box = await action.boundingBox();
      expect(box, `${testId} must have a layout box`).not.toBeNull();
      expect(box!.y, `${testId} starts below the fold`).toBeGreaterThanOrEqual(0);
      expect(
        box!.y + box!.height,
        `${testId} ends below the ${viewportHeight}px fold`,
      ).toBeLessThanOrEqual(viewportHeight);
      expect(box!.x).toBeGreaterThanOrEqual(0);
      expect(box!.x + box!.width).toBeLessThanOrEqual(viewportWidth);

      // 3) A click at its centre really lands on it — a rect inside the
      //    viewport is also true for an element covered by a sticky bar, a
      //    sheet or the SplitView divider.
      const hitSelf = await action.evaluate((el) => {
        const rect = el.getBoundingClientRect();
        const top = document.elementFromPoint(
          rect.left + rect.width / 2,
          rect.top + rect.height / 2,
        );
        return top === el || (top !== null && el.contains(top));
      });
      expect(hitSelf, `${testId} is covered by another element`).toBe(true);
    }
  });

  test('the manual derive form still opens and validates from the toolbar', async ({
    page,
  }) => {
    await openRequirementDetail(page, await firstSeededRequirementId());

    await page.locator('[data-testid="req-derive-btn"]').click();
    const form = page.locator('[data-testid="req-derive-form"]');
    await expect(form).toBeVisible();

    // Same client-side gate as before the move (#2110 only changed placement):
    // a title without an architecture element is refused inline.
    await page.locator('[data-testid="req-derive-title-input"]').fill('ABL-2110');
    await page.locator('[data-testid="req-derive-submit-btn"]').click();
    await expect(form.locator('[role="alert"]')).toBeVisible();

    // And the form is reachable, i.e. its submit button is inside the viewport
    // too — no "open a form that expands below the fold" regression.
    await expect(page.locator('[data-testid="req-derive-submit-btn"]')).toBeInViewport();
  });
});
