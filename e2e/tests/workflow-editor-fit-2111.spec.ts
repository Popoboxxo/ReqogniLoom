// Issue #2111 — workflow editor: "fit to view" behaviour + read-only texts.
//
// Reported (beta.8, extended/DE demo, 1440x900): pressing "An Ansicht anpassen"
// left the viewport transform untouched (`matrix(1,0,0,1,102.5,-266)` before
// AND after) with 5 of 9 states outside the canvas, and the read-only banner
// claimed "Sie bearbeiten den Workflow dieses Workspaces." while the editor was
// in read-only mode.
//
// This spec drives the *searchable* surface of both symptoms:
//   1. after one click on the fit button, every rendered state node lies inside
//      the canvas box (small tolerance for sub-pixel rounding), at 1440 and 768;
//   2. the scope notice and the status bar follow the edit-mode switch instead
//      of hard-coding "read-only" / "editing".
//
// It uses the System Settings → Workflow Defaults editor (same
// `WorkflowEditorContent`, same canvas) rather than a workspace workflow, so it
// needs no fixture and mutates no workspace data: the *extended* Requirement
// preset there is exactly the 9-state graph from the report.
import { test, expect, type Page } from '../helpers/test-base';
import { loginAsAdmin } from '../helpers/auth';

const FRONTEND_URL = process.env.FRONTEND_URL || 'http://localhost:5173';

/** The extended Requirement workflow default: 9 states, 12 transitions. */
const EDITOR_URL = `${FRONTEND_URL}/system-settings?tab=workflow-defaults&entityType=Requirement&preset=extended`;

/** Tolerance (CSS px) for sub-pixel rounding of the node borders. */
const EPSILON = 2;

/**
 * `MIN_CANVAS_ZOOM` (components/WorkflowEditor/layout.ts): at this zoom a 24px
 * CSS target still renders at 24px (WCAG 2.2 SC 2.5.8), so the landing view may
 * never go below it. Duplicated here because the E2E project has no `src/`
 * alias; a change to the constant must be mirrored here.
 */
const READABLE_MIN_ZOOM = 1;

/** Float tolerance for zoom values read from the applied matrix. */
const ZOOM_TOLERANCE = 0.01;

interface FitGeometry {
  canvas: { left: number; top: number; right: number; bottom: number };
  states: number;
  inside: number;
  outside: string[];
  zoom: number;
}

/**
 * Measure the rendered graph against the canvas box.
 *
 * `zoom` is read from the viewport transform so a failure report distinguishes
 * "the fit did nothing" (zoom stays 1) from "the fit computed the wrong frame".
 */
async function measureFit(page: Page): Promise<FitGeometry> {
  return page.evaluate((epsilon) => {
    const wrap = document.querySelector('[data-testid="workflow-canvas"]');
    if (!wrap) throw new Error('workflow canvas not found');
    const box = wrap.getBoundingClientRect();
    const viewport = document.querySelector('.react-flow__viewport');
    const matrix = viewport ? getComputedStyle(viewport).transform : 'none';
    // matrix(a, b, c, d, e, f) — `a` is the applied scale.
    const zoom =
      matrix && matrix.startsWith('matrix(')
        ? Number(matrix.slice('matrix('.length).split(',')[0])
        : 1;

    const nodes = [
      ...document.querySelectorAll('[data-testid^="workflow-state-node-"]'),
    ];
    const outside: string[] = [];
    for (const node of nodes) {
      const r = node.getBoundingClientRect();
      const inside =
        r.left >= box.left - epsilon &&
        r.right <= box.right + epsilon &&
        r.top >= box.top - epsilon &&
        r.bottom <= box.bottom + epsilon;
      if (!inside) {
        outside.push(
          (node.getAttribute('data-testid') ?? '').replace('workflow-state-node-', '')
        );
      }
    }
    return {
      canvas: {
        left: Math.round(box.left),
        top: Math.round(box.top),
        right: Math.round(box.right),
        bottom: Math.round(box.bottom),
      },
      states: nodes.length,
      inside: nodes.length - outside.length,
      outside,
      zoom,
    };
  }, EPSILON);
}

async function openExtendedWorkflowEditor(page: Page): Promise<void> {
  await loginAsAdmin(page);
  await page.goto(EDITOR_URL);
  await page.waitForSelector('[data-testid="workflow-canvas"] .react-flow__node', {
    timeout: 20000,
  });
  // Let the landing framing settle (it animates for 300ms).
  await page.waitForTimeout(900);
}

/** Copy for the two locales the app ships; picked from `<html lang>`. */
const COPY = {
  de: {
    readOnlyNotice: 'Nur-Lesen-Modus',
    editingNotice: 'Sie bearbeiten',
    readOnlyMode: 'Nur-Lesen',
    editingMode: 'Bearbeitung',
  },
  en: {
    readOnlyNotice: 'read-only mode',
    editingNotice: 'You are editing',
    readOnlyMode: 'Read-only',
    editingMode: 'Editing',
  },
} as const;

async function copy(page: Page): Promise<(typeof COPY)['de'] | (typeof COPY)['en']> {
  const lang = await page.evaluate(() => document.documentElement.lang);
  return lang.startsWith('en') ? COPY.en : COPY.de;
}

test.describe('#2111 workflow editor fit + read-only texts', () => {
  test.beforeEach(async ({ page }) => {
    await page.setViewportSize({ width: 1440, height: 900 });
    await openExtendedWorkflowEditor(page);
  });

  test('fit to view frames every state at 1440', async ({ page }) => {
    const before = await measureFit(page);
    // The report's fixture really is the tall extended graph.
    expect(before.states).toBeGreaterThanOrEqual(9);

    await page.getByTestId('workflow-fit-view').click();
    // 300ms animation + settle.
    await page.waitForTimeout(800);
    const after = await measureFit(page);

    expect(
      after.outside,
      `states outside the canvas after fit (zoom ${after.zoom}): ${after.outside.join(', ')}`
    ).toEqual([]);
    expect(after.inside).toBe(after.states);
    // The old defect: the transform did not move at all.
    expect(after.zoom).toBeLessThan(1);
    expect(after.zoom).toBeGreaterThan(0.1);
  });

  // Review of #2111: the *landing* framing must stay readable, and a gesture
  // that leaves it must be announced — the instance `minZoom` is FIT_MIN_ZOOM
  // (0.2) so that an explicit overview fit can be applied at all, which means
  // the wheel can reach the same depth.
  test('landing view stays readable and a sub-floor gesture is announced', async ({
    page,
  }) => {
    const landing = await measureFit(page);
    expect(landing.states).toBeGreaterThanOrEqual(9);
    expect(
      landing.zoom,
      `landing zoom ${landing.zoom} is below the readable floor ${READABLE_MIN_ZOOM}`
    ).toBeGreaterThanOrEqual(READABLE_MIN_ZOOM - ZOOM_TOLERANCE);
    // A readable landing view has nothing to complain about.
    await expect(page.getByTestId('workflow-fit-clamped')).toHaveCount(0);

    // Wheel out of the readable range: state nodes shrink below their 24px
    // targets, so the canvas must say so instead of zooming silently.
    const box = await page.getByTestId('workflow-canvas').boundingBox();
    if (!box) throw new Error('workflow canvas has no box');
    await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2);
    for (let i = 0; i < 3; i += 1) {
      await page.mouse.wheel(0, 300);
      await page.waitForTimeout(150);
    }
    await page.waitForTimeout(400);

    const zoomedOut = await measureFit(page);
    expect(
      zoomedOut.zoom,
      'the wheel gesture did not leave the readable range (no notice expected)'
    ).toBeLessThan(READABLE_MIN_ZOOM);
    const notice = page.getByTestId('workflow-fit-clamped');
    await expect(notice).toBeVisible();
    await expect(notice).toHaveAttribute('data-reason', 'zoom');
    // Actionable copy, not just a status line.
    await expect(notice).toContainText(/Fit|anpassen/i);

    // Zooming back into the readable range withdraws it again.
    for (let i = 0; i < 8; i += 1) {
      const current = await measureFit(page);
      if (current.zoom >= READABLE_MIN_ZOOM - ZOOM_TOLERANCE) break;
      await page.getByTestId('workflow-zoom-in').click();
      await page.waitForTimeout(250);
    }
    await expect(page.getByTestId('workflow-fit-clamped')).toHaveCount(0);
    expect((await measureFit(page)).zoom).toBeGreaterThanOrEqual(
      READABLE_MIN_ZOOM - ZOOM_TOLERANCE
    );
  });

  test('fit to view still frames every state after the canvas shrinks to 768', async ({
    page,
  }) => {
    await page.getByTestId('workflow-fit-view').click();
    await page.waitForTimeout(500);

    await page.setViewportSize({ width: 768, height: 900 });
    // Resize -> debounced re-fit of the current framing.
    await page.waitForTimeout(900);
    await page.getByTestId('workflow-fit-view').click();
    await page.waitForTimeout(800);

    const after = await measureFit(page);
    expect(
      after.outside,
      `states outside the canvas after fit at 768 (zoom ${after.zoom}): ${after.outside.join(', ')}`
    ).toEqual([]);
    expect(after.inside).toBe(after.states);
    // A narrower canvas must zoom further out, not clip.
    expect(after.zoom).toBeLessThan(0.9);
    expect(after.zoom).toBeGreaterThan(0.1);
  });

  test('scope notice and status bar follow the read-only state', async ({ page }) => {
    const text = await copy(page);
    const notice = page.getByTestId('workflow-scope-notice-text');
    const statusBar = page.getByTestId('workflow-status-bar');
    const toggle = page.getByTestId('workflow-edit-toggle');

    // Read-only (the default a non-admin ever sees).
    await expect(toggle).toHaveAttribute('aria-checked', 'false');
    await expect(notice).toContainText(text.readOnlyNotice);
    await expect(notice).not.toContainText(text.editingNotice);
    await expect(statusBar).toContainText(text.readOnlyMode);

    // Edit mode — the seeded admin may switch it on here.
    await toggle.click();
    await expect(toggle).toHaveAttribute('aria-checked', 'true');
    await expect(notice).toContainText(text.editingNotice);
    await expect(notice).not.toContainText(text.readOnlyNotice);
    await expect(statusBar).toContainText(text.editingMode);
    await expect(statusBar).not.toContainText(text.readOnlyMode);

    // …and back: the copy is bound to the mode, not to the mount.
    await toggle.click();
    await expect(toggle).toHaveAttribute('aria-checked', 'false');
    await expect(notice).toContainText(text.readOnlyNotice);
    await expect(statusBar).toContainText(text.readOnlyMode);
  });
});
