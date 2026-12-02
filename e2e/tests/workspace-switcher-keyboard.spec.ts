/**
 * Issue #2102 — the sidebar workspace switcher must be usable with dozens of
 * workspaces: filter by name, drive the highlight with the arrow keys, pick
 * with Enter, dismiss with Escape (focus back on the trigger).
 *
 * The switcher previously rendered one flat, unfiltered list with no keyboard
 * contract; with 77 workspaces a user could neither find nor reach an entry.
 *
 * Determinism notes:
 *   - two throwaway workspaces with a per-run unique name are created through
 *     the API, so the filter has a needle that cannot match anything else in
 *     the tenant (the dev database is shared and littered);
 *   - every selector is a `data-testid`, so the case does not depend on the UI
 *     language or on the seeded workspace's name;
 *   - the arrow-key assertion uses a single-match filter (ArrowDown then Enter
 *     may not move to another row), the "moves the highlight" proof lives in
 *     the unit test where the option order is pinned.
 */

import { test, expect, type Page } from '../helpers/test-base';
import {
  loginAsAdmin,
  getAuthToken,
  setWorkspaceId,
  createIsolatedWorkspace,
  deleteWorkspace,
  SEEDED_WORKSPACE_ID,
} from '../helpers/auth';

const FRONTEND_URL = process.env.FRONTEND_URL || 'http://localhost:5173';

const TRIGGER = '[data-testid="workspace-switcher"]';
const POPOVER = '[data-testid="workspace-switcher-popover"]';
const FILTER = '[data-testid="workspace-switcher-filter"]';
const OPTION = '[data-testid="workspace-switcher-option"]';
const NO_RESULTS = '[data-testid="workspace-switcher-no-results"]';

/** Per-run suffix keeps the names unique (see the litter note in helpers). */
const RUN = `${Date.now()}-${Math.random().toString(36).slice(2, 8)}`;
const ALPHA_NAME = `e2e-switch-alpha-${RUN}`;
const BETA_NAME = `e2e-switch-beta-${RUN}`;

let token = '';
let alphaId = '';
let betaId = '';

test.describe('[COMP-RF-001] WorkspaceSwitcher keyboard + filter (#2102)', () => {
  test.beforeAll(async () => {
    token = await getAuthToken();
    alphaId = await createIsolatedWorkspace(token, ALPHA_NAME);
    betaId = await createIsolatedWorkspace(token, BETA_NAME);
  });

  test.afterAll(async () => {
    if (!token) return;
    // Best-effort: a leftover workspace must never fail the case.
    if (alphaId) await deleteWorkspace(token, alphaId, ALPHA_NAME);
    if (betaId) await deleteWorkspace(token, betaId, BETA_NAME);
  });

  test.beforeEach(async ({ page }) => {
    await setWorkspaceId(page, SEEDED_WORKSPACE_ID);
    await loginAsAdmin(page);
  });

  /** Open the switcher and return the filter input locator. */
  async function openSwitcher(page: Page) {
    const trigger = page.locator(TRIGGER);
    await expect(trigger).toBeVisible({ timeout: 15000 });
    await trigger.click();
    await expect(page.locator(POPOVER)).toBeVisible();
    const filter = page.locator(FILTER);
    // The popup opens with focus in the filter field: typing must filter
    // immediately, without a second click.
    await expect(filter).toBeFocused();
    return filter;
  }

  test('filter narrows the list, ArrowDown + Enter switches workspace', async ({ page }) => {
    await page.goto(`${FRONTEND_URL}/`);
    const filter = await openSwitcher(page);

    // Plain substring, deliberately lower-case: the match is case-insensitive.
    await filter.fill(RUN);
    await expect(page.locator(OPTION)).toHaveCount(2);

    await filter.fill(ALPHA_NAME);
    await expect(page.locator(OPTION)).toHaveCount(1);
    await expect(page.locator(OPTION).first()).toHaveAttribute(
      'data-workspace-name',
      ALPHA_NAME
    );
    // The filter input keeps focus while the option is active.
    await expect(filter).toBeFocused();

    await filter.press('ArrowDown');
    await filter.press('Enter');

    // Active workspace really changed: the trigger shows the new name.
    await expect(page.locator(POPOVER)).toHaveCount(0);
    await expect(page.locator(TRIGGER)).toContainText(ALPHA_NAME, { timeout: 15000 });
    await expect(page.locator(TRIGGER)).toBeFocused();
  });

  test('Escape closes the switcher and restores focus to the trigger', async ({ page }) => {
    await page.goto(`${FRONTEND_URL}/`);
    const filter = await openSwitcher(page);

    await filter.fill('zzz-no-such-workspace-2102');
    await expect(page.locator(OPTION)).toHaveCount(0);
    await expect(page.locator(NO_RESULTS)).toBeVisible();
    await expect(page.locator(NO_RESULTS)).toContainText(/Keine Treffer|No matches/);

    await filter.press('Escape');

    await expect(page.locator(POPOVER)).toHaveCount(0);
    await expect(page.locator(TRIGGER)).toBeFocused();
    await expect(page.locator(TRIGGER)).toHaveAttribute('aria-expanded', 'false');
  });
});
