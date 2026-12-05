// #2212 / #2218 — master-detail width contract on the Requirements route.
//
// Two layout states, both measured against the real browser:
//
//   * table view is a full-width page mode (issue #2212): the list column and
//     therefore the table occupy (almost) the whole content width and there is
//     no empty detail pane;
//   * list view with no route selection hands the full width to the tree, and
//     only a selection restores the split (#2218).
//
// The same state is pinned at unit level in
// `frontend/src/components/RequirementEditors/RequirementEditors.layout.test.tsx`.
import { test, expect, type Page } from "../helpers/test-base";
import { setWorkspaceId, SEEDED_WORKSPACE_ID } from "../helpers/auth";
import { createSmokeSession } from "../helpers/smoke-setup";

const FRONTEND_URL = process.env.FRONTEND_URL || "http://localhost:5173";

const session = createSmokeSession();

const VIEWPORTS = [
  { label: "1440x900", width: 1440, height: 900 },
  { label: "1024x768", width: 1024, height: 768 },
] as const;

interface Widths {
  list: number;
  content: number;
  documentScrollWidth: number;
  innerWidth: number;
  hasDetail: boolean;
}

async function measureList(page: Page): Promise<Widths> {
  return page.evaluate(() => {
    const list = document.querySelector<HTMLElement>(
      '[data-testid="splitview-list"]',
    );
    if (!list) throw new Error("splitview-list not rendered");
    const root = list.parentElement;
    if (!root) throw new Error("splitview-list has no layout parent");
    return {
      list: list.getBoundingClientRect().width,
      content: root.getBoundingClientRect().width,
      documentScrollWidth: document.documentElement.scrollWidth,
      innerWidth: window.innerWidth,
      hasDetail:
        document.querySelector('[data-testid="splitview-detail"]') !== null,
    };
  });
}

test.describe("@layout master-detail widths (#2212 / #2218)", () => {
  test.beforeAll(async () => {
    await session.obtain();
  });

  test.beforeEach(async ({ page }) => {
    await setWorkspaceId(page, SEEDED_WORKSPACE_ID);
    await session.apply(page);
  });

  for (const viewport of VIEWPORTS) {
    test(`table view takes the content width at ${viewport.label}`, async ({
      page,
    }) => {
      await page.setViewportSize({
        width: viewport.width,
        height: viewport.height,
      });
      await page.goto(`${FRONTEND_URL}/requirements`);
      await expect(page.getByTestId("req-view-toggle-table")).toBeVisible({
        timeout: 15000,
      });

      await page.getByTestId("req-view-toggle-table").click();
      try {
        await expect(page.getByTestId("artifact-table-view")).toBeVisible({
          timeout: 15000,
        });

        const widths = await measureList(page);
        expect(
          widths.list / widths.content,
          `table column ${widths.list}px of ${widths.content}px content ` +
            `(expected ≥ 95 %) — ${JSON.stringify(widths)}`,
        ).toBeGreaterThanOrEqual(0.95);
        expect(
          widths.hasDetail,
          "table mode must not render a detail pane",
        ).toBe(false);
        expect(
          widths.documentScrollWidth,
          "the full-width table must not overflow the document horizontally",
        ).toBeLessThanOrEqual(widths.innerWidth + 1);
        await expect(page.getByTestId("splitview-detail")).toHaveCount(0);
      } finally {
        await page.getByTestId("req-view-toggle-list").click();
      }
    });
  }

  test("without a selection the list owns the width; a row restores the split", async ({
    page,
  }) => {
    await page.setViewportSize({ width: 1440, height: 900 });
    await page.goto(`${FRONTEND_URL}/requirements`);

    const firstRow = page.locator('[data-testid^="req-row-"]').first();
    await expect(firstRow).toBeVisible({ timeout: 15000 });

    const empty = await measureList(page);
    expect(empty.hasDetail, "no selection → no detail pane").toBe(false);
    expect(
      empty.list / empty.content,
      `no-selection list ${empty.list}px of ${empty.content}px (expected ≥ 95 %)`,
    ).toBeGreaterThanOrEqual(0.95);

    await firstRow.click();
    await expect(page.getByTestId("splitview-detail")).toBeVisible({
      timeout: 10000,
    });
    await expect(page).toHaveURL(/\/requirements\/[^/]+$/);

    const selected = await measureList(page);
    expect(selected.hasDetail).toBe(true);
    expect(
      selected.list,
      `selection must narrow the list (${selected.list}px) below the full-width ` +
        `no-selection state (${empty.list}px)`,
    ).toBeLessThan(empty.list);
    expect(selected.list).toBeLessThanOrEqual(empty.content * 0.8);
  });
});
