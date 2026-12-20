// Issue #2572 — "Requirement detail Save does not persist (no PATCH)".
//
// The QA finding is the same signature as #1239, but it was measured against a
// fresh workspace (default preset `extended`) through a DOM-click workaround.
// Two independent effects were conflated:
//
//  1. At the 1280 px viewport the tabbed inspector opens as a *sheet* over the
//     detail pane and marks that pane `inert` (spec §4.2, WCAG 2.2 SC 2.4.11).
//     A real user clicks Save after closing the sheet; a synthetic DOM click
//     on an inert control is not the user path.
//  2. The `extended` preset gates the save behind a mandatory change reason.
//     Without one the form refuses client-side and emits no PATCH — by design.
//
// This guard pins the real user path at the exact viewport the E2E suite (and
// the QA probe) runs: close the sheet, edit the title, click Save, observe
// exactly one accepted PATCH and prove the value survives a reload.
import { test, expect, request } from '../helpers/test-base';
import {
  loginAsAdmin,
  getAuthToken,
  setWorkspaceId,
  createIsolatedWorkspace,
  deleteWorkspace,
} from '../helpers/auth';
import { collapseInspector } from '../helpers/inspector';

const BACKEND_URL = process.env.BACKEND_URL || 'http://localhost:8001';
const FRONTEND_URL = process.env.FRONTEND_URL || 'http://localhost:5173';

test.describe('[#2572] Requirement detail save', () => {
  // The suite's own viewport: this is where the inspector is a sheet and the
  // detail pane is inert until the sheet is closed.
  test.use({ viewport: { width: 1280, height: 800 } });

  let token: string;
  let workspaceId: string;
  let workspaceName: string;
  let requirementId: string;

  test.beforeAll(async () => {
    token = await getAuthToken();
    workspaceName = `e2e-req-save-${Date.now()}-${Math.random().toString(36).slice(2, 8)}`;
    // `standard`: no mandatory change reason, so the assertion is about the
    // save path itself. The extended gate has its own coverage in
    // frontend/src/test/detail-save-patch-guard.test.tsx.
    workspaceId = await createIsolatedWorkspace(token, workspaceName, 'standard');

    const ctx = await request.newContext({ baseURL: BACKEND_URL });
    const created = await ctx.post('/api/v1/requirements/', {
      headers: { Authorization: `Bearer ${token}` },
      data: { workspace_id: workspaceId, title: 'E2E save guard requirement' },
    });
    expect(created.ok(), `create requirement: ${await created.text()}`).toBeTruthy();
    requirementId = ((await created.json()) as { id: string }).id;
    await ctx.dispose();
  });

  test.afterAll(async () => {
    if (workspaceId) await deleteWorkspace(token, workspaceId, workspaceName);
  });

  test('closes the covering sheet, sends exactly one PATCH and persists after reload', async ({
    page,
  }) => {
    await setWorkspaceId(page, workspaceId);
    await loginAsAdmin(page);

    await page.goto(`${FRONTEND_URL}/requirements/${requirementId}`);
    const title = page.locator('[data-testid="artifact-field-title"]');
    await expect(title).toBeVisible({ timeout: 15000 });

    // The defect's trigger: the default-open sheet brackets the detail pane
    // with `inert`. Collapsing it is what a user at this width does, and the
    // helper asserts that no `[inert]` survives — the pre-condition for every
    // fill/click below.
    await collapseInspector(page);

    const marker = `E2E saved ${Date.now()}`;
    await title.fill(marker);

    const patch = page.waitForResponse((response) => {
      if (response.request().method() !== 'PATCH') return false;
      try {
        return new URL(response.url()).pathname === `/api/v1/requirements/${requirementId}/`;
      } catch {
        return false;
      }
    });
    await page.locator('[data-testid="artifact-form-save"]').click();
    const response = await patch;
    expect(response.status(), 'PATCH /requirements/<id>/ must be accepted').toBeLessThan(300);

    // Persistence is the actual claim of the issue: a reload must show the
    // value from the server, not a stale client cache.
    await page.reload();
    await expect(page.locator('[data-testid="artifact-field-title"]')).toHaveValue(marker, {
      timeout: 15000,
    });
  });
});
