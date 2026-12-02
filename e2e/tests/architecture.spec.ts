// REQ-L1-004, REQ-L2-AS-004: Architecture elements CRUD
import { test, expect } from '../helpers/test-base';
import { loginAsAdmin, getAuthToken, setWorkspaceId, createIsolatedWorkspace } from '../helpers/auth';
import { collapseInspector } from '../helpers/inspector';
// #2169: unchecked writes are silent losses; see helpers/write-response.mjs.
import { assertWriteOk } from '../helpers/write-response.mjs';

const BACKEND_URL = process.env.BACKEND_URL || 'http://localhost:8001';
const FRONTEND_URL = process.env.FRONTEND_URL || 'http://localhost:5173';

test.describe('Architecture Management', () => {
  let workspaceId: string;

  test.beforeEach(async ({ page }) => {
    // Each test gets its own empty workspace so architecture-root creation
    // (invariant [I5]: one root per workspace) never collides across specs.
    const token = await getAuthToken();
    workspaceId = await createIsolatedWorkspace(token);
    await setWorkspaceId(page, workspaceId);
    await loginAsAdmin(page);
  });

  test('[REQ-L1-004] architecture list page loads', async ({ page }) => {
    await page.goto(`${FRONTEND_URL}/architecture`);
    await expect(page.locator('body')).toBeVisible();
    await expect(page.locator('[data-testid="create-arch-btn"]')).toBeVisible({ timeout: 10000 });
  });

  test('[REQ-L1-004] can open new architecture element form', async ({ page }) => {
    await page.goto(`${FRONTEND_URL}/architecture`);
    // "+ New" opens an inline quick-create form first; title is required
    // before Create is enabled, then it navigates to /architecture/:id.
    await page.locator('[data-testid="create-arch-btn"]').click();
    await page.locator('[data-testid="arch-new-title-input"]').fill('E2E Arch Element');
    await page.locator('[data-testid="arch-new-save-btn"]').click();
    await expect(page.locator('[data-testid="artifact-field-title"]')).toBeVisible({ timeout: 10000 });
  });

  test('[REQ-L1-004] submit validation explains the missing title (#1732)', async ({ page }) => {
    await page.goto(`${FRONTEND_URL}/architecture`);
    await page.locator('[data-testid="create-arch-btn"]').click();

    const title = page.locator('[data-testid="arch-new-title-input"]');
    const save = page.locator('[data-testid="arch-new-save-btn"]');
    const error = page.locator('[data-testid="arch-new-title-error"]');

    // Keyboard flow unchanged: the dialog focuses the title field on open.
    await expect(title).toBeFocused();
    // #1732: the submit is active; the click is what surfaces the reason.
    await expect(save).toBeEnabled();
    await save.click();

    await expect(error).toBeVisible();
    await expect(title).toHaveAttribute('aria-invalid', 'true');

    await title.fill('E2E Hint Element');

    await expect(error).toHaveCount(0);
    await expect(title).not.toHaveAttribute('aria-invalid', 'true');
  });

  test('[REQ-L1-004] create architecture element via API', async ({ request }) => {
    const token = await getAuthToken();
    const response = await request.post(`${BACKEND_URL}/api/v1/architecture/`, {
      headers: { Authorization: `Bearer ${token}` },
      data: {
        workspace_id: workspaceId,
        title: 'E2E Test Architecture Element',
        element_type: 'component',
      },
    });
    expect(response.ok()).toBeTruthy();
    const body = await response.json();
    expect(body.id).toBeDefined();
    expect(body.title).toBe('E2E Test Architecture Element');

    // Cleanup
    await assertWriteOk(
      await request.delete(`${BACKEND_URL}/api/v1/architecture/${body.id}/`, {
        headers: { Authorization: `Bearer ${token}` },
      }),
      'DELETE',
      'architecture cleanup'
    );
  });

  test('[REQ-L1-004] create and save architecture element via UI', async ({ page }) => {
    await page.goto(`${FRONTEND_URL}/architecture`);
    await page.locator('[data-testid="create-arch-btn"]').click();
    await page.locator('[data-testid="arch-new-title-input"]').fill('E2E Arch Element');
    await page.locator('[data-testid="arch-new-save-btn"]').click();

    // Wait for navigation to /architecture/:id and the title input to appear
    await expect(page.locator('[data-testid="artifact-field-title"]')).toBeVisible({ timeout: 10000 });
    // #1762 (M3): the architecture detail route mounts the tabbed
    // `InspectorShell`. At the 1280 px E2E viewport it opens as a sheet over the
    // detail pane and brackets that pane with `inert`, which makes the
    // `fill()` below a silent no-op and intercepts the save click. Collapse it
    // to the rail first — the click a user at this width has to make anyway.
    await collapseInspector(page);
    await page.locator('[data-testid="artifact-field-title"]').fill('UI E2E Arch Element');
    await page.locator('[data-testid="artifact-form-save"]').click();

    await expect(page.locator('[data-testid="artifact-field-title"]')).toHaveValue('UI E2E Arch Element', { timeout: 8000 });
  });
});
