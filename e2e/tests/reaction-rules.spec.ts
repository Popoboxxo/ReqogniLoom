// Reaction rules (SPEC-reaction-rules) — the computed value of a `set_value`
// rule becomes visible in the artifact editor after a save.
//
// Flow (API setup, UI assertion):
//  1. isolated workspace + one Requirement (created BEFORE the rule, so the
//     rule cannot already compute the value on the create write),
//  2. a workspace-scoped `set_value` rule: when `title` changes, set
//     `description` to a constant marker,
//  3. edit the title in the detail editor, Save,
//  4. reload and read the computed `description` back from the editor.
//
// Robustness: every name is unique per run and the rule + workspace are
// removed in afterAll.
import { test, expect, request } from '../helpers/test-base';
import {
  loginAsAdmin,
  getAuthToken,
  setWorkspaceId,
  waitForWorkspaceReady,
  createIsolatedWorkspace,
  deleteWorkspace,
} from '../helpers/auth';
import { collapseInspector } from '../helpers/inspector';

const BACKEND_URL = process.env.BACKEND_URL || 'http://localhost:8001';
const FRONTEND_URL = process.env.FRONTEND_URL || 'http://localhost:5173';

const COMPUTED_VALUE = 'computed-by-reaction-rule';

test.describe('[SPEC-reaction-rules] set_value computes an attribute on save', () => {
  // The suite viewport (1280 px): the inspector is a sheet over the detail
  // pane, so `collapseInspector` is part of the real user path.
  test.use({ viewport: { width: 1280, height: 800 } });

  let token: string;
  let workspaceId: string;
  let workspaceName: string;
  let requirementId: string;
  let ruleId: string | null = null;

  test.beforeAll(async () => {
    token = await getAuthToken();
    workspaceName = `e2e-reaction-${Date.now()}-${Math.random().toString(36).slice(2, 8)}`;
    // `standard`: no mandatory change reason, the save path is the subject.
    workspaceId = await createIsolatedWorkspace(token, workspaceName, 'standard');

    const ctx = await request.newContext({ baseURL: BACKEND_URL });
    try {
      const created = await ctx.post('/api/v1/requirements/', {
        headers: { Authorization: `Bearer ${token}` },
        data: { workspace_id: workspaceId, title: 'E2E reaction rule requirement' },
      });
      expect(created.ok(), `create requirement: ${await created.text()}`).toBeTruthy();
      requirementId = ((await created.json()) as { id: string }).id;

      // Created after the requirement, so the create write cannot have been
      // the one that fired the rule.
      const rule = await ctx.post('/api/v1/reaction-rules/', {
        headers: { Authorization: `Bearer ${token}` },
        data: {
          workspace_id: workspaceId,
          key: `e2e-set-description-${Date.now()}`,
          name: `E2E set description ${Date.now()}`,
          item_type: 'Requirement',
          active: true,
          order: 0,
          trigger: { kind: 'attributes_changed', fields: ['title'] },
          condition: '',
          actions: [
            { type: 'set_value', attribute: 'description', expression: `"${COMPUTED_VALUE}"` },
          ],
          matrices: {},
        },
      });
      expect(rule.ok(), `create reaction rule: ${await rule.text()}`).toBeTruthy();
      ruleId = ((await rule.json()) as { id: string }).id;
    } finally {
      await ctx.dispose();
    }
  });

  test.afterAll(async () => {
    const ctx = await request.newContext({ baseURL: BACKEND_URL });
    try {
      if (ruleId) {
        await ctx.delete(`/api/v1/reaction-rules/${ruleId}/`, {
          headers: { Authorization: `Bearer ${token}` },
        });
      }
    } catch (err) {
      console.warn(`reaction rule cleanup failed: ${(err as Error).message}`);
    } finally {
      await ctx.dispose();
    }
    if (workspaceId) await deleteWorkspace(token, workspaceId, workspaceName);
  });

  test('shows the computed value in the editor after a save', async ({ page }) => {
    await setWorkspaceId(page, workspaceId);
    await loginAsAdmin(page);

    await page.goto(`${FRONTEND_URL}/requirements/${requirementId}`);
    // #2341: the pinned workspace is adopted asynchronously after a full page
    // load; interacting before it settles loses UI state.
    await waitForWorkspaceReady(page);
    const title = page.locator('[data-testid="artifact-field-title"]');
    await expect(title).toBeVisible({ timeout: 15000 });

    await collapseInspector(page);

    const marker = `E2E trigger ${Date.now()}`;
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

    // The rule writes in the same transaction; a reload reads the persisted
    // value instead of relying on the client-side echo.
    await page.reload();
    // The reload re-runs the workspace bootstrap; read the editor only once
    // the pinned workspace is adopted (#2341).
    await waitForWorkspaceReady(page);
    // The description is a CodeMirror `contenteditable` (#2267), not a form
    // control, so its content is asserted as text: the bound field exposes no
    // `artifact-field-description` element (the markdown widget owns it), but
    // the widget's stable testid scopes the editor's `role=textbox`
    // (accessible name "Beschreibung"). The check still reads the persisted
    // value back out of the editor after the reload.
    const description = page
      .getByTestId('artifact-widget-description_editor')
      .getByRole('textbox');
    await expect(description).toHaveText(COMPUTED_VALUE, { timeout: 15000 });
  });
});
