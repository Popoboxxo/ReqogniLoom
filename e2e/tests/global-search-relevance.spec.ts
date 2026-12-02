import { test, expect, type Page } from '../helpers/test-base';
import { loginAsAdmin, setWorkspaceId, SEEDED_WORKSPACE_ID } from '../helpers/auth';

/**
 * Global search — relevance floor, empty state and the ARIA combobox contract
 * (issue #2103).
 *
 * The defect: a nonsense query returned a full page of weak semantic matches
 * (measured: 80 hits for `ZZZUNSINN-GLOBAL-1795819999`), the response never
 * said which pass ran, and ArrowDown did nothing (focus stayed in the input,
 * no keyboard selection).
 *
 * leaf_id: COMP-RF-001 (NavigationShell)
 * req_id:  REQ-L1-020, REQ-L3-SEARCH-001..009
 */

const FRONTEND_URL = process.env.FRONTEND_URL || 'http://localhost:5173';

/** The exact nonsense token from the issue report (no artifact contains it). */
const NONSENSE_QUERY = 'ZZZUNSINN-GLOBAL-1795819999';

/** Same value as DEFAULT_SEARCH_MIN_SCORE in frontend/src/api/search.ts. */
const EXPECTED_MIN_SCORE = '0.4';

/** Routes a hit can open (see routeForHit in GlobalSearch.tsx). */
const HIT_ROUTE = /\/(requirements|architecture|adrs|risks|issues|testcases|needs)\/[0-9a-f-]{36}/;

const searchInput = (page: Page) => page.getByTestId('global-search');

async function search(page: Page, query: string) {
  const input = searchInput(page);
  const [response] = await Promise.all([
    page.waitForResponse(
      (resp) => resp.url().includes('/search/') && resp.request().method() === 'GET'
    ),
    input.fill(query).then(() => input.press('Enter')),
  ]);
  expect(response.ok()).toBeTruthy();
  return response;
}

test.describe('Global search relevance (#2103)', () => {
  test.beforeEach(async ({ page }) => {
    await setWorkspaceId(page, SEEDED_WORKSPACE_ID);
    await loginAsAdmin(page);
    await page.goto(`${FRONTEND_URL}/`);
  });

  test('a nonsense query yields the empty state, not a wall of hits', async ({ page }) => {
    const response = await search(page, NONSENSE_QUERY);

    // The relevance floor travels with the request (pre-#2103: absent).
    const sentFloor = new URL(response.url()).searchParams.get('min_score');
    expect(sentFloor).toBe(EXPECTED_MIN_SCORE);

    // …and the UI states "no results" instead of rendering the weak tail.
    await expect(page.getByTestId('global-search-empty')).toBeVisible();
    expect(await page.getByTestId('global-search-result').count()).toBeLessThanOrEqual(3);
  });

  test('"show all results" re-runs the query without the floor', async ({ page }) => {
    await search(page, NONSENSE_QUERY);
    await expect(page.getByTestId('global-search-empty')).toBeVisible();

    const [response] = await Promise.all([
      page.waitForResponse(
        (resp) => resp.url().includes('/search/') && resp.request().method() === 'GET'
      ),
      page.getByTestId('global-search-toggle-floor').click(),
    ]);

    expect(new URL(response.url()).searchParams.get('min_score')).toBe('0');
  });

  test('the input is an ARIA combobox wired to its listbox', async ({ page }) => {
    const input = searchInput(page);
    await expect(input).toHaveAttribute('role', 'combobox');
    await expect(input).toHaveAttribute('aria-expanded', 'false');
    await expect(input).toHaveAttribute('aria-autocomplete', 'list');

    // aria-controls must name a real listbox element even while collapsed.
    const controls = await input.getAttribute('aria-controls');
    expect(controls).toBeTruthy();
    const listbox = page.locator(`[id="${controls}"]`);
    await expect(listbox).toHaveAttribute('role', 'listbox');

    await search(page, 'test');
    await expect(input).toHaveAttribute('aria-expanded', 'true');
  });

  test('ArrowDown + Enter opens the active result', async ({ page }) => {
    await search(page, 'test');
    const input = searchInput(page);
    const firstResult = page.getByTestId('global-search-result').first();
    await expect(firstResult).toBeVisible();

    await input.press('ArrowDown');

    // The active row is reported through aria-activedescendant, not by moving
    // DOM focus out of the input (the pre-#2103 defect: nothing happened).
    const activeId = await input.getAttribute('aria-activedescendant');
    expect(activeId).toBeTruthy();
    const active = page.locator(`[id="${activeId}"]`);
    await expect(active).toHaveAttribute('role', 'option');
    await expect(active).toHaveAttribute('aria-selected', 'true');
    await expect(input).toBeFocused();

    await input.press('Enter');

    await expect(page).toHaveURL(HIT_ROUTE);
  });

  test('Escape closes the list and clears the active descendant', async ({ page }) => {
    await search(page, 'test');
    const input = searchInput(page);
    await expect(page.getByTestId('global-search-result').first()).toBeVisible();

    await input.press('ArrowDown');
    expect(await input.getAttribute('aria-activedescendant')).toBeTruthy();

    await input.press('Escape');

    await expect(input).toHaveAttribute('aria-expanded', 'false');
    await expect(input).not.toHaveAttribute('aria-activedescendant');
    await expect(page.getByTestId('global-search-result')).toHaveCount(0);
  });
});
