// REQ-L2-RF-004, REQ-L3-RF004-001/002/003: Architecture editor (CRUD, markdown, linked reqs)
import { test, expect, type Page } from '../helpers/test-base';
import { loginAsAdmin, getAuthToken, setWorkspaceId, createIsolatedWorkspace } from '../helpers/auth';
import { collapseInspector } from '../helpers/inspector';

const FRONTEND_URL = process.env.FRONTEND_URL || 'http://localhost:5173';

// "+ New" only opens an inline quick-create form (title input + Create/Cancel,
// Create disabled until a title is entered); the full editor
// (artifact-field-title etc., ArchitectureArtifactForm since Task 24) only
// renders after Create navigates to the created element's detail route.
//
// #1762 (M3): the architecture detail route mounts the tabbed `InspectorShell`.
// At the 1280 px E2E viewport the inspector opens as a sheet over the detail
// pane and brackets that pane with `inert` (spec §4.2) — `fill()` on an inert
// input silently keeps the old value while `click()` is intercepted by the
// sheet. Collapsing to the rail is the same click a user at this width makes;
// `collapseInspector()` is idempotent (no-op on wide viewports).
async function createArchElementViaQuickForm(page: Page, title = 'E2E Arch Element'): Promise<void> {
  await page.locator('[data-testid="create-arch-btn"]').click();
  await page.locator('[data-testid="arch-new-title-input"]').fill(title);
  await page.locator('[data-testid="arch-new-save-btn"]').click();
  await expect(page.locator('[data-testid="artifact-field-title"]')).toBeVisible({ timeout: 10000 });
  await collapseInspector(page);
}

test.describe('[COMP-RF-004] ArchitectureEditors', () => {
  test.beforeEach(async ({ page }) => {
    // Each test gets its own empty workspace so architecture-root creation
    // (invariant [I5]: one root per workspace) never collides across specs.
    const token = await getAuthToken();
    const workspaceId = await createIsolatedWorkspace(token);
    await setWorkspaceId(page, workspaceId);
    await loginAsAdmin(page);
  });

  test('[REQ-L3-RF004-001] element-type dropdown works and no hard-delete action is offered', async ({ page }) => {
    await page.goto(`${FRONTEND_URL}/architecture`);
    await createArchElementViaQuickForm(page);

    // REQ-006/D5: element type is a free-text input (types can be extended
    // freely), not a fixed <select>. Task 24: the standalone autocomplete
    // dropdown the old hand-written form had is gone — ArtifactForm's plain
    // TextField renders it, still free text, no suggestion list.
    const typeInput = page.locator('[data-testid="artifact-field-element_type"]');
    await expect(typeInput).toBeVisible();
    await typeInput.fill('Interface');
    await expect(typeInput).toHaveValue('Interface');

    // D6 (#1255): the artifact detail form no longer offers a hard delete. The
    // "deprecate" replacement is only offered once the workflow allows a
    // `→ deprecated` transition; a freshly created draft element has none
    // (ArchitectureElement lifecycle: draft → in_review → approved → deprecated),
    // so it is absent here too.
    await expect(page.locator('[data-testid="artifact-form-deprecate"]')).toHaveCount(0);
  });

  test('[REQ-L3-RF004-002] description field with markdown preview toggle is present', async ({ page }) => {
    await page.goto(`${FRONTEND_URL}/architecture`);
    await createArchElementViaQuickForm(page);

    // Markdown toggle controls exist for the description field
    const previewBtn = page.locator('[data-testid="md-preview-btn"]').first();
    const editBtn = page.locator('[data-testid="md-edit-btn"]').first();
    await expect(previewBtn).toBeVisible();
    await expect(editBtn).toBeVisible();

    // Edit mode reveals the markdown editor.
    //
    // Issue #947: scoped to the description widget's own editor instead of
    // `page.locator('textarea').first()` — the form renders further text fields
    // (custom fields, other widgets), so a positional selector does not
    // actually verify the markdown editor under test.
    //
    // #2267: that editor is a CodeMirror `contenteditable` (`.cm-content`).
    await editBtn.click();
    await expect(
      page.locator('[data-testid="artifact-widget-description_editor"] .cm-content')
    ).toBeVisible({ timeout: 4000 });
  });

  test('[REQ-L3-RF004-003] linked-requirements sidebar is rendered (empty state ok)', async ({ page }) => {
    await page.goto(`${FRONTEND_URL}/architecture`);
    await createArchElementViaQuickForm(page);

    // Linked-requirements panel must be rendered
    const panel = page.locator('[data-testid="arch-linked-reqs-panel"]');
    await expect(panel).toBeVisible({ timeout: 6000 });

    // Either has linked items list OR shows "none" message — both are valid
    const panelText = await panel.innerText();
    expect(panelText.length).toBeGreaterThan(0);
  });

  test('bundle export panel does not fetch on view load, only on activation', async ({ page }) => {
    const bundleRequests: string[] = [];
    page.on('request', (req) => {
      if (req.url().includes('/requirement-bundle/')) bundleRequests.push(req.url());
    });

    await page.goto(`${FRONTEND_URL}/architecture`);
    await createArchElementViaQuickForm(page);

    // View is open, element selected — no bundle request yet.
    await page.locator('[data-testid="page-header-overflow-trigger"]').click();
    await expect(page.locator('[data-testid="arch-bundle-export-overflow-btn"]')).toBeVisible();
    expect(bundleRequests).toHaveLength(0);

    await page.locator('[data-testid="arch-bundle-export-overflow-btn"]').click();
    await expect(page.locator('[data-testid="arch-bundle-export-dialog"]')).toBeVisible();
    // Dialog open, but still no fetch until the user submits.
    expect(bundleRequests).toHaveLength(0);

    await page.locator('[data-testid="arch-bundle-export-submit"]').click();
    await expect(page.locator('[data-testid="arch-bundle-export-result"]')).toBeVisible({ timeout: 15000 });
    expect(bundleRequests.length).toBeGreaterThan(0);
  });
});
