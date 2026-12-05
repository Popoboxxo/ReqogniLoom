/**
 * Issues #2217 / #2215 — artifact-editor layout regressions, end to end.
 *
 * #2217 — the docked inspector ended ~55–70 px before the viewport edge on
 * every width (measured 1.9.0-beta.10: a constant strip built from the shell's
 * `24px` content padding + the split detail pane's `15px` scrollbar gutter +
 * its `16px` padding). The inspector is the last column of the detail row, so
 * it must end exactly where the viewport ends: `innerWidth - rect.right <= 1`
 * at 1280/1440/1600/1920 — the four widths the issue names.
 *
 * #2215 — the trace-spine footer was appended below a SplitView that sized
 * itself to its content, outside the height chain. It was clipped at every
 * viewport height (measured 48 px below the edge) while the page itself did
 * not scroll. After the fix the footer is the `auto` row of the shared editor
 * grid: fully inside the viewport and the page's own scrollport no longer
 * overflows (the panes are the only scroll surfaces).
 *
 * Both assertions are DOM measurements against the real app, not against a
 * specific CSS rule, so a future re-implementation that keeps the user-visible
 * contract stays green.
 *
 * The fixture requirement is created for this spec and deleted again: a fresh
 * CI database seeds no artifacts, so looking one up is not a precondition that
 * holds.
 */
import { test, expect, request, type Page } from '../helpers/test-base';
import { getAuthToken, setWorkspaceId, SEEDED_WORKSPACE_ID } from '../helpers/auth';
import { INSPECTOR_TEST_IDS } from '../helpers/inspector';

const FRONTEND_URL = process.env.FRONTEND_URL || 'http://localhost:5173';
const BACKEND_URL = process.env.BACKEND_URL || 'http://localhost:8001';

const FIXTURE_TITLE = 'E2E #2217/#2215 layout fixture';

/** The four widths named by #2217's acceptance criteria. */
const INSPECTOR_VIEWPORTS = [
  { width: 1280, height: 800 },
  { width: 1440, height: 900 },
  { width: 1600, height: 900 },
  { width: 1920, height: 1080 },
] as const;

/** The three footer heights measured in #2215. */
const FOOTER_HEIGHTS = [720, 900, 1080] as const;

interface InspectorGeometry {
  innerWidth: number;
  gapRight: number;
  form: string | null;
  documentScrollWidth: number;
}

interface FooterGeometry {
  innerHeight: number;
  footer: { top: number; bottom: number; left: number; right: number } | null;
  main: { clientHeight: number; scrollHeight: number } | null;
  document: { clientHeight: number; scrollHeight: number; scrollWidth: number };
}

async function createFixtureRequirement(): Promise<string> {
  const token = await getAuthToken();
  const api = await request.newContext({ baseURL: BACKEND_URL });
  try {
    const response = await api.post('/api/v1/requirements/', {
      headers: { Authorization: `Bearer ${token}` },
      data: {
        workspace_id: SEEDED_WORKSPACE_ID,
        title: FIXTURE_TITLE,
        description: 'Created by layout-inspector-spine-2217-2215.spec.ts.',
        category: 'Functional',
      },
    });
    const text = await response.text();
    expect(
      response.status(),
      `POST /api/v1/requirements/ must create the layout fixture (body: ${text})`,
    ).toBe(201);
    const body = JSON.parse(text) as { id?: string };
    expect(body.id, `the created requirement must carry its id (body: ${text})`).toBeTruthy();
    return body.id as string;
  } finally {
    await api.dispose();
  }
}

async function deleteFixtureRequirement(requirementId: string): Promise<void> {
  const token = await getAuthToken();
  const api = await request.newContext({ baseURL: BACKEND_URL });
  try {
    const response = await api.delete(`/api/v1/requirements/${requirementId}/`, {
      headers: { Authorization: `Bearer ${token}` },
      data: { change_reason: 'E2E cleanup (layout spec #2217/#2215)' },
    });
    expect(
      [200, 202, 204, 404, 410],
      `cleanup DELETE /api/v1/requirements/${requirementId}/ answered ${response.status()}`,
    ).toContain(response.status());
  } finally {
    await api.dispose();
  }
}

/**
 * Open the requirement detail and leave the inspector in an *expanded* form.
 * Per width state it is `panel` (≥1440) or `sheet` (R3 at 1280); both are
 * docked/anchored surfaces that must sit flush. A `rail` (should the session's
 * open state say closed) is expanded through its own public chevron first.
 */
async function openRequirementWithInspector(page: Page, requirementId: string): Promise<void> {
  await page.goto(`${FRONTEND_URL}/requirements/${requirementId}`);
  const shell = page.locator(`[data-testid="${INSPECTOR_TEST_IDS.shell}"]`);
  await expect(
    shell,
    `the requirement detail route /requirements/${requirementId} must mount the inspector shell`,
  ).toBeAttached({ timeout: 20000 });

  if ((await shell.getAttribute('data-inspector-form')) === 'rail') {
    await page.getByTestId(INSPECTOR_TEST_IDS.railOpen).click();
  }
  await expect(shell).not.toHaveAttribute('data-inspector-form', 'rail');
}

async function readInspectorGeometry(page: Page): Promise<InspectorGeometry> {
  return page.evaluate((testId) => {
    const shell = document.querySelector<HTMLElement>(`[data-testid="${testId}"]`);
    if (shell === null) throw new Error('inspector shell is not in the DOM');
    return {
      innerWidth: window.innerWidth,
      gapRight: Math.round(window.innerWidth - shell.getBoundingClientRect().right),
      form: shell.getAttribute('data-inspector-form'),
      documentScrollWidth: document.documentElement.scrollWidth,
    };
  }, INSPECTOR_TEST_IDS.shell);
}

async function readFooterGeometry(page: Page): Promise<FooterGeometry> {
  return page.evaluate(() => {
    const footer = document.querySelector<HTMLElement>('[data-testid="trace-footer"]');
    const main = document.querySelector<HTMLElement>('main');
    const box = footer?.getBoundingClientRect() ?? null;
    return {
      innerHeight: window.innerHeight,
      footer: box
        ? { top: box.top, bottom: box.bottom, left: box.left, right: box.right }
        : null,
      main: main ? { clientHeight: main.clientHeight, scrollHeight: main.scrollHeight } : null,
      document: {
        clientHeight: document.documentElement.clientHeight,
        scrollHeight: document.documentElement.scrollHeight,
        scrollWidth: document.documentElement.scrollWidth,
      },
    };
  });
}

test.describe('artifact editor layout (#2217 / #2215)', () => {
  let fixtureRequirementId: string | null = null;

  function requireFixtureId(): string {
    if (fixtureRequirementId === null) {
      throw new Error('beforeEach did not create the layout fixture requirement');
    }
    return fixtureRequirementId;
  }

  test.beforeEach(async ({ page }) => {
    // The run-wide cookie jar (playwright.config `storageState`) and the
    // session keeper already guarantee a live session; driving the login form
    // per test would only spend the rate-limited login budget.
    await setWorkspaceId(page, SEEDED_WORKSPACE_ID);
    fixtureRequirementId = await createFixtureRequirement();
  });

  test.afterEach(async () => {
    if (fixtureRequirementId !== null) {
      await deleteFixtureRequirement(fixtureRequirementId);
      fixtureRequirementId = null;
    }
  });

  test('#2217: the open inspector ends at the viewport edge on every width', async ({ page }) => {
    for (const viewport of INSPECTOR_VIEWPORTS) {
      await page.setViewportSize({ width: viewport.width, height: viewport.height });
      await openRequirementWithInspector(page, requireFixtureId());

      const geometry = await readInspectorGeometry(page);
      expect(
        geometry.form,
        `the inspector must be expanded at ${viewport.width}×${viewport.height}`,
      ).not.toBe('rail');

      // Animated width changes settle within a frame; poll so a slow paint
      // never reads a half-applied box.
      await expect
        .poll(async () => (await readInspectorGeometry(page)).gapRight, {
          message:
            `#2217: inspector right edge must sit on the viewport edge at ` +
            `${viewport.width}×${viewport.height}`,
        })
        .toBeLessThanOrEqual(1);
      expect(
        geometry.documentScrollWidth,
        `#2217: the flush inspector must not create horizontal page overflow at ${viewport.width}px`,
      ).toBeLessThanOrEqual(geometry.innerWidth + 1);

      // Acceptance: no control of the inspector may be clipped away by the
      // flush placement. Hit-test the close button and the *active* tab (the
      // tab strip itself may scroll horizontally by design, so tabs beyond the
      // visible strip are legitimately reachable only after scrolling).
      const hits = await page.evaluate(() => {
        const selector =
          '[data-testid="inspector-close"], [data-testid^="inspector-tab-"][aria-selected="true"]';
        return Array.from(document.querySelectorAll<HTMLElement>(selector)).map((el) => {
          const box = el.getBoundingClientRect();
          const hit = document.elementFromPoint(
            box.left + box.width / 2,
            box.top + box.height / 2,
          );
          return {
            testid: el.getAttribute('data-testid'),
            reachable: hit === el || el.contains(hit),
          };
        });
      });
      expect(hits.length, 'the inspector must expose its close button and active tab').toBeGreaterThan(1);
      expect(
        hits.filter((hit) => !hit.reachable).map((hit) => hit.testid),
        `#2217: every inspector control must stay hit-testable at ${viewport.width}px`,
      ).toEqual([]);
    }
  });

  test('#2217: the dragged panel width still persists per kind', async ({ page }) => {
    await page.setViewportSize({ width: 1600, height: 900 });
    await openRequirementWithInspector(page, requireFixtureId());

    const splitter = page.getByTestId('inspector-splitter');
    await expect(splitter).toBeVisible();
    await splitter.focus();
    await page.keyboard.press('End');
    const maxWidth = await splitter.getAttribute('aria-valuemax');
    await expect(splitter).toHaveAttribute('aria-valuenow', String(maxWidth));

    // The preference is written synchronously on every resize (spec §4.2) —
    // the flush geometry must not have moved persistence out of the hook.
    await expect
      .poll(() => page.evaluate(() => localStorage.getItem('reqflow_inspector_width_requirement')))
      .toBe(String(maxWidth));
  });

  test('#2215: the spine footer is fully inside the viewport at every height', async ({ page }) => {
    for (const height of FOOTER_HEIGHTS) {
      await page.setViewportSize({ width: 1600, height });
      await openRequirementWithInspector(page, requireFixtureId());

      const footer = page.getByTestId('trace-footer');
      await expect(
        footer,
        `#2215: the trace-spine footer must render at ${height}px viewport height`,
      ).toBeVisible();

      const geometry = await readFooterGeometry(page);
      expect(geometry.footer, 'the footer must have a rendered box').not.toBeNull();
      expect(
        geometry.footer!.top,
        `#2215: footer top must be inside the viewport at ${height}px (top=${geometry.footer!.top})`,
      ).toBeGreaterThanOrEqual(-1);
      const bottomGap = Math.round(geometry.innerHeight - geometry.footer!.bottom);
      expect(
        Math.abs(bottomGap),
        `#2215: footer bottom is ${bottomGap}px from the viewport edge at ${height}px — ` +
          `the footer must stand at the edge, not be clipped below it or float above it`,
      ).toBeLessThanOrEqual(1);

      // The page itself is not a scroll surface; only the panes are.
      expect(
        geometry.document.scrollHeight,
        `#2215: the document must not scroll at 1600×${height}`,
      ).toBeLessThanOrEqual(geometry.document.clientHeight + 1);
      expect(
        geometry.main!.scrollHeight,
        `#2215: the shell <main> must not scroll at 1600×${height} (footer is in the height chain)`,
      ).toBeLessThanOrEqual(geometry.main!.clientHeight + 1);
      expect(
        geometry.document.scrollWidth,
        `#2215: no horizontal overflow at 1600×${height}`,
      ).toBeLessThanOrEqual(1600 + 1);
    }
  });
});
