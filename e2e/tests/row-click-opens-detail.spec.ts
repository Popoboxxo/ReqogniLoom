// GitHub #2115 (S2-10) — a pointer click on the row CONTENT must open the
// detail, exactly like a click on `req-list-tree-node-<id>` does.
//
// Root cause it pins: the row's identifier line (`.idGroup` in <ArtifactRow>)
// carried a propagation guard, so every click landing on it was swallowed.
// On a desktop-width row that line sits at the row's geometric centre — which
// is precisely where a pointer click / an automated click lands — so clicking
// the row neither selected it nor opened its detail, while clicking the tree
// node (whose label is outside the row slot) worked.
//
// The spec drives the real panel, so the assertion is the URL the user sees,
// not a testid: `/requirements` -> `/requirements/<id>`. The row's inner
// controls (copy, group-add) must stay standalone and must NOT open it.
import { test, expect } from '../helpers/test-base';
import {
  loginAsAdmin,
  getAuthToken,
  setWorkspaceId,
  waitForWorkspaceReady,
  SEEDED_WORKSPACE_ID,
} from '../helpers/auth';
// #2169/#947: the shared helper sends the `change_reason` the extended preset
// mandates on a delete (#604) and reports a non-2xx instead of swallowing it.
import { deleteRequirement } from '../helpers/cleanup';

const BACKEND_URL = process.env.BACKEND_URL || 'http://localhost:8001';
const FRONTEND_URL = process.env.FRONTEND_URL || 'http://localhost:5173';

const PREFIX = `E2E-ROWCLICK-${Date.now()}`;

interface Fixture {
  id: string;
  title: string;
}

let fixture: Fixture;

test.beforeEach(async ({ request }) => {
  const token = await getAuthToken();
  const response = await request.post(`${BACKEND_URL}/api/v1/requirements/`, {
    headers: { Authorization: `Bearer ${token}` },
    data: {
      workspace_id: SEEDED_WORKSPACE_ID,
      title: `${PREFIX} row click target`,
      description: 'Created by row-click-opens-detail.spec.ts (#2115)',
      category: 'Functional',
    },
  });
  expect(response.ok(), `seed failed: ${await response.text()}`).toBeTruthy();
  const body = await response.json();
  fixture = { id: body.id, title: body.title };
});

test.afterEach(async ({ request }) => {
  const token = await getAuthToken();
  // A body-less DELETE is answered with 400 under the seeded workspace's
  // `extended` preset (#604); the helper sends the reason.
  await deleteRequirement(
    request,
    token,
    fixture.id,
    'E2E cleanup (row-click-opens-detail.spec.ts)'
  );
});

/** Open /requirements narrowed to the one fixture row. */
async function openSeededList(page: import('@playwright/test').Page): Promise<void> {
  await setWorkspaceId(page, SEEDED_WORKSPACE_ID);
  await loginAsAdmin(page);
  await page.goto(`${FRONTEND_URL}/requirements`);
  // #2341: the pinned workspace is adopted asynchronously; a search typed
  // before that is discarded when the validated id arrives and the
  // workspace-scoped list state is re-read.
  await waitForWorkspaceReady(page);
  await page.getByTestId('req-list-search-input').fill(PREFIX);
  await expect(page.getByTestId(`req-row-${fixture.id}`)).toBeVisible({ timeout: 10000 });
}

test.describe('@rowclick #2115 req-row click opens the detail', () => {
  test('a click on the row body opens the detail', async ({ page }) => {
    await openSeededList(page);
    // Playwright clicks the element's centre — the documented repro point.
    await page.getByTestId(`req-row-${fixture.id}`).click();

    await expect(page).toHaveURL(new RegExp(`/requirements/${fixture.id}$`));
    await expect(page.getByTestId('splitview-detail')).toBeVisible();
  });

  test('a click on the row identifier line opens the detail', async ({ page }) => {
    await openSeededList(page);
    await page.getByTestId(`req-row-${fixture.id}-id`).click();

    await expect(page).toHaveURL(new RegExp(`/requirements/${fixture.id}$`));
  });

  test('the row inner controls stay standalone and open no detail', async ({ page }) => {
    await openSeededList(page);
    const treeNode = page.getByTestId(`req-list-tree-node-${fixture.id}`);
    await expect(treeNode).toHaveAttribute('aria-selected', 'false');

    // Copy control: copies, never selects.
    await page.getByTestId(`req-row-${fixture.id}-id-copy`).click();
    await expect(page).toHaveURL(/\/requirements$/);
    await expect(treeNode).toHaveAttribute('aria-selected', 'false');

    // Row action (group-add): opens its own dialog, never selects.
    await page.getByTestId(`req-row-group-${fixture.id}`).click();
    await expect(page.getByTestId('add-to-group-dialog')).toBeVisible();
    await expect(treeNode).toHaveAttribute('aria-selected', 'false');
    await expect(page).toHaveURL(/\/requirements$/);
    await page.getByTestId('group-add-done-btn').click();
    await expect(page.getByTestId('add-to-group-dialog')).toBeHidden();
  });

  test('the tree node still opens the detail (no regression of the working path)', async ({
    page,
  }) => {
    await openSeededList(page);
    await page.getByTestId(`req-list-tree-node-${fixture.id}`).click();

    await expect(page).toHaveURL(new RegExp(`/requirements/${fixture.id}$`));
  });
});
