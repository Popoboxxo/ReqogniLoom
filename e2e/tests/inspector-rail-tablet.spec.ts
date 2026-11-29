// =============================================================================
// #2105 — Artifact inspector rail reachable at tablet width (768×1024)
// =============================================================================
//
// The beta.8 audit measured the collapsed rail at 768×1024 as
// `railButtons: x750..782, right=782` with `elementFromPoint` resolving to
// `MAIN`: the counters were painted outside the band their clipping ancestor
// shows and were therefore unclickable, even though they sat inside the
// viewport's x-range.
//
// This spec pins the *user-visible* contract instead of one implementation:
//
//   1. every rail action (the expand chevron and each counter) lies fully
//      inside the viewport,
//   2. its centre hit-tests to itself or a descendant (i.e. nothing covers it
//      and it is not clipped away), and
//   3. neither the document nor the rail's own row needs a horizontal scroll.
//
// It is deliberately implementation-agnostic: if the rail is made reachable by
// narrowing the split pane's minimum widths (the fix that landed for #2105), by
// moving the `< 768`/`<= 768` boundary or by any other means, this test stays
// green. It only fails while the rail is unreachable — which is the defect.
//
// Selection is route-based, not row-based: the requirement detail is opened via
// `/requirements/<id>`, with the id resolved over REST. Clicking "the first list
// row" is not deterministic in the shared demo workspace, where the first
// `[role="treeitem"]` is a requirement **group** folder whose centre carries
// group chrome instead of a selectable artifact.
//
// The failure message names the clipping ancestor (first ancestor whose
// `overflow-x` is not `visible` and whose content is wider than its box), so a
// red run points at the real cause instead of asking the next reader to
// re-measure.
import { test, expect, request, type Page } from '@playwright/test';
import { getAuthToken, loginAsAdmin, setWorkspaceId, SEEDED_WORKSPACE_ID } from '../helpers/auth';
import { INSPECTOR_TEST_IDS } from '../helpers/inspector';

const FRONTEND_URL = process.env.FRONTEND_URL || 'http://localhost:5173';
const BACKEND_URL = process.env.BACKEND_URL || 'http://localhost:8001';

/** The audit viewport (beta.8 S1-05). */
const TABLET_VIEWPORT = { width: 768, height: 1024 };

/** The collapsed shell's public surface (inspectorContract.INSPECTOR_TEST_IDS). */
const SHELL = `[data-testid="${INSPECTOR_TEST_IDS.shell}"]`;
const RAIL = `[data-testid="${INSPECTOR_TEST_IDS.rail}"]`;
/** Every button the rail owns: the expand chevron plus the per-tab counters. */
const RAIL_ACTION = `${RAIL} button, [data-testid^="inspector-rail-"]`;

interface GeometryProblem {
  what: string;
  detail: string;
}

/**
 * The id of one real requirement in the seeded workspace, resolved over REST.
 *
 * Why not "click the first list row": in the shared demo workspace the first
 * `[role="treeitem"]` of `/requirements` is a requirement **group** folder
 * (`WorkspaceTree` renders folders as `role="treeitem"` too, marked with
 * `data-group-folder="true"`), and its row centre sits on group chrome rather
 * than on a selectable artifact. Clicking it collapses/expands a folder and no
 * detail — hence no `inspector-shell` — is ever mounted. Selecting by a known
 * id removes that dependency entirely and also makes the test independent of
 * the list's remembered view (tree vs. table) and of demo data ordering.
 */
async function resolveSeededRequirementId(): Promise<string> {
  const token = await getAuthToken();
  const api = await request.newContext({ baseURL: BACKEND_URL });
  try {
    const response = await api.get('/api/v1/requirements/', {
      headers: { Authorization: `Bearer ${token}` },
      params: { workspace_id: SEEDED_WORKSPACE_ID, page_size: 1 },
    });
    // Read the body exactly once: the failure message needs it, and the
    // payload is parsed from the same text.
    const text = await response.text();
    expect(
      response.status(),
      `GET /api/v1/requirements/ must list the seeded requirements (body: ${text})`,
    ).toBe(200);

    const body = JSON.parse(text) as { results?: Array<{ id: string }> } | Array<{ id: string }>;
    const rows = Array.isArray(body) ? body : (body.results ?? []);
    const id = rows[0]?.id;
    expect(
      id,
      `the seeded workspace ${SEEDED_WORKSPACE_ID} must contain at least one requirement`,
    ).toBeTruthy();
    return id as string;
  } finally {
    await api.dispose();
  }
}

/**
 * Open one requirement and leave the inspector in its collapsed `rail` form.
 *
 * The detail is opened through its own route (`/requirements/<id>`), which is
 * the deterministic selection path — no list row, no group folder, no
 * remembered view mode involved.
 *
 * At 768 px the shell's R4 state is "closed → rail", but a different preset or
 * a remembered open state can render the sheet first; closing it is the public
 * path (its own close button) and leaves the rail behind, exactly as a user at
 * this width would find it.
 */
async function openRequirementWithRail(page: Page, requirementId: string): Promise<void> {
  await page.setViewportSize(TABLET_VIEWPORT);
  await page.goto(`${FRONTEND_URL}/requirements/${requirementId}`);

  const shell = page.locator(SHELL);
  await expect(
    shell,
    `the requirement detail route /requirements/${requirementId} must mount the inspector shell`,
  ).toBeAttached({ timeout: 20000 });

  if ((await shell.getAttribute('data-inspector-form')) !== 'rail') {
    await page.getByTestId(INSPECTOR_TEST_IDS.close).click();
  }
  await expect(
    shell,
    'the collapsed inspector must render its rail at 768×1024',
  ).toHaveAttribute('data-inspector-form', 'rail');
  await expect(page.locator(RAIL)).toBeVisible();
}

/**
 * Read the rail's geometry, hit-test every action, and name the clipping
 * ancestor when something is cut off.
 */
async function inspectRail(page: Page): Promise<{
  viewportWidth: number;
  actions: { testid: string; x: number; right: number; hit: string; accidentallyHidden: boolean }[];
  clip: { testid: string | null; cls: string; overflowX: string; clientWidth: number; scrollWidth: number } | null;
  railRowOverflows: boolean;
  railScroll: { clientWidth: number; scrollWidth: number };
}> {
  return page.evaluate(
    ({ railSelector, actionSelector }) => {
      const rail = document.querySelector<HTMLElement>(railSelector);
      if (rail === null) throw new Error('inspector rail is not in the DOM');

      const actions = Array.from(document.querySelectorAll<HTMLElement>(actionSelector))
        .filter((el) => el.tagName === 'BUTTON')
        .map((button) => {
          const box = button.getBoundingClientRect();
          const centreX = box.x + box.width / 2;
          const centreY = box.y + box.height / 2;
          const hit = document.elementFromPoint(centreX, centreY);
          return {
            testid: button.getAttribute('data-testid') ?? '(none)',
            x: Math.round(box.x),
            right: Math.round(box.x + box.width),
            hit:
              hit === null
                ? 'null'
                : hit === button || button.contains(hit)
                  ? 'self'
                  : `${hit.tagName.toLowerCase()}${hit.getAttribute('data-testid') ? `[${hit.getAttribute('data-testid')}]` : ''}`,
            accidentallyHidden:
              typeof hit === 'object' &&
              hit !== null &&
              (hit === button || button.contains(hit)) === false,
          };
        });

      // The clipping ancestor: the nearest box that keeps its overflow out of
      // the page while its content is wider than the box. That is the element
      // that eats the rail, and naming it saves the next reader a re-measure.
      let clip = null as null | {
        testid: string | null;
        cls: string;
        overflowX: string;
        clientWidth: number;
        scrollWidth: number;
      };
      for (let el = rail.parentElement; el !== null; el = el.parentElement) {
        const style = getComputedStyle(el);
        if (style.overflowX !== 'visible' && el.scrollWidth > el.clientWidth + 1) {
          clip = {
            testid: el.getAttribute('data-testid'),
            cls: String(el.className).slice(0, 60),
            overflowX: style.overflowX,
            clientWidth: el.clientWidth,
            scrollWidth: el.scrollWidth,
          };
          break;
        }
      }

      return {
        viewportWidth: window.innerWidth,
        actions,
        clip,
        railRowOverflows: rail.scrollWidth > rail.clientWidth + 1,
        railScroll: { clientWidth: rail.clientWidth, scrollWidth: rail.scrollWidth },
      };
    },
    { railSelector: RAIL, actionSelector: RAIL_ACTION },
  );
}

test.describe('Inspector rail at tablet width (#2105)', () => {
  test.beforeEach(async ({ page }) => {
    await setWorkspaceId(page, SEEDED_WORKSPACE_ID);
    await loginAsAdmin(page);
  });

  test('every rail action is inside the viewport and hit-tests to itself', async ({ page }) => {
    await openRequirementWithRail(page, await resolveSeededRequirementId());

    const { viewportWidth, actions, clip } = await inspectRail(page);
    expect(actions.length, 'the rail must render its expand control and its counters').toBeGreaterThan(
      1,
    );

    const problems: GeometryProblem[] = [];
    for (const action of actions) {
      if (action.x < 0 || action.right > viewportWidth) {
        problems.push({
          what: `rail action ${action.testid} is not fully inside the viewport`,
          detail: `x=${action.x}…${action.right}, viewport width=${viewportWidth}`,
        });
      }
      if (action.hit !== 'self') {
        problems.push({
          what: `rail action ${action.testid} is not hit-testable at its centre`,
          detail: `elementFromPoint returned ${action.hit}`,
        });
      }
    }

    const clipHint =
      clip === null
        ? 'no clipping ancestor found'
        : `clipped by ${clip.testid ? `[data-testid="${clip.testid}"] ` : ''}.${clip.cls} ` +
          `(overflow-x: ${clip.overflowX}, clientWidth=${clip.clientWidth}, scrollWidth=${clip.scrollWidth})`;

    expect(problems, `#2105 rail regression at ${viewportWidth}×${TABLET_VIEWPORT.height} — ${clipHint}`).toEqual(
      [],
    );

    // The same contract through Playwright's own box model, so a future
    // regression also trips the framework-level assertion, not only the
    // in-page one.
    for (const action of actions) {
      const box = await page.locator(`[data-testid="${action.testid}"]`).first().boundingBox();
      expect(box, `rail action ${action.testid} must have a rendered box`).not.toBeNull();
      expect(
        box!.x + box!.width,
        `rail action ${action.testid} right edge must stay within ${viewportWidth}px`,
      ).toBeLessThanOrEqual(viewportWidth);
      expect(box!.x, `rail action ${action.testid} must start inside the viewport`).toBeGreaterThanOrEqual(
        0,
      );
    }
  });

  test('neither the document nor the rail row scrolls horizontally', async ({ page }) => {
    await openRequirementWithRail(page, await resolveSeededRequirementId());

    const doc = await page.evaluate(() => ({
      scrollWidth: document.documentElement.scrollWidth,
      innerWidth: window.innerWidth,
    }));
    expect(
      doc.scrollWidth,
      `document must not scroll horizontally (scrollWidth=${doc.scrollWidth}, innerWidth=${doc.innerWidth})`,
    ).toBeLessThanOrEqual(doc.innerWidth + 1);

    const { railRowOverflows, railScroll } = await inspectRail(page);
    expect(
      railRowOverflows,
      `the rail must not need a horizontal scroll (scrollWidth=${railScroll.scrollWidth}, clientWidth=${railScroll.clientWidth})`,
    ).toBe(false);
  });
});
