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
// `/requirements/<id>`, with the id of a requirement this spec **creates for
// itself** over REST. Clicking "the first list row" is not deterministic in the
// shared demo workspace, where the first `[role="treeitem"]` is a requirement
// **group** folder whose centre carries group chrome instead of a selectable
// artifact.
//
// The fixture requirement is created rather than looked up (CI shard 2, run
// 46231313291): `seed_demo` provisions only tenant/user/workspace/roles — no
// artifacts — and `seed_toothbrush` seeds a *different* workspace, so a freshly
// seeded CI database has an empty demo workspace (`GET /requirements/
// ?workspace_id=…` answered 200 with zero rows on all three attempts, 1.2 s
// each). The beta.8 audit's "the seeded workspace contains a requirement" only
// held on long-lived dev databases; a layout spec must not depend on that.
//
// The failure message names the clipping ancestor (first ancestor whose
// `overflow-x` is not `visible` and whose content is wider than its box), so a
// red run points at the real cause instead of asking the next reader to
// re-measure.
import { test, expect, request, type Page } from '../helpers/test-base';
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
 * Title of the requirement this spec creates for itself. Constant on purpose:
 * the spec deletes the fixture again, so no per-run suffix is needed.
 */
const FIXTURE_TITLE = 'E2E #2105 inspector rail fixture';

/**
 * Create the requirement this spec inspects, over REST, in the seeded workspace.
 *
 * Why create instead of look up: on a freshly seeded database the demo
 * workspace holds no requirements at all — `seed_demo` provisions
 * tenant/user/workspace/roles only and `seed_toothbrush` seeds a different
 * workspace. `POST /requirements/` into `SEEDED_WORKSPACE_ID` is exactly what
 * `requirements.spec.ts` ("create requirement via API") already does against
 * that same fresh database, so it is a proven precondition rather than an
 * assumption about local demo data.
 *
 * The fixture is created (and later deleted) over REST, not through the UI: the
 * UI path is what this spec measures, so using it as setup would make a broken
 * layout fail with a misleading "setup" error.
 */
async function createFixtureRequirement(): Promise<string> {
  const token = await getAuthToken();
  const api = await request.newContext({ baseURL: BACKEND_URL });
  try {
    const response = await api.post('/api/v1/requirements/', {
      headers: { Authorization: `Bearer ${token}` },
      data: {
        workspace_id: SEEDED_WORKSPACE_ID,
        title: FIXTURE_TITLE,
        description: 'Created by inspector-rail-tablet.spec.ts (#2105) and deleted again.',
        category: 'Functional',
      },
    });
    // Read the body exactly once: the failure message needs it, and the
    // payload is parsed from the same text.
    const text = await response.text();
    expect(
      response.status(),
      `POST /api/v1/requirements/ must create the #2105 rail fixture (body: ${text})`,
    ).toBe(201);

    const body = JSON.parse(text) as { id?: string };
    expect(body.id, `the created requirement must carry its id (body: ${text})`).toBeTruthy();
    return body.id as string;
  } finally {
    await api.dispose();
  }
}

/**
 * Delete the fixture again. Cleanup must never turn a green run red: a fixture
 * that is already gone (404/410) is fine.
 *
 * `change_reason` is sent because the demo workspace's preset is not fixed:
 * the Extended preset rejects a soft-delete without a reason
 * ("change_reason is required by preset policy"), while the Standard preset
 * accepts the field either way (`parse_change_reason` reads it straight from
 * the body — it is not a serializer field, so sending it is never "unknown").
 */
async function deleteFixtureRequirement(requirementId: string): Promise<void> {
  const token = await getAuthToken();
  const api = await request.newContext({ baseURL: BACKEND_URL });
  try {
    const response = await api.delete(`/api/v1/requirements/${requirementId}/`, {
      headers: { Authorization: `Bearer ${token}` },
      data: { change_reason: 'E2E cleanup (#2105 inspector rail spec)' },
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
  /** The requirement created in `beforeEach`; never null inside a test body. */
  let fixtureRequirementId: string | null = null;

  function requireFixtureId(): string {
    if (fixtureRequirementId === null) {
      throw new Error('beforeEach did not create the #2105 rail fixture requirement');
    }
    return fixtureRequirementId;
  }

  test.beforeEach(async ({ page }) => {
    await setWorkspaceId(page, SEEDED_WORKSPACE_ID);
    await loginAsAdmin(page);
    // Created after login so a setup failure names the fixture, not the login,
    // and so the workspace context of the page is already the seeded one.
    fixtureRequirementId = await createFixtureRequirement();
  });

  test.afterEach(async () => {
    if (fixtureRequirementId !== null) {
      await deleteFixtureRequirement(fixtureRequirementId);
      fixtureRequirementId = null;
    }
  });

  test('every rail action is inside the viewport and hit-tests to itself', async ({ page }) => {
    await openRequirementWithRail(page, requireFixtureId());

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
    await openRequirementWithRail(page, requireFixtureId());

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
