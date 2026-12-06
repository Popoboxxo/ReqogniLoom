import { test, expect } from '../helpers/test-base';
import { loginAsAdmin, setWorkspaceId, SEEDED_WORKSPACE_ID } from '../helpers/auth';

const FRONTEND_URL = process.env.FRONTEND_URL || 'http://localhost:5173';

test.describe('Workspace Settings', () => {
  test.beforeEach(async ({ page }) => {
    await setWorkspaceId(page, SEEDED_WORKSPACE_ID);
    await loginAsAdmin(page);
  });

  test('[REQ-L2-RF-012] workspace settings page renders', async ({ page }) => {
    await page.goto(`${FRONTEND_URL}/workspace-settings`);
    await expect(page.locator('[data-testid="workspace-settings"]')).toBeVisible({ timeout: 10000 });
  });

  test('[REQ-L2-RF-012] preset selector is visible for admin', async ({ page }) => {
    await page.goto(`${FRONTEND_URL}/workspace-settings`);
    await expect(page.locator('[data-testid="preset-selector"]')).toBeVisible({ timeout: 10000 });
  });

  test('[REQ-L1-087] access denied warning is shown for non-admins', async ({ page }) => {
    // AuthContext derives `roles` from the GET /auth/me/ response (REQ-052
    // httpOnly-cookie session restore), not from sessionStorage — intercept
    // that response and strip the admin role to simulate a non-admin session.
    await page.route('**/api/v1/auth/me/', async (route) => {
      const response = await route.fetch();
      const body = await response.json();
      body.roles = (body.roles ?? []).filter((r: string) => r !== 'admin');
      await route.fulfill({ response, json: body });
    });

    await page.goto(`${FRONTEND_URL}/workspace-settings`);
    
    // Admin features should not be visible
    await expect(page.locator('[data-testid="preset-selector"]')).not.toBeVisible();
    
    // Access denied warning should be visible. The message is i18n'd (#1277),
    // so match either language instead of pinning the English literal.
    await expect(
      page.getByText(/You must be an admin|Du musst Admin sein/)
    ).toBeVisible({ timeout: 10000 });
  });

  // #2263: the prompt editor is CodeMirror-based now — every fillable variable
  // is a chip that inserts `{name}` at the cursor, and an unknown placeholder
  // is marked *before* saving (local stage-1 lint, no write involved).
  test('[#2263] prompt editor offers variable chips and marks unknown placeholders', async ({ page }) => {
    await page.goto(`${FRONTEND_URL}/workspace-settings?tab=llm`);
    await expect(page.locator('[data-testid="prompt-template-section"]')).toBeVisible({
      timeout: 15000,
    });

    const editor = page.locator('[data-testid="prompt-need_to_sysreq-input"]');
    await expect(editor).toBeVisible({ timeout: 10000 });

    const chip = page
      .locator('[data-testid^="prompt-need_to_sysreq-var-"]')
      .first();
    await expect(chip).toBeVisible();
    const chipText = ((await chip.textContent()) ?? "").trim();
    await editor.click();
    await chip.click();
    // The chip wrote the placeholder name (the braces are its own decoration).
    await expect(editor).toContainText(chipText.replace(/[{}]/g, ""));

    // Unknown placeholder → the advisory lint block appears while typing.
    await editor.click();
    await page.keyboard.press("Control+a");
    await page.keyboard.press("Delete");
    await page.keyboard.type("{definitely_unknown_variable}");
    await expect(
      page.locator('[data-testid="prompt-need_to_sysreq-lint"]')
    ).toBeVisible({ timeout: 5000 });

    // Advisory only: the draft was never saved, so Save is still the way out.
    await expect(
      page.locator('[data-testid="prompt-need_to_sysreq-save"]')
    ).toBeEnabled();
  });

  test('[REQ-L2-RF-012] can create new workspace', async ({ page }) => {
    await page.goto(`${FRONTEND_URL}/`);
    const btn = page.locator('[data-testid="create-workspace-btn"]');
    await expect(btn).toBeVisible({ timeout: 10000 });
    await btn.click();
    const nameInput = page.locator('[data-testid="new-workspace-name"]');
    await expect(nameInput).toBeVisible({ timeout: 5000 });
    await nameInput.fill('Test Workspace E2E');
    await page.locator('[data-testid="new-workspace-submit"]').click();
    // After creation, dashboard should show (no blank screen)
    await expect(page.locator('[data-testid="workspace-list"]')).toBeVisible({ timeout: 10000 });
  });
});
