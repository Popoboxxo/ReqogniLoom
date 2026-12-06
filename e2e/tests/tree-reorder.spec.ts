// P1 Task 1.7: reordering and re-parenting in the requirement tree.
//
// The keyboard path (Alt+↑/↓) is what this spec drives instead of HTML5
// drag-and-drop: it is the documented, deterministic alternative to dragging
// (WCAG 2.1.1 / 2.5.7) and it exercises the same `WorkspaceTree` → `onReorder`
// → `POST /artifacts/{id}/move/` path a drop uses.
//
// The three fixtures are real requirements created through the API and filtered
// into view by their unique title prefix, so the sibling block under test is
// exactly those three — the seeded workspace has hundreds of root requirements
// and the tree is virtualized.
import { test, expect, type Page } from '../helpers/test-base';
import {
  loginAsAdmin,
  getAuthToken,
  setWorkspaceId,
  SEEDED_WORKSPACE_ID,
} from '../helpers/auth';
// #2169/#947: the shared helper sends the `change_reason` the extended preset
// mandates on a delete (#604) and reports a non-2xx instead of swallowing it.
import { deleteRequirement } from '../helpers/cleanup';

const BACKEND_URL = process.env.BACKEND_URL || 'http://localhost:8001';
const FRONTEND_URL = process.env.FRONTEND_URL || 'http://localhost:5173';

const PREFIX = `E2E-RECORDER-${Date.now()}`;

interface CreatedRequirement {
  id: string;
  title: string;
}

/** Tree row ids in the order the tree renders them (DOM order = sort order). */
async function treeOrder(page: Page): Promise<string[]> {
  return page
    .locator('[data-testid^="req-list-tree-node-"]')
    .evaluateAll((elements) =>
      elements.map((el) => el.getAttribute('data-testid') ?? ''),
    );
}

/** Index of `req`'s row inside the rendered order. */
async function positionOf(page: Page, req: CreatedRequirement): Promise<number> {
  const order = await treeOrder(page);
  return order.indexOf(`req-list-tree-node-${req.id}`);
}

test.describe('WorkspaceTree reorder (P1 Task 1.7)', () => {
  let created: CreatedRequirement[] = [];

  test.beforeEach(async ({ request }) => {
    created = [];
    const token = await getAuthToken();
    for (const suffix of ['A', 'B', 'C']) {
      const response = await request.post(`${BACKEND_URL}/api/v1/requirements/`, {
        headers: { Authorization: `Bearer ${token}` },
        data: {
          workspace_id: SEEDED_WORKSPACE_ID,
          title: `${PREFIX}-${suffix}`,
          description: 'Created by tree-reorder.spec.ts',
          category: 'Functional',
        },
      });
      expect(response.ok()).toBeTruthy();
      const body = await response.json();
      created.push({ id: body.id, title: body.title });
    }
  });

  test.afterEach(async ({ request }) => {
    const token = await getAuthToken();
    for (const req of created) {
      // A body-less DELETE is answered with 400 under the seeded workspace's
      // `extended` preset (#604); the helper sends the reason.
      await deleteRequirement(request, token, req.id, 'E2E cleanup (tree-reorder.spec.ts)');
    }
  });

  test('Alt+ArrowDown reorders a sibling and the order survives a reload', async ({
    page,
  }) => {
    await setWorkspaceId(page, SEEDED_WORKSPACE_ID);
    await loginAsAdmin(page);
    await page.goto(`${FRONTEND_URL}/requirements`);

    // Narrow the tree to the three fixtures (appended last, in creation order).
    await page.getByTestId('req-list-search-input').fill(PREFIX);
    await expect(
      page.getByTestId(`req-list-tree-node-${created[0].id}`),
    ).toBeVisible({ timeout: 10000 });

    await expect
      .poll(async () => treeOrder(page))
      .toEqual(created.map((req) => `req-list-tree-node-${req.id}`));

    // Move the first row down one step. The tree's rows carry a roving
    // tabindex, so a keyboard user enters the tree by focusing the row — which
    // is what the assertion below pins before the shortcut is pressed (a plain
    // click selects the row but leaves DOM focus on the document, because the
    // custom row content is a non-focusable div).
    const firstRow = page.getByTestId(`req-list-tree-node-${created[0].id}`);
    await firstRow.click();
    await firstRow.focus();
    await expect(firstRow).toBeFocused();
    // Regression (PR #2207): selecting a row navigates to
    // `/requirements/<id>`, and the shell's SPA route-change handler used to
    // hand focus to `<main>` unconditionally. The row kept `tabindex="0"` and
    // `aria-selected="true"` but `document.activeElement` became `<main>`, so
    // the shortcut below was keyed into the landmark and never reached the
    // tree's delegated handler on `<ul role="tree">`. The hand-over must leave
    // focus alone when it is already inside `<main>`; give it time to land so a
    // late steal cannot hide behind the assertion's first poll.
    await page.waitForTimeout(500);
    await expect(firstRow).toBeFocused();
    await expect(firstRow).toHaveAttribute(
      'aria-keyshortcuts',
      'Alt+ArrowUp Alt+ArrowDown',
    );
    // The tree applies the step move OPTIMISTICALLY and only then awaits
    // `POST /api/v1/artifacts/{id}/move/` (WorkspaceTree.forwardReorder). The
    // DOM therefore reorders before the write has landed, and a `reload()`
    // issued in that window aborts the in-flight request, so the assertion
    // below ("the order survives a reload") would read the pre-move state.
    // Wait for the write's own response — that is the fact the reload has to
    // see, not the optimistic frame.
    const moveResponse = page.waitForResponse(
      (response) =>
        response.request().method() === 'POST' &&
        /\/artifacts\/[^/]+\/move\/$/.test(new URL(response.url()).pathname),
      { timeout: 15000 },
    );
    await page.keyboard.press('Alt+ArrowDown');
    expect((await moveResponse).ok()).toBe(true);

    await expect
      .poll(async () => positionOf(page, created[0]))
      .toBe(1);

    const afterMove = await treeOrder(page);
    expect(afterMove).toEqual([
      `req-list-tree-node-${created[1].id}`,
      `req-list-tree-node-${created[0].id}`,
      `req-list-tree-node-${created[2].id}`,
    ]);

    // The position is persisted server-side (sort_key), not just in the UI.
    await page.reload();
    await page.getByTestId('req-list-search-input').fill(PREFIX);
    await expect
      .poll(async () => treeOrder(page))
      .toEqual([
        `req-list-tree-node-${created[1].id}`,
        `req-list-tree-node-${created[0].id}`,
        `req-list-tree-node-${created[2].id}`,
      ]);
  });
});
