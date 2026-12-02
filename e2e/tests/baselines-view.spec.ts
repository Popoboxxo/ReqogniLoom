// REQ-L1-018 + REQ-L2-RF-007: Baselines mit echten API-Daten
import { test, expect } from '../helpers/test-base';
import { loginAsAdmin, setWorkspaceId, SEEDED_WORKSPACE_ID } from '../helpers/auth';

const FRONTEND_URL = process.env.FRONTEND_URL || 'http://localhost:5173';

test.describe('[COMP-RF-001] BaselinesView', () => {
  test.beforeEach(async ({ page }) => {
    await setWorkspaceId(page, SEEDED_WORKSPACE_ID);
    await loginAsAdmin(page);
  });

  test('[REQ-L1-018] baselines view renders without error', async ({ page }) => {
    await page.goto(`${FRONTEND_URL}/baselines`);
    const view = page.locator('[data-testid="baselines-view"]');
    await expect(view).toBeVisible({ timeout: 10000 });
  });

  test('[REQ-L1-018] create baseline action is visible in the page header', async ({ page }) => {
    // #1405 R1-04: baseline creation is a visible secondary header action,
    // not hidden behind the overflow menu (it is still not the primary one).
    await page.goto(`${FRONTEND_URL}/baselines`);
    // Wait for loading to finish (baselines-view present + no loading spinner)
    await expect(page.locator('[data-testid="baselines-view"]')).toBeVisible({ timeout: 10000 });
    // Wait for loading to finish: the loading indicator is the only *visible*
    // `[role="status"]`; a hidden interview-widget badge also carries the role,
    // so a bare `not.toBeVisible()` hits a strict-mode violation (two matches).
    await expect(page.locator('[role="status"]:visible')).toHaveCount(0, { timeout: 10000 });
    const btn = page.locator('[data-testid="create-baseline-btn"]');
    await expect(btn).toBeVisible({ timeout: 10000 });
  });

  test('[REQ-L1-018] baselines view does not show stub placeholder', async ({ page }) => {
    await page.goto(`${FRONTEND_URL}/baselines`);
    await page.waitForLoadState('networkidle');
    await expect(page.locator('body')).not.toContainText('in Bearbeitung');
  });
});
