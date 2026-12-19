// Issue #2216 [ENH][UI] Fokusmodus — header and footer hide temporarily.
//
// The deterministic state machine (enter → exit restores the prior footer
// state) is pinned by the Vitest suites; this spec proves the real DOM
// integration: the shell attribute flips, the shared PageHeader and the trace
// footer actually disappear and reappear, `Esc` exits, and no display
// preference is written while the mode is active.
import { test, expect, type Page } from '../helpers/test-base';
import {
  loginAsAdmin,
  setWorkspaceId,
  waitForWorkspaceReady,
  SEEDED_WORKSPACE_ID,
} from '../helpers/auth';
import { collapseInspector } from '../helpers/inspector';

const FRONTEND_URL = process.env.FRONTEND_URL || 'http://localhost:5173';

// First-render cache of the persisted "show trace footer" preference. Focus
// mode must never write it.
const TRACE_FOOTER_STORAGE_KEY = 'reqflow-display-trace-footer';

async function openRequirement(page: Page): Promise<void> {
  await page.goto(`${FRONTEND_URL}/requirements`);
  // #2341: wait for the pinned workspace before creating; the list/detail
  // state is re-keyed when the validated id arrives.
  await waitForWorkspaceReady(page);
  // Open one detail pane so the trace footer is mounted (it renders only with a
  // selection). Mirrors the established quick-create helper in
  // requirement-editor.spec.ts.
  await page.locator('[data-testid="create-req-btn"]').click();
  await page
    .locator('[data-testid="req-new-title-input"]')
    .fill(`Focus mode probe ${Date.now()}`);
  await page.locator('[data-testid="req-new-save-btn"]').click();
  await expect(page.locator('[data-testid="artifact-field-title"]')).toBeVisible({
    timeout: 10000,
  });
  await collapseInspector(page);
}

async function openRequirementWithFooter(page: Page): Promise<void> {
  await openRequirement(page);
  await expect(page.getByTestId('trace-footer')).toBeVisible();
}

/**
 * Flip the persisted trace-footer switch and wait until its PATCH settled.
 *
 * `goto` while the preference PATCH is still in flight aborts the request, so
 * the next document reads the OLD value and the test fails on a state it
 * believes it changed. Waiting for the response keeps the switch's UI
 * assertion connected to the persisted state.
 */
async function setTraceFooter(page: Page, checked: boolean): Promise<void> {
  const footerSwitch = page.getByTestId('appearance-trace-footer-switch');
  if ((await footerSwitch.getAttribute('aria-checked')) === String(checked)) return;
  const persisted = page.waitForResponse(
    (response) =>
      response.url().includes('/users/me/display-preferences/') &&
      response.request().method() === 'PATCH'
  );
  await footerSwitch.click();
  await expect(footerSwitch).toHaveAttribute('aria-checked', String(checked));
  await persisted;
}

test.describe('[#2216] focus mode', () => {
  test.beforeEach(async ({ page }) => {
    await setWorkspaceId(page, SEEDED_WORKSPACE_ID);
    await loginAsAdmin(page);
  });

  test('F hides header and footer, Esc restores them and writes no preference', async ({
    page,
  }) => {
    await openRequirementWithFooter(page);

    const shell = page.getByTestId('app-shell');
    const header = page.getByTestId('page-header');
    const footer = page.getByTestId('trace-footer');

    await expect(header).toBeVisible();
    await expect(footer).toBeVisible();
    expect(
      await page.evaluate((key) => localStorage.getItem(key), TRACE_FOOTER_STORAGE_KEY),
    ).toBeNull();

    // Click a non-focusable heading so the bare `F` is not typed into the form.
    await page.locator('h1').click();
    await page.keyboard.press('f');

    await expect(shell).toHaveAttribute('data-focus-mode', 'on');
    await expect(header).toBeHidden();
    await expect(footer).toBeHidden();
    await expect(page.getByTestId('focus-mode-exit')).toBeVisible();

    // Temporary by definition: entering must not persist a display preference.
    expect(
      await page.evaluate((key) => localStorage.getItem(key), TRACE_FOOTER_STORAGE_KEY),
    ).toBeNull();

    await page.keyboard.press('Escape');

    await expect(shell).toHaveAttribute('data-focus-mode', 'off');
    await expect(header).toBeVisible();
    await expect(footer).toBeVisible();
    await expect(page.getByTestId('focus-mode-exit')).toHaveCount(0);
    expect(
      await page.evaluate((key) => localStorage.getItem(key), TRACE_FOOTER_STORAGE_KEY),
    ).toBeNull();
  });

  test('the page-header focus command enters and the floating chip leaves focus mode', async ({
    page,
  }) => {
    await openRequirementWithFooter(page);

    const header = page.getByTestId('page-header');
    const footer = page.getByTestId('trace-footer');

    // #2348: the toggle is a visible icon button in the page header itself, so
    // no overflow menu has to be opened first.
    await expect(header.getByTestId('page-header-focus-mode')).toBeVisible();
    await header.getByTestId('page-header-focus-mode').click();
    await expect(header).toBeHidden();
    await expect(footer).toBeHidden();
    await expect(page.getByTestId('focus-mode-exit')).toBeVisible();

    await page.getByTestId('focus-mode-exit').click();
    await expect(header).toBeVisible();
    await expect(footer).toBeVisible();
  });

  test('leaving focus mode keeps a footer that the user had hidden', async ({
    page,
  }) => {
    // Hide the footer through the real persisted preference switch.
    await page.goto(`${FRONTEND_URL}/profile`);
    const footerSwitch = page.getByTestId('appearance-trace-footer-switch');
    const initialChecked = (await footerSwitch.getAttribute('aria-checked')) === 'true';

    try {
      await setTraceFooter(page, false);

      // A fresh detail route: the persisted preference keeps the footer out of
      // the DOM. (Creating the requirement also proves the preference is not
      // accidentally flipped by the create flow.)
      await openRequirement(page);
      await expect(page.getByTestId('trace-footer')).toHaveCount(0);

      await page.getByTestId('page-header').getByTestId('page-header-focus-mode').click();
      await expect(page.getByTestId('page-header')).toBeHidden();
      await page.getByTestId('focus-mode-exit').click();

      // Exiting restores exactly the previous state: the footer stays hidden.
      await expect(page.getByTestId('page-header')).toBeVisible();
      await expect(page.getByTestId('trace-footer')).toHaveCount(0);

      await page.goto(`${FRONTEND_URL}/profile`);
      await expect(
        page.getByTestId('appearance-trace-footer-switch'),
      ).toHaveAttribute('aria-checked', 'false');
    } finally {
      // Restore the shared admin preference for every later spec in the shard.
      if (initialChecked) {
        await page.goto(`${FRONTEND_URL}/profile`);
        await setTraceFooter(page, true);
      }
    }
  });
});
