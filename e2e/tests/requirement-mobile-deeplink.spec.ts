// Issue #2101 — a mobile deep link must open the detail pane.
//
// Regression: below the mobile breakpoint SplitView hid the detail pane
// (`display: none`) and only a user tap on a list row could open it, so a
// direct navigation to `/requirements/<id>` (bookmark, notification link,
// shared URL) showed the list and never the selected requirement.
//
// The contract asserted here is the shared SplitView testid contract:
// on a phone the detail replaces the list; on desktop both panes are visible.
// Every test seeds its own artifact in an isolated workspace (same pattern as
// mobile-list-detail.spec.ts) so it never depends on mutable demo seed data.
import { test, expect, type Page, type APIRequestContext } from '../helpers/test-base';
import {
  loginAsAdmin,
  getAuthToken,
  createIsolatedWorkspace,
  deleteWorkspace,
  closeWorkspace,
  setWorkspaceId,
} from '../helpers/auth';

const BACKEND_URL = process.env.BACKEND_URL || 'http://localhost:8001';

interface Seed {
  workspaceId: string;
  workspaceName: string;
  requirementId: string;
}

/** Create one requirement in a fresh isolated workspace and point the app at it. */
async function seedRequirement(
  request: APIRequestContext,
  page: Page,
  token: string
): Promise<Seed> {
  const workspaceName = `e2e-mobile-deeplink-${Date.now()}-${Math.random().toString(36).slice(2, 8)}`;
  const workspaceId = await createIsolatedWorkspace(token, workspaceName);
  const response = await request.post(`${BACKEND_URL}/api/v1/requirements/`, {
    headers: { Authorization: `Bearer ${token}` },
    data: {
      workspace_id: workspaceId,
      title: `E2E mobile deep link requirement ${Date.now()}`,
      category: 'Functional',
    },
  });
  expect(
    response.ok(),
    `requirement seed failed: POST /api/v1/requirements/ -> ${response.status()} ${await response.text()}`
  ).toBeTruthy();
  const created = (await response.json()) as { id: string };

  // addInitScript applies on the next navigation — set the workspace before
  // login navigates (same pattern as mobile-list-detail.spec.ts).
  await setWorkspaceId(page, workspaceId);
  return { workspaceId, workspaceName, requirementId: created.id };
}

/** Best-effort teardown. Never turns a green test red (helper contract). */
async function cleanupWorkspace(token: string, seed: Seed): Promise<void> {
  const deleted = await deleteWorkspace(token, seed.workspaceId, seed.workspaceName);
  if (!deleted) {
    await closeWorkspace(token, seed.workspaceId);
  }
}

test.describe('@mobile requirement deep link opens the detail (issue #2101)', () => {
  test.use({ viewport: { width: 390, height: 844 } });

  test(
    'direct /requirements/:id shows the detail and hides the list',
    { tag: '@mobile' },
    async ({ page, request }) => {
      const token = await getAuthToken();
      const seed = await seedRequirement(request, page, token);

      try {
        await loginAsAdmin(page);
        await page.goto(`/requirements/${seed.requirementId}`);

        await expect(page.getByTestId('splitview-detail')).toBeVisible();
        await expect(page.getByTestId('splitview-list')).toBeHidden();
        // The one back step exists so the deep link is escapable.
        await expect(page.getByTestId('splitview-back')).toBeVisible();
      } finally {
        await cleanupWorkspace(token, seed);
      }
    }
  );
});

test.describe('desktop requirement deep link keeps both panes (issue #2101)', () => {
  test.use({ viewport: { width: 1440, height: 900 } });

  test('direct /requirements/:id shows list and detail side by side', async ({ page, request }) => {
    const token = await getAuthToken();
    const seed = await seedRequirement(request, page, token);

    try {
      await loginAsAdmin(page);
      await page.goto(`/requirements/${seed.requirementId}`);

      await expect(page.getByTestId('splitview-list')).toBeVisible();
      await expect(page.getByTestId('splitview-detail')).toBeVisible();
      // No mobile back header outside the phone zone.
      await expect(page.getByTestId('splitview-back')).toHaveCount(0);
    } finally {
      await cleanupWorkspace(token, seed);
    }
  });
});
