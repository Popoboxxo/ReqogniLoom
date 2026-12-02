// #2114 — the mobile create dialog's action row must stay reachable.
//
// Reported symptom on beta.8 (390x844, "Neue Anforderung"): the sheet rendered
// fine, but "Abbrechen"/"Erstellen" sat at the *end of the form inside the
// scrolling body* — measured `dialogHeight` 760, body `clientHeight` 666 vs
// `scrollHeight` 2151, footer y≈2273, reachable only after a ~1485px internal
// scroll. The row was never broken, just out of sight, which is why the
// earlier sheet work (#874, animated bottom-sheet presentation) stayed green.
//
// The contract asserted here, from the user's side of the screen:
//   1. At the phone viewport the dialog's actions are inside the viewport
//      *before* any scrolling, are real 44px targets, and a hit test at their
//      centre lands on the button itself (nothing overlays them).
//   2. The body still scrolls (a long form must remain reachable) and the
//      action row does not move while it does — that is what "pinned" means.
//   3. At the desktop viewport the centred modal is unchanged: the row stays
//      a static, in-flow block at the end of the form. The fix is scoped to
//      the sheet presentation (<= 640px) on purpose; regressing the desktop
//      dialog would be a different bug, not a fix.
//
// Deliberately not tagged @mobile: it drives both viewports itself, so it
// belongs in the regular chromium shard (same pattern as
// requirement-editor.spec.ts's mobile-zone test) and gives feedback without
// waiting for the dedicated mobile shard.
import { test, expect, type Locator, type Page } from '../helpers/test-base';
import { loginAsAdmin, setWorkspaceId, SEEDED_WORKSPACE_ID } from '../helpers/auth';

const MOBILE = { width: 390, height: 844 };
const DESKTOP = { width: 1280, height: 720 };

/** 44px — the largest documented button metric (`--btn-h-lg`, issue #874). */
const TOUCH_TARGET_MIN_PX = 44;

const DIALOG = 'req-new-dialog';
const SAVE = 'req-new-save-btn';
const CANCEL = 'artifact-form-cancel';

interface Box {
  top: number;
  bottom: number;
  left: number;
  right: number;
  height: number;
  width: number;
}

/**
 * Open the requirement create dialog and wait until it is really usable.
 *
 * The route resolves its workspace and attribute definition asynchronously, so
 * the list's own search input is used as the "route is ready" signal (the same
 * precondition `smoke-requirements.spec.ts` relies on), the workspace is
 * pinned to the seeded demo one so the form under test is always the long
 * definition this issue is about, and the trigger is retried once if the very
 * first click was re-rendered away (observed against the released beta.8
 * image — see the comment at the retry).
 */
async function openCreateDialog(page: Page): Promise<Locator> {
  await loginAsAdmin(page);
  // Pin the route to the seeded demo workspace: its attribute definition is
  // the long one this issue is about. Without the pin the form comes from
  // whatever workspace the account last had active — on a shared dev stack
  // that can be a minimal form too short to scroll, making the assertions
  // below vacuous or flaky (same pattern as smoke-requirements.spec.ts).
  await setWorkspaceId(page, SEEDED_WORKSPACE_ID);
  await page.goto('/requirements');
  await expect(page.getByTestId('req-list-search-input')).toBeVisible();

  const dialog = page.getByTestId(DIALOG);
  await page.getByTestId('create-req-btn').click();
  // The route resolves its workspace and attribute definition asynchronously.
  // A click that lands before that settles can be re-rendered away (observed
  // against the released beta.8 image, not reproducible on a warm dev server),
  // so the trigger is retried ONCE. A genuinely broken trigger still fails the
  // assertions below — this only removes a timing flake, it weakens nothing.
  const opened = await expect(dialog)
    .toBeVisible({ timeout: 3000 })
    .then(() => true)
    .catch(() => false);
  if (!opened) {
    await page.getByTestId('create-req-btn').click();
    await expect(dialog).toBeVisible();
  }

  // The definition loads after the dialog mounts; the title input only exists
  // once it has resolved, so a load error is named explicitly instead of
  // surfacing as "title input not visible".
  await expect(page.getByTestId('artifact-form-load-error')).toHaveCount(0);
  await expect(page.getByTestId('req-new-title-input')).toBeVisible();
  return dialog;
}

/** Rendered boxes + computed style of the form's action row. */
async function readActions(page: Page): Promise<{
  box: Box;
  position: string;
  dialogBox: Box;
  bodyScroll: { scrollTop: number; clientHeight: number; scrollHeight: number };
  hitTest: string | null;
}> {
  return page.evaluate(() => {
    const dialog = document.querySelector('[data-testid="req-new-dialog"]') as HTMLElement;
    const save = document.querySelector('[data-testid="req-new-save-btn"]') as HTMLElement;
    const row = save.parentElement as HTMLElement;
    const body = dialog.querySelector('[data-dialog-body]') as HTMLElement | null;
    if (!body) {
      // Explicit failure instead of a TypeError: the sheet's body must carry
      // the hook the pinning stylesheet addresses (issue #2114).
      throw new Error(
        'the dialog body is missing its [data-dialog-body] hook — the action row cannot be pinned (#2114)',
      );
    }

    const toBox = (el: Element): Box => {
      const r = el.getBoundingClientRect();
      return {
        top: Math.round(r.top),
        bottom: Math.round(r.bottom),
        left: Math.round(r.left),
        right: Math.round(r.right),
        height: Math.round(r.height),
        width: Math.round(r.width),
      };
    };

    const saveRect = save.getBoundingClientRect();
    const cx = saveRect.left + saveRect.width / 2;
    const cy = saveRect.top + saveRect.height / 2;
    const onScreen = saveRect.bottom > 0 && saveRect.top < window.innerHeight;
    const hit = onScreen ? document.elementFromPoint(cx, cy) : null;

    return {
      box: toBox(row),
      position: getComputedStyle(row).position,
      dialogBox: toBox(dialog),
      bodyScroll: {
        scrollTop: Math.round(body.scrollTop),
        clientHeight: body.clientHeight,
        scrollHeight: body.scrollHeight,
      },
      hitTest: hit ? (hit as HTMLElement).dataset.testid ?? hit.tagName : null,
    };
  });
}

test.describe('#2114 create dialog action row — desktop viewport unchanged', () => {
  test.use({ viewport: DESKTOP });

  test('the actions stay a static, in-flow block of the centred modal', async ({ page }) => {
    const dialog = await openCreateDialog(page);

    // Centred modal, not a sheet: it may not touch the top or the bottom edge.
    const dialogBox = await dialog.boundingBox();
    expect(dialogBox).not.toBeNull();
    expect(dialogBox!.y).toBeGreaterThan(0);
    expect(dialogBox!.y + dialogBox!.height).toBeLessThan(DESKTOP.height);

    const before = await readActions(page);
    expect(before.position).toBe('static');
    // Unchanged behaviour: the row is the form's last block and therefore
    // still below the fold until the body is scrolled.
    expect(before.box.top).toBeGreaterThan(DESKTOP.height);
  });
});

test.describe('#2114 create dialog action row — phone viewport (390x844)', () => {
  test.use({ viewport: MOBILE });

  test('both actions are inside the sheet, tappable and not covered', async ({ page }) => {
    const dialog = await openCreateDialog(page);
    const dialogBox = await dialog.boundingBox();
    expect(dialogBox).not.toBeNull();

    const state = await readActions(page);

    // Pinned by the stylesheet, not by a scroll position.
    expect(state.position).toBe('sticky');

    // Inside the viewport *and* inside the sheet's own box.
    expect(state.box.top).toBeGreaterThanOrEqual(0);
    expect(state.box.bottom).toBeLessThanOrEqual(MOBILE.height);
    expect(state.box.top).toBeGreaterThanOrEqual(Math.round(dialogBox!.y));
    expect(state.box.bottom).toBeLessThanOrEqual(
      Math.round(dialogBox!.y + dialogBox!.height),
    );

    // WCAG 2.5.8 / #874 DoD 2 touch floor for both actions.
    for (const testId of [SAVE, CANCEL]) {
      const button = page.getByTestId(testId);
      const box = await button.boundingBox();
      expect(box, `${testId} must be rendered`).not.toBeNull();
      expect(box!.height, `${testId} height`).toBeGreaterThanOrEqual(
        TOUCH_TARGET_MIN_PX,
      );
      expect(box!.width, `${testId} width`).toBeGreaterThanOrEqual(
        TOUCH_TARGET_MIN_PX,
      );
      await expect(button).toBeVisible();
    }

    // Hit test: the point at the save button's centre belongs to that button —
    // no overlay, no clipped half, nothing scrolled under it.
    expect(state.hitTest).toBe(SAVE);
  });

  test('the form body scrolls while the action row stays put', async ({ page }) => {
    await openCreateDialog(page);

    const before = await readActions(page);
    // A long create form: the body must remain scrollable, otherwise pinning
    // the row would have "fixed" the symptom by making the form unreachable.
    expect(before.bodyScroll.scrollHeight).toBeGreaterThan(
      before.bodyScroll.clientHeight,
    );

    await page.evaluate(() => {
      const body = document.querySelector('[data-dialog-body]') as HTMLElement;
      body.scrollTop = body.scrollHeight;
    });

    // Wait until the scroll actually landed (no arbitrary sleep).
    await expect
      .poll(async () => (await readActions(page)).bodyScroll.scrollTop, {
        message: 'the sheet body must scroll to its end',
      })
      .toBeGreaterThan(0);

    const after = await readActions(page);
    expect(after.bodyScroll.scrollTop).toBe(
      after.bodyScroll.scrollHeight - after.bodyScroll.clientHeight,
    );

    // Pinned: same screen position, same size, still the hit-test target.
    expect(after.box.top).toBe(before.box.top);
    expect(after.box.bottom).toBe(before.box.bottom);
    expect(after.position).toBe('sticky');
    expect(after.hitTest).toBe(SAVE);

    // The surrounding sheet did not grow or jump while the body scrolled.
    expect(after.dialogBox.top).toBe(before.dialogBox.top);
    expect(after.dialogBox.height).toBe(before.dialogBox.height);

    // And the row is still inside the viewport at the very end of the form.
    expect(after.box.bottom).toBeLessThanOrEqual(MOBILE.height);
  });

  test('the pinned row does not hide the summary line above it at maximum scroll', async ({
    page,
  }) => {
    await openCreateDialog(page);

    // The create-form hint ("Pflichtfelder fehlen noch: …") is the last block
    // before the action row; an over-tight sticky clamp used to pull the row
    // up over it by the body's bottom padding (measured 4px).
    //
    // #2109: the summary only renders once the user has acted on a missing
    // required field, so blur the still-empty title first (it used to be there
    // on mount, which is exactly what that issue measured as premature).
    const title = page.getByTestId('req-new-title-input');
    await title.focus();
    await page.keyboard.press('Tab');
    await expect(page.getByTestId('artifact-form-create-hint')).toBeVisible();

    await page.evaluate(() => {
      const body = document.querySelector('[data-dialog-body]') as HTMLElement;
      body.scrollTop = body.scrollHeight;
    });
    await expect
      .poll(async () => (await readActions(page)).bodyScroll.scrollTop)
      .toBeGreaterThan(0);

    const overlap = await page.evaluate(() => {
      const save = document.querySelector('[data-testid="req-new-save-btn"]') as HTMLElement;
      const row = save.parentElement as HTMLElement;
      const hint = document.querySelector('[data-testid="artifact-form-create-hint"]');
      if (!hint) {
        throw new Error(
          'the create hint is missing — a blurred, still-empty required title must render it (#2109)',
        );
      }
      const hb = hint.getBoundingClientRect();
      const rb = row.getBoundingClientRect();
      return Math.max(0, Math.round(hb.bottom - rb.top));
    });

    // The title is still empty, so this hint is always the block right above
    // the row; it must be readable, not half-covered by the pinned bar.
    expect(overlap).toBe(0);
  });
});

// #2109 (S2-04) — validation output must not precede the user's action.
//
// Measured on beta.8 against this exact dialog, opened empty: `aria-invalid`
// count 0 and `alerts` 0, but the summary hint already read "Pflichtfelder
// fehlen noch: Titel" — a required-field verdict about a form nobody had
// touched. The unit tests pin the renderer's state machine; this case pins the
// real dialog, because the timing only becomes visible once the definition has
// loaded asynchronously and the adapter's `fieldTestIds` are applied.
test.describe('#2109 create dialog — validation timing', () => {
  test.use({ viewport: DESKTOP });

  test('stays quiet until the field is blurred or the form submitted', async ({ page }) => {
    await openCreateDialog(page);

    const title = page.getByTestId('req-new-title-input');
    const hint = page.getByTestId('artifact-form-create-hint');

    // (a) pristine: no field message, no summary, no invalid control.
    await expect(hint).toHaveCount(0);
    await expect(page.getByTestId('req-new-title-input-error')).toHaveCount(0);
    await expect(page.getByRole('alert')).toHaveCount(0);
    await expect(title).not.toHaveAttribute('aria-invalid', 'true');

    // (b) while typing an invalid (whitespace-only) prefix, the field keeps
    // focus and nothing is announced yet.
    await title.click();
    await title.pressSequentially(' ');
    await expect(hint).toHaveCount(0);
    await expect(page.getByRole('alert')).toHaveCount(0);

    // (c) blur raises that field's own message.
    await page.keyboard.press('Tab');
    await expect(page.getByTestId('req-new-title-input-error')).toBeVisible();
    await expect(title).toHaveAttribute('aria-invalid', 'true');
    await expect(hint).toBeVisible();

    // (d) a submit still surfaces everything — and nothing was written.
    await page.getByTestId(SAVE).click();
    await expect(page.getByTestId('req-new-title-input-error')).toBeVisible();
    await expect(page.getByTestId(DIALOG)).toBeVisible();
  });
});
