/**
 * Issue #2104 — `/traceability` render performance budget.
 *
 * The route used to render the workspace's *entire* trace-link graph in one
 * commit: 7,063 links on the SysEng demo workspace, each row rendering its two
 * endpoints as interactive elements → 13,833 `<button>` nodes, 137,113 DOM
 * nodes, 38.4 s to first content (25.9 s in the issue report).
 *
 * Two contracts are pinned here, both derived from measurements:
 *
 *  1. **Interactive-element cap ≤ 1,500.** `document.querySelectorAll('button')`
 *     counts every rendered `<button>`. The view renders one page of
 *     `TRACEABILITY_PAGE_SIZE = 100` rows (2 endpoint buttons each) plus list
 *     chrome → ~220 measured. The 1,500 ceiling is deliberately generous: it
 *     leaves room for future row actions while still failing loudly if an
 *     unbounded render comes back (it would be 13,833).
 *
 *  2. **First content < 5,000 ms after the first link page has arrived.**
 *     The budget is measured from the first `/api/v1/tracelinks/` *response*
 *     to the first rendered trace-link row, i.e. the view's own render
 *     latency. A navigation-relative number would be dominated by the Vite
 *     dev-server boot (~4-9 s for the SPA module graph, before any view code
 *     runs) and could not distinguish this view's cost from app boot.
 *
 *     Before the fix this measurement was ≥ 20 s: the view awaited the whole
 *     15-page link walk before painting anything, so the first page response
 *     sat unused until the last one landed, and *then* 13.8k buttons were
 *     rendered in one commit. After it, rows are painted from the first page
 *     (measured: ~30-300 ms from response to row). A navigation-relative
 *     sanity bound (20 s) is asserted too, so a total stall still fails.
 *
 * Self-seeding fixture (why this spec can no longer be vacuous)
 * -------------------------------------------------------------
 * CI runs against a freshly seeded database: `seed_demo` creates no artifacts
 * and `seed_toothbrush` seeds a *different* workspace, so the demo workspace
 * holds **0** trace links. Asserting against it made this spec vacuous — it
 * only ever saw `traceability-empty` (19 buttons) and the paging test
 * self-annotated ("workspace fits on a single page") and returned, so the
 * ≤1,500-button cap and the paging guard protected nothing.
 *
 * The spec therefore guarantees its own data. If the workspace under test
 * holds fewer than `MIN_EXISTING_LINKS = 200` links, it provisions a
 * throwaway workspace over REST (`POST /api/v1/workspaces/`) and fills it with
 * `FIXTURE_REQUIREMENTS = 16` requirements plus `FIXTURE_LINKS = 110`
 * `refines` links. 110 > `TRACEABILITY_PAGE_SIZE = 100`, so the view really
 * pages: page 1 renders 100 rows, page 2 renders 10. The whole fixture lives
 * in that one workspace, so cleanup is a single hard delete in `afterAll`
 * (tolerating 404/410, with a soft-close fallback) and the shared demo
 * workspace is never polluted.
 *
 * Why exactly 110 links: one link creation costs ~0.35 s on the dev/CI stack
 * (audit entry + outbox row + level recompute) → ~40 s for the fixture. 110
 * is the largest count CI can pay for while still exceeding one page; going to
 * 150 would add ~15 s for no extra coverage. The `refines` edges form an
 * acyclic chain (source index < target index) because the backend rejects
 * cycle-forming edges ("Cycle detected in refines chain"), and `refines` is a
 * Requirement→Requirement built-in — the cheapest link type that needs no
 * extra entity type.
 *
 * `TRACEABILITY_PERF_WORKSPACE_ID` still points the spec at a *large* existing
 * workspace (the SysEng demo workspace: 7,063 links). A workspace with
 * `>= MIN_EXISTING_LINKS` links is used as-is and nothing is seeded.
 *
 * Run: npx playwright test tests/traceability-performance.spec.ts
 */

import {
  test,
  expect,
  request as playwrightRequest,
  type APIRequestContext,
} from '../helpers/test-base';
import {
  loginAsAdmin,
  getAuthToken,
  setWorkspaceId,
  SEEDED_WORKSPACE_ID,
} from '../helpers/auth';

const BACKEND_URL = process.env.BACKEND_URL || 'http://localhost:8001';
const FRONTEND_URL = process.env.FRONTEND_URL || 'http://localhost:5173';

/**
 * Workspace under test.
 *
 * Defaults to the seeded demo workspace, like every other traceability spec.
 * `TRACEABILITY_PERF_WORKSPACE_ID` lets a local run point at a *large* one
 * (the SysEng demo workspace: 7,063 links) so the spec skips seeding.
 */
const CONFIGURED_WORKSPACE_ID =
  process.env.TRACEABILITY_PERF_WORKSPACE_ID || SEEDED_WORKSPACE_ID;

/** Documented cap — see the file header for the derivation. */
const MAX_INTERACTIVE_ELEMENTS = 1500;

/** One page of the view's client-side paging (`TraceabilityView.tsx`). */
const TRACEABILITY_PAGE_SIZE = 100;

/** Documented view-latency budget (first link response → first rendered row). */
const FIRST_CONTENT_BUDGET_MS = 5000;

/**
 * Generous absolute bound: navigation start → first row, including SPA boot on
 * the (unbundled) dev server. Pre-fix this route needed 25.9-38.4 s.
 */
const NAVIGATION_BOUND_MS = 20000;

/**
 * Below this link count the workspace under test cannot exercise paging or the
 * button cap meaningfully, so the spec seeds its own fixture instead.
 */
const MIN_EXISTING_LINKS = 200;

/** Fixture size — see the header for why 16/110 and not 3/150. */
const FIXTURE_REQUIREMENTS = 16;
const FIXTURE_LINKS = 110;

/**
 * Bounded concurrency for the fixture writes. The backend serializes writes
 * (audit + outbox + level recompute per request), so this only keeps the
 * request pipeline busy without piling 100 sockets onto a single uvicorn
 * worker.
 */
const SEED_CONCURRENCY = 4;

/**
 * Hook budget. Seeding 110 links costs ~40 s on the dev/CI stack; the config
 * default (60 s) is too tight for `beforeAll` + `afterAll` together.
 */
const HOOK_TIMEOUT_MS = 240_000;

interface SeededFixture {
  workspaceId: string;
  workspaceName: string;
  requirementIds: string[];
  linkCount: number;
}

/** Workspace the page is pointed at; replaced by the fixture when seeded. */
let workspaceId = CONFIGURED_WORKSPACE_ID;

/** Links the view has to page over (fixture count or the existing one). */
let workspaceLinkCount = 0;

/** Non-null only when this run created (and must delete) a fixture. */
let seededFixture: SeededFixture | null = null;

// ---------------------------------------------------------------------------
// REST helpers for the self-seeding path
// ---------------------------------------------------------------------------

async function postJson<T = unknown>(
  api: APIRequestContext,
  token: string,
  path: string,
  data: unknown,
  label: string
): Promise<T> {
  const response = await api.post(path, {
    headers: { Authorization: `Bearer ${token}` },
    data,
  });
  if (!response.ok()) {
    // Surface the body: a 400 here names the rejected field (e.g. a cycle in
    // the `refines` chain) and is otherwise a bare "false" in the report.
    throw new Error(
      `${label} failed: ${response.status()} ${(await response.text()).slice(0, 500)}`
    );
  }
  return (await response.json()) as T;
}

async function readLinkCount(
  api: APIRequestContext,
  token: string,
  targetWorkspaceId: string
): Promise<number> {
  const response = await api.get('/api/v1/tracelinks/', {
    headers: { Authorization: `Bearer ${token}` },
    params: { workspace_id: targetWorkspaceId, page_size: '1' },
  });
  if (!response.ok()) {
    throw new Error(
      `GET /api/v1/tracelinks/ (workspace ${targetWorkspaceId}) failed: ` +
        `${response.status()} ${(await response.text()).slice(0, 500)}`
    );
  }
  const body = (await response.json()) as { count?: number };
  return Number(body.count ?? 0);
}

/** Run `fn` over `items` with at most `limit` in flight, preserving order. */
async function mapWithConcurrency<T, R>(
  items: readonly T[],
  limit: number,
  fn: (item: T, index: number) => Promise<R>
): Promise<R[]> {
  const results: R[] = new Array(items.length);
  let cursor = 0;
  const runners = Array.from(
    { length: Math.min(limit, items.length) },
    async (): Promise<void> => {
      while (cursor < items.length) {
        const index = cursor;
        cursor += 1;
        results[index] = await fn(items[index], index);
      }
    }
  );
  await Promise.all(runners);
  return results;
}

/**
 * Provision the perf fixture over REST: one throwaway workspace, 16
 * requirements and 110 acyclic `refines` links between them.
 *
 * Fails loudly (throws) when the backend stores fewer links than requested —
 * a silently half-seeded fixture would make the paging assertion vacuous
 * again, which is exactly the defect this spec fixes (#2104).
 */
async function seedTraceabilityFixture(
  api: APIRequestContext,
  token: string
): Promise<SeededFixture> {
  const stamp = Date.now();
  const workspaceName = `e2e-perf-traceability-${stamp}`;
  const workspace = await postJson<{ id: string }>(
    api,
    token,
    '/api/v1/workspaces/',
    { name: workspaceName, preset: 'standard' },
    'POST /api/v1/workspaces/'
  );

  try {
    const indexes = Array.from({ length: FIXTURE_REQUIREMENTS }, (_, i) => i);
    const requirements = await mapWithConcurrency(
      indexes,
      SEED_CONCURRENCY,
      (index) =>
        postJson<{ id: string; artifact_id: string }>(
          api,
          token,
          '/api/v1/requirements/',
          {
            workspace_id: workspace.id,
            title: `E2E perf requirement ${stamp}-${index}`,
            category: 'Functional',
          },
          'POST /api/v1/requirements/'
        )
    );

    // TraceLink endpoints are ARTIFACT ids (`TraceLinkSerializer.source_id`:
    // "Canonical Artifact id of the source endpoint (not the entity PK)"), so
    // link from `artifact_id`, never from the Requirement pk.
    const artifacts = requirements.map((requirement) => {
      if (!requirement.artifact_id) {
        throw new Error(
          `POST /api/v1/requirements/ returned no artifact_id for ${requirement.id}`
        );
      }
      return requirement.artifact_id;
    });

    // `refines` is Requirement→Requirement and cycle-checked, so every edge
    // runs from the lower to the higher index — acyclic by construction.
    const pairs: Array<[string, string]> = [];
    for (let i = 0; i < artifacts.length && pairs.length < FIXTURE_LINKS; i += 1) {
      for (
        let j = i + 1;
        j < artifacts.length && pairs.length < FIXTURE_LINKS;
        j += 1
      ) {
        pairs.push([artifacts[i], artifacts[j]]);
      }
    }
    if (pairs.length !== FIXTURE_LINKS) {
      throw new Error(
        `perf fixture needs ${FIXTURE_LINKS} distinct edges but ` +
          `${FIXTURE_REQUIREMENTS} requirements only yield ${pairs.length}`
      );
    }

    await mapWithConcurrency(pairs, SEED_CONCURRENCY, ([source, target]) =>
      postJson(
        api,
        token,
        '/api/v1/tracelinks/',
        { source_id: source, target_id: target, link_type: 'refines' },
        'POST /api/v1/tracelinks/'
      )
    );

    const linkCount = await readLinkCount(api, token, workspace.id);
    if (linkCount !== FIXTURE_LINKS) {
      throw new Error(
        `perf fixture seeded ${linkCount} of ${FIXTURE_LINKS} trace links in ` +
          `workspace ${workspace.id} — the paging guard would be vacuous`
      );
    }

    return {
      workspaceId: workspace.id,
      workspaceName,
      requirementIds: requirements.map((requirement) => requirement.id),
      linkCount,
    };
  } catch (error) {
    // A half-seeded fixture must not leak: `seededFixture` is only assigned on
    // success, so `afterAll` would not know about this workspace.
    await deleteSeededFixture(api, token, {
      workspaceId: workspace.id,
      workspaceName,
      requirementIds: [],
      linkCount: 0,
    }).catch(() => undefined);
    throw error;
  }
}

/**
 * Remove the fixture. The workspace hard delete cascades to its 16
 * requirements and 110 links, so this is one request rather than 126 — and the
 * demo workspace never carried the data in the first place.
 *
 * 404/410 mean the workspace is already gone, which is the desired end state.
 * A refused delete (e.g. 409 while baselines exist) falls back to the soft
 * close, so a failed cleanup leaves a closed workspace instead of a live
 * orphan in every list.
 */
async function deleteSeededFixture(
  api: APIRequestContext,
  token: string,
  fixture: SeededFixture
): Promise<void> {
  const response = await api.post(
    `/api/v1/workspaces/${fixture.workspaceId}/delete/`,
    {
      headers: { Authorization: `Bearer ${token}` },
      data: { confirmation: fixture.workspaceName },
    }
  );
  if (response.ok()) {
    console.log(
      `[#2104] fixture deleted: workspace ${fixture.workspaceId} ` +
        `(${fixture.linkCount} links, ${fixture.requirementIds.length} requirements)`
    );
    return;
  }
  if (response.status() === 404 || response.status() === 410) {
    console.log(
      `[#2104] fixture already gone: workspace ${fixture.workspaceId} ` +
        `(${response.status()})`
    );
    return;
  }
  console.warn(
    `[#2104] fixture hard delete failed: ${response.status()} ` +
      `${(await response.text()).slice(0, 300)} — falling back to close`
  );
  const close = await api.post(`/api/v1/workspaces/${fixture.workspaceId}/close/`, {
    headers: { Authorization: `Bearer ${token}` },
  });
  if (!close.ok() && close.status() !== 404 && close.status() !== 410) {
    console.warn(
      `[#2104] fixture close failed too: ${close.status()} ` +
        `${(await close.text()).slice(0, 300)}`
    );
  }
}

test.describe('[COMP-RF-005] /traceability render budget (#2104)', () => {
  // The fixture hooks need far more than the config default (60 s): seeding
  // 110 links costs ~40 s, and `test.setTimeout()` inside a `beforeAll` hook
  // does NOT raise the hook budget (verified: `test.info().timeout` still reads
  // 60000 there). `test.describe.configure` is the only handle that sizes the
  // hooks — the tests themselves re-arm a tighter 120 s budget with
  // `test.setTimeout()` in their own body.
  test.describe.configure({ timeout: HOOK_TIMEOUT_MS });

  test.beforeAll(async () => {
    const token = await getAuthToken();
    const api = await playwrightRequest.newContext({ baseURL: BACKEND_URL });
    try {
      const existing = await readLinkCount(api, token, CONFIGURED_WORKSPACE_ID);
      if (existing >= MIN_EXISTING_LINKS) {
        workspaceId = CONFIGURED_WORKSPACE_ID;
        workspaceLinkCount = existing;
        console.log(
          `[#2104] using existing workspace ${workspaceId} with ${existing} links — no fixture seeded`
        );
        return;
      }

      seededFixture = await seedTraceabilityFixture(api, token);
      workspaceId = seededFixture.workspaceId;
      workspaceLinkCount = seededFixture.linkCount;
      console.log(
        `[#2104] seeded fixture: workspace=${workspaceId} ` +
          `requirements=${seededFixture.requirementIds.length} links=${seededFixture.linkCount} ` +
          `(workspace ${CONFIGURED_WORKSPACE_ID} only held ${existing} links)`
      );
    } finally {
      await api.dispose();
    }
  });

  test.afterAll(async () => {
    const fixture = seededFixture;
    if (!fixture) return;
    const token = await getAuthToken();
    const api = await playwrightRequest.newContext({ baseURL: BACKEND_URL });
    try {
      await deleteSeededFixture(api, token, fixture);
    } catch (error) {
      // Cleanup must never turn the run red, but a broken cleanup has to be
      // visible — the fixture name is unique per run.
      console.warn(
        `[#2104] fixture cleanup of ${fixture.workspaceName} failed: ` +
          `${(error as Error).message}`
      );
    } finally {
      await api.dispose();
    }
  });

  test.beforeEach(async ({ page }) => {
    await setWorkspaceId(page, workspaceId);
    await loginAsAdmin(page);
  });

  test('[#2104] bounds rendered buttons and paints first content within budget', async ({
    page,
  }) => {
    test.setTimeout(120_000);
    const navigationStart = Date.now();
    // The view's first trace-link page. Waiting for the *response* (not the
    // request) is what makes the latency measurement the view's own render
    // cost: the early "no links yet" empty state that a fresh mount renders
    // before the workspace resolves must not be mistaken for content.
    const firstLinkResponse = page.waitForResponse(
      (response) =>
        response.request().method() === 'GET' &&
        response.url().includes('/api/v1/tracelinks/?') &&
        response.url().includes('workspace_id='),
      { timeout: NAVIGATION_BOUND_MS }
    );

    await page.goto(`${FRONTEND_URL}/traceability`);

    const linkPage = await firstLinkResponse;
    const dataAt = Date.now();
    const linkCount = Number(
      ((await linkPage.json()) as { count?: number })?.count ?? 0
    );

    // The fixture path guarantees > one page; the escape-hatch path guarantees
    // it by its own threshold. Asserting it keeps a future empty workspace from
    // silently turning this spec back into an empty-state smoke test.
    expect(
      linkCount,
      'workspace under test must hold more than one page of trace links'
    ).toBeGreaterThan(TRACEABILITY_PAGE_SIZE);

    const content = page.locator('[data-testid="tracelink-item"]').first();
    await expect(content).toBeVisible({ timeout: NAVIGATION_BOUND_MS });
    const firstContentAt = Date.now();

    const renderLatency = firstContentAt - dataAt;
    expect(
      renderLatency,
      `first link response → first content within ${FIRST_CONTENT_BUDGET_MS} ms`
    ).toBeLessThan(FIRST_CONTENT_BUDGET_MS);

    const navigationToContent = firstContentAt - navigationStart;
    expect(
      navigationToContent,
      `navigation → first content within ${NAVIGATION_BOUND_MS} ms`
    ).toBeLessThan(NAVIGATION_BOUND_MS);

    // Let the background walk finish so the count covers the fully populated
    // page (endpoint cells only become buttons once the entity index arrives).
    await page
      .waitForFunction(
        () => !document.querySelector('[data-testid="traceability-progress"]'),
        undefined,
        { timeout: NAVIGATION_BOUND_MS }
      )
      .catch(() => undefined);
    await page.waitForLoadState('networkidle');

    const buttonCount = await page.evaluate(
      () => document.querySelectorAll('button').length
    );
    expect(
      buttonCount,
      `rendered buttons must stay under ${MAX_INTERACTIVE_ELEMENTS}`
    ).toBeLessThanOrEqual(MAX_INTERACTIVE_ELEMENTS);

    // The list renders at most one page of rows, never the whole graph.
    const renderedRows = await page.evaluate(
      () =>
        Number(
          document
            .querySelector('[data-testid="traceability-list"]')
            ?.getAttribute('data-rendered-rows') ?? 0
        )
    );
    expect(renderedRows).toBeLessThanOrEqual(TRACEABILITY_PAGE_SIZE);
    expect(
      renderedRows,
      'exactly one page (or the whole set, when smaller) must be rendered'
    ).toBe(Math.min(TRACEABILITY_PAGE_SIZE, linkCount));

    console.log(
      `[#2104] buttons=${buttonCount} navigation→content=${navigationToContent}ms ` +
        `response→content=${renderLatency}ms renderedRows=${renderedRows} ` +
        `links=${linkCount} workspace=${workspaceId}`
    );
  });

  test('[#2104] paginates the trace-link list (page change replaces, not appends)', async ({
    page,
  }) => {
    test.setTimeout(120_000);
    await page.goto(`${FRONTEND_URL}/traceability`);

    const items = page.locator('[data-testid="tracelink-item"]');
    const status = page.locator('[data-testid="tracelink-pagination-status"]');

    await expect(items.first()).toBeVisible({ timeout: NAVIGATION_BOUND_MS });

    // A single-page workspace cannot prove the paging contract, and skipping
    // it is what made this spec vacuous (#2104). The fixture guarantees
    // `linkCount > TRACEABILITY_PAGE_SIZE`, so the pager must be there.
    const totalPages = Math.ceil(workspaceLinkCount / TRACEABILITY_PAGE_SIZE);
    expect(
      totalPages,
      'workspace under test must span at least two pages'
    ).toBeGreaterThan(1);

    await expect(page.locator('[data-testid="tracelink-pagination"]')).toBeVisible({
      timeout: NAVIGATION_BOUND_MS,
    });
    await expect(status).toContainText('Seite 1');

    const firstPageRows = await items.count();
    const firstPageFirstRow = await items.first().innerText();
    expect(firstPageRows).toBe(TRACEABILITY_PAGE_SIZE);

    await page.locator('[data-testid="tracelink-pagination-next"]').click();

    await expect(status).toContainText('Seite 2');
    await expect(
      page.locator('[data-testid="traceability-list"]'),
      'the list switches to page 2 instead of appending page 1'
    ).toHaveAttribute('data-page', '2');

    // Replacement, not accumulation: page 2 is the next *slice* of the set, so
    // it holds one full page unless it is the last page (which holds the
    // remainder). Never `page1Rows + page2Rows` — that would be an append.
    const secondPageRows = await items.count();
    expect(secondPageRows).toBeLessThanOrEqual(TRACEABILITY_PAGE_SIZE);
    expect(secondPageRows).toBe(
      Math.min(
        TRACEABILITY_PAGE_SIZE,
        workspaceLinkCount - TRACEABILITY_PAGE_SIZE
      )
    );
    expect(await items.first().innerText()).not.toBe(firstPageFirstRow);

    // Still under the interactive-element cap on page 2.
    const buttonCount = await page.evaluate(
      () => document.querySelectorAll('button').length
    );
    expect(buttonCount).toBeLessThanOrEqual(MAX_INTERACTIVE_ELEMENTS);

    console.log(
      `[#2104] paging: page1Rows=${firstPageRows} page2Rows=${secondPageRows} ` +
        `buttons=${buttonCount} totalPages=${totalPages} links=${workspaceLinkCount}`
    );
  });
});
