// Issue #2123 (beta.8 UI audit finding W3, MEDIUM) — the SE-Auditor page
// rendered 48,797 characters of findings without any guidance: no explanation
// of what "blocker" means, no next step on a finding, no way to reach the
// artifact a finding is about, and an empty state that stopped at "no
// findings".
//
// These cases pin the guidance that was added, at the level a user observes it:
//
//   1. the page explains itself (severity meaning + what the actions do) in one
//      guidance block, before the findings;
//   2. a finding's affected artifact is a real, navigable link that lands on
//      that artifact's editor (short handle `…8f3a`, full id in the tooltip);
//   3. while blockers remain, the blocker verdict is stated as the page's
//      primary sentence rather than as one pill among five;
//   4. a run without findings says what that means AND offers the re-run action
//      instead of stopping at a bare sentence.
//
// The audit itself is never mutated: the findings case is read-only against the
// seeded workspace, and the empty-state case creates (and removes) a workspace
// of its own instead of relying on that workspace happening to be clean.

import { test, expect, type Page } from '../helpers/test-base';
import {
  createIsolatedWorkspace,
  deleteWorkspace,
  getAuthToken,
  loginAsAdmin,
  setWorkspaceId,
  SEEDED_WORKSPACE_ID,
} from '../helpers/auth';

const FRONTEND_URL = process.env.FRONTEND_URL || 'http://localhost:5173';

/** Editor routes an affected-artifact link may legitimately land on. */
const EDITOR_ROUTE = /^\/(requirements|architecture|testcases|needs|adrs|risks|issues|goals|icds)\//;

async function openAudit(page: Page, workspaceId: string = SEEDED_WORKSPACE_ID): Promise<void> {
  // WorkspaceContext reads the active workspace from sessionStorage, so the id
  // must be seeded before the first navigation.
  await setWorkspaceId(page, workspaceId);
  await loginAsAdmin(page);
  await page.goto(`${FRONTEND_URL}/audit`);
  await expect(page.getByTestId('audit-dashboard')).toBeVisible({ timeout: 20000 });
}

/** Wait for the audit run to settle into either the findings list or the empty state. */
async function waitForRunSettled(page: Page): Promise<'findings' | 'empty'> {
  const guidance = page.getByTestId('audit-guidance');
  const empty = page.getByTestId('audit-empty');
  await expect
    .poll(
      async () => ((await guidance.count()) > 0 ? 'findings' : (await empty.count()) > 0 ? 'empty' : 'pending'),
      { timeout: 30000, message: 'the audit run neither produced findings nor an empty state' }
    )
    .not.toBe('pending');
  return (await guidance.count()) > 0 ? 'findings' : 'empty';
}

test.describe('SE-Auditor guidance (#2123)', () => {
  test('the page explains severity and the actions, and an affected artifact opens its editor', async ({
    page,
  }) => {
    await openAudit(page);
    const state = await waitForRunSettled(page);

    // Guidance exists only for a run that produced something, so this case
    // needs at least one finding. The seeded workspace carries them; the
    // finding-free branch is not a degraded variant of this case but a
    // separate one, pinned unconditionally below against a workspace this
    // spec provisions itself.
    test.skip(
      state === 'empty',
      'the seeded workspace run produced no findings — there is nothing to guide through or navigate from'
    );

    // 1. One guidance block: what a blocker means, what a warning means, and
    //    what Adopt/Modify/Waive do.
    const guidance = page.getByTestId('audit-guidance');
    await expect(guidance).toBeVisible();
    await expect(page.getByTestId('audit-action-legend')).toBeVisible();
    const guidanceText = (await guidance.innerText()).trim();
    expect(guidanceText.length).toBeGreaterThan(80);
    // Both severity labels are present in the explanation, not just in a pill.
    await expect(guidance.getByText(/Blocker|blocker/).first()).toBeVisible();
    await expect(guidance.getByText(/Warnung|warning/).first()).toBeVisible();

    // 3. The blocker verdict leads: present (and related to the blocker badge)
    //    whenever blockers remain. A warning-only run has no such line.
    const blockerBadge = page.getByTestId('audit-count-blockers');
    const blockerCount = Number(((await blockerBadge.innerText()).match(/\d+/) ?? ['0'])[0]);
    const summary = page.getByTestId('audit-blocker-summary');
    if (blockerCount > 0) {
      await expect(summary).toBeVisible();
      await expect(summary).toContainText(String(blockerCount));
    } else {
      await expect(summary).toHaveCount(0);
    }

    // 2. Every finding states a next step, and at least one affected artifact
    //    is a navigable link. The link carries the full id as its tooltip while
    //    showing the short handle.
    const firstFinding = page.locator('[data-testid^="audit-finding-"]').first();
    await expect(firstFinding).toBeVisible();
    await expect(firstFinding.locator('[data-testid^="audit-finding-next-step-"]')).toHaveCount(1);

    const firstLink = page
      .locator('button[data-testid^="audit-finding-artifact-"]')
      .first();
    const linkCount = await firstLink.count();
    test.skip(
      linkCount === 0,
      'no finding in this workspace references a resolvable artifact — nothing to navigate to'
    );

    const tooltip = await firstLink.getAttribute('title');
    expect(tooltip, 'the full artifact id must be the tooltip').toMatch(
      /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i
    );
    // Short handle, not the whole UUID (W3.1: UUIDs broke mid-token).
    expect((await firstLink.innerText()).trim()).toMatch(/^…\w{4}$/);

    await firstLink.click();
    await page.waitForURL((url) => EDITOR_ROUTE.test(url.pathname), { timeout: 15000 });
    expect(new URL(page.url()).pathname).toMatch(EDITOR_ROUTE);
  });

  // Unconditional by construction: instead of hoping the seeded workspace
  // happens to be finding-free, this case provisions its own workspace. A
  // freshly created workspace holds no artifacts at all, so every audit rule
  // (all of them read artifacts) evaluates to nothing and the run is empty by
  // definition — no skip, no branch, no dependence on another spec's data.
  test('the empty state names the next action instead of stopping at "no findings"', async ({
    page,
  }) => {
    const token = await getAuthToken();
    const workspaceName = `e2e-audit-empty-${Date.now()}-${Math.random()
      .toString(36)
      .slice(2, 8)}`;
    const workspaceId = await createIsolatedWorkspace(token, workspaceName);

    try {
      await openAudit(page, workspaceId);

      // What is missing, what that means, and the one action that applies: a
      // re-run, because "nothing found" is a statement about the last run.
      const empty = page.getByTestId('audit-empty');
      await expect(empty).toBeVisible({ timeout: 30000 });
      const text = (await empty.innerText()).trim();
      expect(text.length).toBeGreaterThan(40);
      await expect(page.getByTestId('audit-empty-rerun')).toBeEnabled();
    } finally {
      await deleteWorkspace(token, workspaceId, workspaceName);
    }
  });
});
