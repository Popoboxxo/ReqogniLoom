// Issue #2113 (beta.8 UI audit S2-08) — sidebar density, truncated section
// labels and context-free counters.
//
// Measured on the reported viewport (1440x900) BEFORE the fix:
//   - 10 of 30 sidebar links above the fold (scrollHeight 1658px vs 588px),
//     a row was 34px tall plus a 4px margin (one long label even wrapped to
//     52px),
//   - two group headers were clipped to a fragment: "Requirements
//     Engineering" rendered 132px of 180px, "Architecture & Traceability"
//     132px of 188px (uppercase + 0.05em tracking in a 132px text box),
//   - the connections counters read "Total: 157" — the total counts
//     requirements AND architecture elements, so it contradicts the
//     /requirements count with no way to tell why.
//
// This case pins the three user-visible outcomes at that viewport, not the
// internals: every nav row is a dense single line, no section name is cut off,
// and no counter escapes its container (nor is it a bare number).

import { test, expect, type Page } from '../helpers/test-base';
import { loginAsAdmin, setWorkspaceId, SEEDED_WORKSPACE_ID } from '../helpers/auth';

const FRONTEND_URL = process.env.FRONTEND_URL || 'http://localhost:5173';

/** The viewport the audit measured (issue #2113, "Reproduktion" step 1). */
const ISSUE_VIEWPORT = { width: 1440, height: 900 };

/**
 * Dense row height ceiling. The rule sets `padding-block: --space-1` (4px) +
 * an ~18px line box = 26px; 28 leaves room for font metric differences across
 * platforms while still failing if the old 34px/38px rhythm comes back.
 */
const DENSE_ROW_MAX_PX = 28;

const SCROLL_CONTENT = '[data-testid="sidebar-nav-scroll-content"]';

/**
 * Wait until the nav has settled. The sidebar is filled by two independent
 * async sources (workspace list, preset/role gate); the workspace switcher is
 * the last pinned node to mount, same state-based wait as
 * sidebar-collapsible-groups.spec.ts.
 */
async function waitForNavSettled(page: Page): Promise<void> {
  await expect(
    page.locator('[data-testid="workspace-switcher"]'),
    'the pinned footer (workspace switcher) marks the end of the first render'
  ).toHaveCount(1, { timeout: 20000 });

  await page.evaluate(async (selector) => {
    const el = document.querySelector(selector) as HTMLElement | null;
    if (!el) throw new Error(`nav scroll container ${selector} is not rendered`);
    let last = '';
    for (let stable = 0; stable < 5; ) {
      await new Promise((resolve) => requestAnimationFrame(() => resolve(null)));
      const signature = `${el.clientHeight}:${el.scrollHeight}:${el.querySelectorAll('a').length}`;
      if (signature === last) stable += 1;
      else {
        stable = 0;
        last = signature;
      }
    }
  }, SCROLL_CONTENT);
}

test.describe('Sidebar density and counters (#2113)', () => {
  test.beforeEach(async ({ page }) => {
    await page.setViewportSize(ISSUE_VIEWPORT);
    await setWorkspaceId(page, SEEDED_WORKSPACE_ID);
    await loginAsAdmin(page);
  });

  test('1440x900: nav rows are dense, no section label is cut off', async ({ page }) => {
    await page.goto(`${FRONTEND_URL}/requirements`);
    await page.waitForSelector(SCROLL_CONTENT, { timeout: 20000 });
    await waitForNavSettled(page);

    const nav = await page.evaluate((selector) => {
      const scroll = document.querySelector(selector) as HTMLElement;
      const scrollRect = scroll.getBoundingClientRect();
      const links = Array.from(
        document.querySelectorAll<HTMLAnchorElement>('[data-testid="app-sidebar"] ul a')
      );
      const groups = Array.from(
        document.querySelectorAll<HTMLElement>('[data-testid^="sidebar-group-toggle-"]')
      );
      return {
        totalLinks: links.length,
        visibleLinks: links.filter((a) => {
          const r = a.getBoundingClientRect();
          return r.top >= scrollRect.top - 0.5 && r.bottom <= scrollRect.bottom + 0.5;
        }).length,
        rowHeights: [...new Set(links.map((a) => Math.round(a.getBoundingClientRect().height)))],
        // A label that renders as "…" alone (or as a cut-off fragment) is what
        // the issue reported; both are invisible to `textContent` checks, so
        // compare the painted box against its content box.
        clippedLinks: links
          .filter((a) => a.scrollWidth > a.clientWidth + 1)
          .map((a) => a.textContent?.trim() ?? ''),
        emptyOrEllipsisLinks: links
          .map((a) => (a.textContent ?? '').trim())
          .filter((text) => text.length <= 1 || text === '…' || /^…+$/.test(text)),
        groups: groups.map((button) => {
          const label = button.querySelector('span') as HTMLElement | null;
          return {
            text: (label?.textContent ?? '').trim(),
            clipped: label !== null && label.scrollWidth > label.clientWidth + 1,
            title: button.getAttribute('title'),
          };
        }),
      };
    }, SCROLL_CONTENT);

    // Density: every row is one line of the dense rhythm (was 34px + 4px gap).
    expect(nav.totalLinks, 'the seeded workspace renders its nav').toBeGreaterThan(20);
    for (const height of nav.rowHeights) {
      expect(
        height,
        `nav row heights: ${nav.rowHeights.join('/')} px — expected the dense 26px rhythm`
      ).toBeLessThanOrEqual(DENSE_ROW_MAX_PX);
    }
    // The audit counted 17 of 29 visible at this viewport; the pre-fix
    // measurement on this build was 10. Anything at or below that means the
    // dense rule is gone.
    expect(
      nav.visibleLinks,
      `visible nav links above the fold: ${nav.visibleLinks}/${nav.totalLinks}`
    ).toBeGreaterThan(10);

    // No nav label is invisible or reduced to an ellipsis.
    expect(nav.emptyOrEllipsisLinks).toEqual([]);
    expect(nav.clippedLinks).toEqual([]);

    // Section headers carry their full name — neither clipped nor ellipsised.
    expect(nav.groups.length).toBeGreaterThan(0);
    for (const group of nav.groups) {
      expect(group.text.length, `group "${group.text}" has a visible name`).toBeGreaterThan(1);
      expect(group.text).not.toMatch(/…|\.\.\.$/);
      expect(group.clipped, `group "${group.text}" is clipped`).toBe(false);
      expect(group.title).toBe(group.text);
    }
  });

  test('1440x900: counters stay inside their container and name what they count', async ({
    page,
  }) => {
    await page.goto(`${FRONTEND_URL}/connections`);
    await page.waitForSelector('[data-testid="connection-counters"]', { timeout: 20000 });
    // The counters only fill once the allocation read lands.
    await expect(page.getByTestId('counter-total')).not.toHaveText('');

    const row = page.getByTestId('connection-counters');
    await expect(row).toBeVisible();

    const counters = page.locator('[data-testid="connection-counters"] > span');
    const count = await counters.count();
    expect(count).toBeGreaterThan(0);

    const bar = await page
      .locator('[data-testid="connection-counters"]')
      .evaluate((el) => {
        const container = el.closest('[class*="filterBar"]') ?? el.parentElement;
        if (container === null) throw new Error('no filter-bar container around the counters');
        const r = container.getBoundingClientRect();
        return { left: r.left, right: r.right, top: r.top, bottom: r.bottom };
      });

    for (let i = 0; i < count; i += 1) {
      const counter = counters.nth(i);
      const box = await counter.boundingBox();
      expect(box, `counter ${i} has a rendered box`).not.toBeNull();
      if (box === null) continue;
      // Containment: the whole counter sits inside the filter bar, so no label
      // is cut off at the bar's edge and no number drifts out of its group.
      expect(box.x, `counter ${i} left edge inside the filter bar`).toBeGreaterThanOrEqual(
        bar.left - 0.5
      );
      expect(box.x + box.width, `counter ${i} right edge inside the filter bar`).toBeLessThanOrEqual(
        bar.right + 0.5
      );
      // One counter is one unbroken unit: it never wraps inside a label.
      const lineCount = await counter.evaluate((el) => {
        const styles = getComputedStyle(el);
        const lineHeight = Number.parseFloat(styles.lineHeight);
        if (!Number.isFinite(lineHeight) || lineHeight === 0) return 1;
        return Math.round(el.getBoundingClientRect().height / lineHeight);
      });
      expect(lineCount, `counter ${i} is a single line`).toBe(1);
    }

    // Context, not a bare number: every counter renders "<label>: <value>".
    const texts = await counters.allTextContents();
    for (const text of texts) {
      const normalised = text.replace(/\s+/g, ' ').trim();
      expect(normalised).toMatch(/^[^:]+:\s*\d+$/);
      expect(normalised.length).toBeGreaterThan(2);
    }
    // The model-wide total names its two row kinds instead of the bare word
    // "Gesamt"/"Total" (its value is requirements + architecture elements, so
    // it legitimately differs from the /requirements count).
    await expect(row).toContainText(/(Anforderungen \+ Elemente|Requirements \+ elements)/);
  });
});
