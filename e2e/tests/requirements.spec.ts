// REQ-L1-002, REQ-L2-AS-003: Requirements CRUD
import { test, expect } from '../helpers/test-base';
import { loginAsAdmin, getAuthToken, setWorkspaceId, SEEDED_WORKSPACE_ID } from '../helpers/auth';
import { collapseInspector } from '../helpers/inspector';
// #2169/#947: the shared helper sends the `change_reason` the extended preset
// mandates on a delete (#604) and reports a non-2xx instead of swallowing it.
import { deleteRequirement } from '../helpers/cleanup';

const BACKEND_URL = process.env.BACKEND_URL || 'http://localhost:8001';
const FRONTEND_URL = process.env.FRONTEND_URL || 'http://localhost:5173';

test.describe('Requirements Management', () => {
  test.beforeEach(async ({ page }) => {
    // Inject real workspace ID so WorkspaceContext uses the seeded workspace
    await setWorkspaceId(page, SEEDED_WORKSPACE_ID);
    await loginAsAdmin(page);
  });

  test('[REQ-L1-002] requirements list page loads', async ({ page }) => {
    await page.goto(`${FRONTEND_URL}/requirements`);
    await expect(page.locator('body')).toBeVisible();
    // The create button must be present
    await expect(page.locator('[data-testid="create-req-btn"]')).toBeVisible({ timeout: 10000 });
  });

  test('[REQ-L1-002] can open new requirement form', async ({ page }) => {
    await page.goto(`${FRONTEND_URL}/requirements`);
    // "+ New" opens an inline quick-create form first; Save navigates to
    // /requirements/:id where the title input renders.
    await page.locator('[data-testid="create-req-btn"]').click();
    await page.locator('[data-testid="req-new-title-input"]').fill('E2E New Requirement Form');
    await page.locator('[data-testid="req-new-save-btn"]').click();
    await expect(page.locator('[data-testid="artifact-field-title"]')).toBeVisible({ timeout: 10000 });
  });

  test('[REQ-L1-002] create requirement via API', async ({ request }) => {
    const token = await getAuthToken();
    const response = await request.post(`${BACKEND_URL}/api/v1/requirements/`, {
      headers: { Authorization: `Bearer ${token}` },
      data: {
        workspace_id: SEEDED_WORKSPACE_ID,
        title: 'E2E Test Requirement',
        description: 'Created by Playwright E2E test',
        category: 'Functional',
      },
    });
    expect(response.ok()).toBeTruthy();
    const body = await response.json();
    expect(body.id).toBeDefined();
    expect(body.title).toBe('E2E Test Requirement');

    // Cleanup. A body-less DELETE is answered with 400 under the seeded
    // workspace's `extended` preset (#604), which is why the helper sends a
    // reason.
    await deleteRequirement(request, token, body.id, 'E2E cleanup (requirements.spec.ts)');
  });

  test('[REQ-L1-002] create and edit requirement via UI', async ({ page }) => {
    await page.goto(`${FRONTEND_URL}/requirements`);
    await page.locator('[data-testid="create-req-btn"]').click();
    await page.locator('[data-testid="req-new-title-input"]').fill('E2E Create And Edit Requirement');
    await page.locator('[data-testid="req-new-save-btn"]').click();

    // Wait for navigation to /requirements/:id and the title input to appear
    await expect(page.locator('[data-testid="artifact-field-title"]')).toBeVisible({ timeout: 10000 });
    // #1762 (M1): the artifact inspector covers the detail area with a sheet
    // (and makes it `inert`) at the 1280 px E2E viewport. Collapse it before
    // typing — a fill() on an inert input silently keeps the old value.
    await collapseInspector(page);
    await page.locator('[data-testid="artifact-field-title"]').fill('UI E2E Requirement');

    // Save
    await page.locator('[data-testid="artifact-form-save"]').click();
    // After save, the form persists or navigates — title field should have the value
    await expect(page.locator('[data-testid="artifact-field-title"]')).toHaveValue('UI E2E Requirement', { timeout: 8000 });
  });

  test('[REQ-2223/2224] filter language and lifecycle axis are separate controls', async ({ page }) => {
    await page.goto(`${FRONTEND_URL}/requirements`);
    // #2224: the free-text filter expression input.
    const expression = page.locator('[data-testid="req-list-filter-expression"]');
    await expect(expression).toBeVisible({ timeout: 10000 });
    // #2223: the lifecycle axis has its own control (workflow "Status" stays a
    // separate select in the toolbar).
    const lifecycle = page.locator('[data-testid="req-list-lifecycle"]');
    await expect(lifecycle).toBeVisible();
    await expect(lifecycle).toHaveValue('active');

    // An unknown field is rejected with a typed, positioned server error.
    await expression.fill('thisFieldDoesNotExist == "x"');
    await expect(page.locator('[data-testid="req-list-filter-error"]')).toBeVisible({
      timeout: 8000,
    });

    // Clearing the expression removes the error again.
    await expression.fill('');
    await expect(page.locator('[data-testid="req-list-filter-error"]')).toHaveCount(0);
  });
});
