/**
 * Issue #2228 — the shell scroll contract, end to end.
 *
 * The authenticated shell (`NavigationShell`'s `AppShell`) lays out exactly one
 * page-level scroll container: `<main>` (`overflow: auto`). The document itself
 * must never scroll — `document.documentElement.scrollHeight` equals
 * `window.innerHeight` on every route. The CR detail page broke that contract:
 * a `visually-hidden` `<caption>` inside a `.tableScroll` wrapper was absolutely
 * positioned at its static (far below the fold) position, escaped the wrapper's
 * overflow because that wrapper was not a containing block, and grew the
 * document to a viewport-independent 1063px. `main` scrolled at the same time,
 * which drifted the footer away and produced two scrollbars.
 *
 * This spec documents the contract rather than one page's markup:
 *
 *   1. `/change-requests/<id>`: the document does not scroll at 1440×900,
 *      1280×800 and 1024×768; `<main>` is the one scroll axis.
 *   2. Attempting to scroll the document is a no-op and does not move the
 *      footer.
 *   3. The trace-spine footer is pinned: scrolling `main` leaves its bounding
 *      box where it was.
 *
 * Fixtures are API-created on an isolated workspace and deleted in teardown.
 */
import { test, expect, type APIRequestContext, type Page } from '../helpers/test-base';
import {
  loginAsAdmin,
  getAuthToken,
  createIsolatedWorkspace,
  deleteWorkspace,
  setWorkspaceId,
} from '../helpers/auth';

const FRONTEND_URL = process.env.FRONTEND_URL || 'http://localhost:5173';
const BACKEND_URL = process.env.BACKEND_URL || 'http://localhost:8001';

const VIEWPORTS = [
  { width: 1440, height: 900 },
  { width: 1280, height: 800 },
  { width: 1024, height: 768 },
] as const;

interface CreatedRequirement {
  id: string;
  artifact_id?: string | null;
}

async function createRequirement(
  request: APIRequestContext,
  headers: Record<string, string>,
  workspaceId: string,
  title: string
): Promise<CreatedRequirement> {
  const resp = await request.post(`${BACKEND_URL}/api/v1/requirements/`, {
    headers,
    data: {
      workspace_id: workspaceId,
      title,
      description: 'Created by scroll-contract-2228.spec.ts',
      category: 'Functional',
      acceptance_criteria: 'Given the page, when rendered, then the document does not scroll.',
      verification_method: 'Inspection',
    },
  });
  expect(resp.ok(), `requirement create failed: ${resp.status()} ${await resp.text()}`).toBeTruthy();
  return (await resp.json()) as CreatedRequirement;
}

async function createChangeRequest(
  request: APIRequestContext,
  headers: Record<string, string>,
  workspaceId: string,
  title: string,
  artifactIds: string[]
): Promise<{ id: string }> {
  const resp = await request.post(`${BACKEND_URL}/api/v1/change-requests/`, {
    headers,
    data: {
      workspace_id: workspaceId,
      title,
      description: 'Created by scroll-contract-2228.spec.ts',
      affected_item_ids: artifactIds,
    },
  });
  expect(resp.ok(), `change request create failed: ${resp.status()} ${await resp.text()}`).toBeTruthy();
  return (await resp.json()) as { id: string };
}

/** Document/scrollport metrics for the contract assertions. */
interface ScrollMetrics {
  innerHeight: number;
  docScrollHeight: number;
  scrollY: number;
  mainScrollHeight: number;
  mainClientHeight: number;
  mainOverflowY: string;
}

async function readMetrics(page: Page): Promise<ScrollMetrics> {
  return page.evaluate(() => {
    const main = document.querySelector('main');
    return {
      innerHeight: window.innerHeight,
      docScrollHeight: document.documentElement.scrollHeight,
      scrollY: window.scrollY,
      mainScrollHeight: main?.scrollHeight ?? 0,
      mainClientHeight: main?.clientHeight ?? 0,
      mainOverflowY: main ? getComputedStyle(main).overflowY : 'missing',
    };
  });
}

test.describe('[#2228] shell scroll contract', () => {
  test('CR detail: one scroll axis (main), document never scrolls, footer pinned', async ({
    page,
    request,
  }) => {
    const token = await getAuthToken();
    const headers = { Authorization: `Bearer ${token}` };
    const suffix = Date.now().toString(36);
    const workspaceName = `e2e-scroll-${suffix}`;
    const workspaceId = await createIsolatedWorkspace(token, workspaceName, 'extended');

    try {
      const requirement = await createRequirement(
        request,
        headers,
        workspaceId,
        `e2e-scroll-${suffix}-target`
      );
      const artifactId = requirement.artifact_id ?? requirement.id;
      const cr = await createChangeRequest(
        request,
        headers,
        workspaceId,
        `e2e-scroll-${suffix}`,
        [artifactId]
      );

      await setWorkspaceId(page, workspaceId);
      await loginAsAdmin(page);

      for (const viewport of VIEWPORTS) {
        await page.setViewportSize({ ...viewport });
        await page.goto(`${FRONTEND_URL}/change-requests/${cr.id}`);
        await expect(page.locator('[data-testid="change-request-detail"]')).toBeVisible({
          timeout: 20000,
        });

        const metrics = await readMetrics(page);

        // The core contract: the document is exactly the viewport, independent
        // of the content height (main.scrollHeight can be much larger).
        expect(
          metrics.docScrollHeight,
          `document grew past the viewport at ${viewport.width}x${viewport.height} ` +
            `(document ${metrics.docScrollHeight} vs innerHeight ${metrics.innerHeight})`
        ).toBeLessThanOrEqual(metrics.innerHeight + 1);

        // `<main>` is the page-level scroll axis.
        expect(metrics.mainOverflowY).toBe('auto');
        expect(metrics.mainScrollHeight).toBeGreaterThanOrEqual(metrics.mainClientHeight);

        // Scrolling the document is a no-op — there is no second axis.
        await page.evaluate(() => window.scrollTo(0, 99999));
        const afterDocumentScroll = await readMetrics(page);
        expect(afterDocumentScroll.scrollY).toBe(0);
        expect(afterDocumentScroll.docScrollHeight).toBeLessThanOrEqual(
          afterDocumentScroll.innerHeight + 1
        );
        await page.evaluate(() => window.scrollTo(0, 0));
      }

      // The trace-spine footer is pinned: it is visible at the bottom of the
      // scrollport and its box does not move when `main` scrolls.
      await page.setViewportSize({ width: 1440, height: 900 });
      await page.goto(`${FRONTEND_URL}/requirements/${requirement.id}`);
      const footer = page.locator('[data-testid="trace-footer"]');
      await expect(footer).toBeVisible({ timeout: 20000 });

      const before = await footer.boundingBox();
      expect(before).not.toBeNull();

      const docBefore = await readMetrics(page);
      expect(
        docBefore.docScrollHeight,
        'the requirements editor must not grow the document either'
      ).toBeLessThanOrEqual(docBefore.innerHeight + 1);

      await page.evaluate(() => {
        const main = document.querySelector('main');
        if (main) main.scrollTop = main.scrollHeight;
      });

      const after = await footer.boundingBox();
      expect(after).not.toBeNull();
      expect(Math.abs((after?.y ?? 0) - (before?.y ?? 0))).toBeLessThanOrEqual(1);

      const docAfter = await readMetrics(page);
      expect(docAfter.scrollY).toBe(0);
      expect(docAfter.docScrollHeight).toBeLessThanOrEqual(docAfter.innerHeight + 1);
    } finally {
      await deleteWorkspace(token, workspaceId, workspaceName);
    }
  });
});
