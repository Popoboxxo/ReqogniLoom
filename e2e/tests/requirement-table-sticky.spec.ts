// Issue #2107 — the requirement table keeps its identifier column in view.
//
// Detected symptom: the requirement table is ~2.5k px wide on every viewport
// (390/768/1024), so the title and the system id started far outside the
// visible area and both scrolled away with the table body. The fix pins the
// definition's `identification` column (title) to the container's left edge.
//
// What this spec guards, per viewport:
//   1. exactly one column is marked as the pinned one, and it is `title`
//      (not the checkbox column, not the first metadata column);
//   2. the table really overflows its own container horizontally (otherwise
//      the pin would be a no-op and the assertions below would pass vacuously);
//   3. after a horizontal scroll the pinned cell sits on the container's left
//      edge and `elementFromPoint` at that spot resolves *inside* it — i.e. the
//      cell covers the scrolled-under columns rather than being covered;
//   4. it stays pinned at maximum scroll and the header row stays pinned
//      vertically while the body scrolls;
//   5. the pin introduces no document-level horizontal overflow (the guard from
//      `mobile-overflow.spec.ts` — the table keeps scrolling in its own box).
//
// Every test seeds its own workspace and one requirement (same pattern as
// `requirement-mobile-deeplink.spec.ts`) so it never depends on mutable demo
// seed data.
//
// List-only validation (no live stack needed):
//   cd e2e && npx playwright test requirement-table-sticky --list

import { test, expect, type APIRequestContext, type Page } from '../helpers/test-base';
import {
  closeWorkspace,
  createIsolatedWorkspace,
  deleteWorkspace,
  getAuthToken,
  loginAsAdmin,
  setWorkspaceId,
} from '../helpers/auth';

const BACKEND_URL = process.env.BACKEND_URL || 'http://localhost:8001';
const FRONTEND_URL = process.env.FRONTEND_URL || 'http://localhost:5173';

const SCROLLER = '[data-testid="artifact-table-scroll"]';
const STICKY_CELL = 'tbody td[data-sticky-column]';
const STICKY_HEADER = 'thead th[data-sticky-column]';

/** The viewports issue #2107 measured (phone, tablet, desktop). */
const VIEWPORTS = [
  { label: '390x844', width: 390, height: 844 },
  { label: '768x1024', width: 768, height: 1024 },
  { label: '1440x900', width: 1440, height: 900 },
] as const;

interface Seed {
  workspaceId: string;
  workspaceName: string;
}

interface PinMeasurement {
  scrollLeft: number;
  maxScrollLeft: number;
  stickyCellLeft: number;
  containerContentLeft: number;
  containerRight: number;
  cellRight: number;
  hitInsideStickyCell: boolean;
  hitText: string | null;
}

let token: string;
let seed: Seed;

test.beforeAll(async ({ request }) => {
  token = await getAuthToken();
  const workspaceName = `e2e-table-sticky-${Date.now()}-${Math.random()
    .toString(36)
    .slice(2, 8)}`;
  const workspaceId = await createIsolatedWorkspace(token, workspaceName);
  seed = { workspaceId, workspaceName };

  const created = await request.post(`${BACKEND_URL}/api/v1/requirements/`, {
    headers: { Authorization: `Bearer ${token}` },
    data: {
      workspace_id: workspaceId,
      title: `E2E sticky identifier requirement ${Date.now()}`,
      description: 'Issue #2107 sticky identifier column fixture.',
      category: 'Functional',
    },
  });
  expect(
    created.ok(),
    `requirement seed failed: POST /api/v1/requirements/ -> ${created.status()} ${await created.text()}`
  ).toBeTruthy();
});

test.afterAll(async () => {
  const deleted = await deleteWorkspace(token, seed.workspaceId, seed.workspaceName);
  if (!deleted) await closeWorkspace(token, seed.workspaceId);
});

/**
 * Put the table scroller in the viewport, then scroll it horizontally and
 * report where the pinned cell, the container and the hit test end up.
 *
 * The `requestAnimationFrame` pair lets Chromium settle sticky positioning
 * after the programmatic scroll — reading the rect in the same task returns the
 * pre-scroll layout on some runs.
 */
async function measurePin(
  page: Page,
  scrollLeft: number
): Promise<PinMeasurement> {
  return page.evaluate(async (target: number) => {
    const scroller = document.querySelector<HTMLElement>(
      '[data-testid="artifact-table-scroll"]'
    );
    // A11Y-09: the pinned identity cell is a row header (<th scope="row">),
    // so match either cell element by the data attribute, not the tag.
    const cell = document.querySelector<HTMLTableCellElement>(
      'tbody [data-sticky-column]'
    );
    if (!scroller) throw new Error('artifact table scroll container not rendered');
    if (!cell) throw new Error('no pinned identifier cell rendered');

    scroller.scrollIntoView({ block: 'center' });
    scroller.scrollTop = 0;
    scroller.scrollLeft = target;
    await new Promise<void>((resolve) =>
      requestAnimationFrame(() => requestAnimationFrame(() => resolve()))
    );

    const border = Number.parseFloat(
      getComputedStyle(scroller).borderLeftWidth || '0'
    );
    const containerRect = scroller.getBoundingClientRect();
    const cellRect = cell.getBoundingClientRect();
    const hit = document.elementFromPoint(
      cellRect.left + Math.min(4, cellRect.width / 2),
      cellRect.top + cellRect.height / 2
    );

    return {
      scrollLeft: Math.round(scroller.scrollLeft),
      maxScrollLeft: Math.round(scroller.scrollWidth - scroller.clientWidth),
      stickyCellLeft: Math.round(cellRect.left * 10) / 10,
      containerContentLeft:
        Math.round((containerRect.left + border) * 10) / 10,
      containerRight: Math.round(containerRect.right * 10) / 10,
      cellRight: Math.round(cellRect.right * 10) / 10,
      hitInsideStickyCell: hit !== null && cell.contains(hit),
      hitText: hit ? hit.textContent?.trim().slice(0, 60) ?? null : null,
    };
  }, scrollLeft);
}

test.describe('issue #2107 — requirement table identifier column stays pinned', () => {
  for (const viewport of VIEWPORTS) {
    test(`pins the title column at ${viewport.label}`, async ({ page }) => {
      await setWorkspaceId(page, seed.workspaceId);
      await page.setViewportSize({ width: viewport.width, height: viewport.height });
      await loginAsAdmin(page);
      await page.goto(`${FRONTEND_URL}/requirements`);

      // Real user path: switch the list/table toggle, no localStorage shortcut.
      await page.getByTestId('req-view-toggle-table').click();
      await expect(page.getByTestId('artifact-table')).toBeVisible();

      const stickyHeaders = page.locator(STICKY_HEADER);
      await expect(
        stickyHeaders,
        'exactly one column may be marked as the pinned identifier column'
      ).toHaveCount(1);
      await expect(
        stickyHeaders,
        'the pinned column must be the requirement title, not the checkbox or ' +
          'a metadata column'
      ).toHaveAttribute('data-sticky-column', 'title');

      // The pin is only meaningful when the table actually overflows.
      const overflow = await page.evaluate(() => {
        const scroller = document.querySelector<HTMLElement>(
          '[data-testid="artifact-table-scroll"]'
        );
        if (!scroller) throw new Error('artifact table scroll container not rendered');
        return {
          scrollWidth: scroller.scrollWidth,
          clientWidth: scroller.clientWidth,
          documentScrollWidth: document.documentElement.scrollWidth,
          innerWidth: window.innerWidth,
        };
      });
      expect(
        overflow.scrollWidth,
        'the table must scroll inside its own container at this viewport'
      ).toBeGreaterThan(overflow.clientWidth);
      expect(
        overflow.documentScrollWidth,
        'the pinned column must not create document-level horizontal overflow ' +
          '(guard from mobile-overflow.spec.ts)'
      ).toBeLessThanOrEqual(overflow.innerWidth + 1);

      // A mid-scroll and a max-scroll sample: the cell must be pinned in both.
      for (const sample of [900, 100000]) {
        const pin = await measurePin(page, sample);
        expect(
          pin.scrollLeft,
          `sanity: the container must have scrolled (${JSON.stringify(pin)})`
        ).toBeGreaterThan(0);
        expect(
          Math.abs(pin.stickyCellLeft - pin.containerContentLeft),
          `the pinned title cell must sit on the container's left edge at ` +
            `scrollLeft=${pin.scrollLeft} (${JSON.stringify(pin)})`
        ).toBeLessThanOrEqual(2);
        expect(
          pin.hitInsideStickyCell,
          'elementFromPoint on the pinned cell must resolve inside it — the ' +
            `scrolled-under columns must not paint over it (hit: ${pin.hitText})`
        ).toBe(true);
        expect(
          pin.cellRight,
          'the pinned cell must stay inside the visible container width'
        ).toBeLessThanOrEqual(pin.containerRight + 1);
      }

      // Vertical scrolling keeps the header row (title included) pinned.
      const headerPinned = await page.evaluate(async () => {
        const scroller = document.querySelector<HTMLElement>(
          '[data-testid="artifact-table-scroll"]'
        );
        const header = document.querySelector<HTMLElement>('thead th[data-sticky-column]');
        if (!scroller || !header) throw new Error('header or scroller missing');
        scroller.scrollTop = scroller.scrollHeight;
        await new Promise<void>((resolve) =>
          requestAnimationFrame(() => requestAnimationFrame(() => resolve()))
        );
        const containerTop = scroller.getBoundingClientRect().top;
        const headerTop = header.getBoundingClientRect().top;
        scroller.scrollTop = 0;
        return { containerTop, headerTop };
      });
      expect(
        Math.abs(headerPinned.headerTop - headerPinned.containerTop),
        'the pinned column header must stay on the container top while the body scrolls'
      ).toBeLessThanOrEqual(2);
    });
  }
});
