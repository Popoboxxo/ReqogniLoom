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
import {
  getAuthToken,
  setWorkspaceId,
  SEEDED_WORKSPACE_ID,
} from "../helpers/auth";
import { createSmokeSession } from "../helpers/smoke-setup";
import { deleteRequirement } from "../helpers/cleanup";

const BACKEND_URL = process.env.BACKEND_URL || "http://localhost:8001";
const FRONTEND_URL = process.env.FRONTEND_URL || "http://localhost:5173";

const session = createSmokeSession();

// A fresh CI database is seeded with the workspace but may hold no requirement
// at all, and the requirement tree renders zero rows for an empty list — the
// "no selection" measurement then had no row to click. Every test in this file
// therefore pins its own requirement, created through the API and surfaced by
// this unique title, exactly like tree-reorder.spec.ts does.
const PREFIX = `E2E-MASTER-DETAIL-${Date.now()}`;

interface CreatedRequirement {
  id: string;
  title: string;
}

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
  let created: CreatedRequirement | null = null;

  test.beforeAll(async () => {
    await session.obtain();
  });

  test.beforeEach(async ({ page, request }) => {
    await setWorkspaceId(page, SEEDED_WORKSPACE_ID);
    await session.apply(page);

    created = null;
    const token = await getAuthToken();
    const response = await request.post(`${BACKEND_URL}/api/v1/requirements/`, {
      headers: { Authorization: `Bearer ${token}` },
      data: {
        workspace_id: SEEDED_WORKSPACE_ID,
        title: PREFIX,
        description: "Created by master-detail-layout.spec.ts",
        category: "Functional",
      },
    });
    expect(response.ok()).toBeTruthy();
    const body = await response.json();
    created = { id: body.id, title: body.title };
  });

  test.afterEach(async ({ request }) => {
    if (!created) return;
    const token = await getAuthToken();
    await deleteRequirement(
      request,
      token,
      created.id,
      "E2E cleanup (master-detail-layout.spec.ts)",
    );
    created = null;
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
    const fixture = created;
    if (!fixture) {
      throw new Error("the requirement fixture was not created in beforeEach");
    }
    await page.setViewportSize({ width: 1440, height: 900 });
    await page.goto(`${FRONTEND_URL}/requirements`);

    // Surface the fixture through the list's own search (the seeded workspace
    // can be empty, and the tree is collapsed/virtualized beyond the first
    // screen) instead of relying on whatever the workspace happens to contain.
    await page.getByTestId("req-list-search-input").fill(fixture.title);
    const row = page.getByTestId(`req-row-${fixture.id}`);
    await expect(row).toBeVisible({ timeout: 15000 });

    const empty = await measureList(page);
    expect(empty.hasDetail, "no selection → no detail pane").toBe(false);
    expect(
      empty.list / empty.content,
      `no-selection list ${empty.list}px of ${empty.content}px (expected ≥ 95 %)`,
    ).toBeGreaterThanOrEqual(0.95);

    await row.click();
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

  // REQ-219 (#2214): the view is a named mode with a deep-link ID; an unknown
  // ID degrades to the default instead of an error state, and the selection is
  // restored after a reload (device cache + server preference).
  test("?view=grid deep-links into the full-width table mode", async ({ page }) => {
    await page.setViewportSize({ width: 1440, height: 900 });
    await page.goto(`${FRONTEND_URL}/requirements?view=grid`);

    await expect(page.getByTestId("artifact-table-view")).toBeVisible({
      timeout: 15000,
    });
    await expect(page.getByTestId("requirements-page")).toHaveAttribute(
      "data-view-mode",
      "grid",
    );
    expect((await measureList(page)).hasDetail).toBe(false);
  });

  test("an unknown ?view=<id> falls back to explorer without an error", async ({
    page,
  }) => {
    await page.setViewportSize({ width: 1440, height: 900 });
    await page.goto(`${FRONTEND_URL}/requirements?view=not-a-mode`);

    await expect(page.getByTestId("requirements-page")).toHaveAttribute(
      "data-view-mode",
      "explorer",
      { timeout: 15000 },
    );
    await expect(page.getByTestId("artifact-table-view")).toHaveCount(0);
    await expect(page.getByTestId("req-list-search-input")).toBeVisible({
      timeout: 15000,
    });
  });

  test("the selected mode survives a reload", async ({ page }) => {
    await page.setViewportSize({ width: 1440, height: 900 });
    await page.goto(`${FRONTEND_URL}/requirements`);
    await page.getByTestId("req-view-toggle-table").click();
    await expect(page.getByTestId("artifact-table-view")).toBeVisible({
      timeout: 15000,
    });

    await page.reload();
    await expect(page.getByTestId("requirements-page")).toHaveAttribute(
      "data-view-mode",
      "grid",
      { timeout: 15000 },
    );
    await expect(page.getByTestId("artifact-table-view")).toBeVisible({
      timeout: 15000,
    });

    // Leave the shared seeded account on the default mode: the choice is a
    // per-user preference, so a leftover "grid" would leak into later specs.
    await page.getByTestId("req-view-toggle-list").click();
    await expect(page.getByTestId("artifact-table-view")).toHaveCount(0, {
      timeout: 15000,
    });
  });
});
