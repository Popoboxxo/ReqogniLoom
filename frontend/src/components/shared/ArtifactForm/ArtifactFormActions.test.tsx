/**
 * Companion tests for issue #2114 — on a phone the create dialog's action row
 * scrolled away with the form (measured at 390x844 on beta.8: sheet body
 * `scrollHeight` 2076 vs `clientHeight` 666, "Abbrechen"/"Erstellen" at
 * y≈2198, i.e. reachable only after a 1410px internal scroll).
 *
 * The fix pins the row with `position: sticky` inside the sheet's scrolling
 * body. Two things therefore have to hold, and both are pinned here because
 * neither is visible from the component's props:
 *
 *   1. DOM: the row sits inside `<Dialog>`'s body element and is the last
 *      in-flow block of its form — only then can it stick to that body's
 *      bottom edge and only then is nothing left below it that could only be
 *      reached by scrolling past the bar.
 *   2. CSS: the pinning rule exists, addresses that body by its stable
 *      `[data-dialog-body]` hook, and lives *inside* the sheet media query —
 *      the desktop modal and a form embedded in an ordinary page must keep
 *      the static row they had.
 */

import { readFileSync } from "node:fs";
import { join } from "node:path";
import { describe, expect, it, vi } from "vitest";
import { render, screen } from "@testing-library/react";

// The shared i18next instance is not initialised in unit tests; resolve
// `t(key)` to the key and `t(key, { defaultValue })` to that default.
vi.mock("react-i18next", () => ({
  useTranslation: () => ({
    t: (key: string, second?: unknown) => {
      if (typeof second === "string") return second;
      if (second && typeof second === "object" && "defaultValue" in second) {
        return String((second as { defaultValue?: unknown }).defaultValue ?? key);
      }
      return key;
    },
    i18n: { language: "de" },
  }),
}));

import { Dialog } from "../Dialog";
import { ArtifactFormActions } from "./ArtifactFormActions";
import type { ArtifactFormActionState } from "./action-state";

const SAVE_TEST_ID = "test-save";

function makeActions(): ArtifactFormActionState {
  const noop = (): void => undefined;
  return {
    common: { isReadOnly: false, saving: false, missingCreateValue: false },
    create: {
      artifactId: null,
      saveTestId: SAVE_TEST_ID,
      missingCreateLabels: [],
      hintVisible: false,
    },
    changeReason: {
      needed: false,
      value: "",
      invalid: false,
      ref: { current: null },
      errorId: "change-reason-error",
      onChange: noop,
    },
    deprecate: {
      needed: false,
      missing: false,
      confirm: false,
      value: "",
      transition: undefined,
      transitionsError: null,
      onRequest: noop,
      onCancel: noop,
      onChangeReason: noop,
      onConfirm: async () => undefined,
    },
  };
}

describe("<ArtifactFormActions> inside <Dialog> — mobile footer (#2114)", () => {
  it("renders inside the dialog's scrolling body as the form's last block", () => {
    render(
      <Dialog title="Neue Anforderung" onClose={() => undefined}>
        <form>
          <input aria-label="Titel" />
          <ArtifactFormActions actions={makeActions()} onCancel={() => undefined} />
        </form>
      </Dialog>
    );

    const save = screen.getByTestId(SAVE_TEST_ID);
    const actions = save.parentElement;
    expect(actions).not.toBeNull();

    const panel = screen.getByTestId("dialog");
    const body = panel.querySelector("[data-dialog-body]");
    // Without the body hook the stylesheet's scoped rule can never match.
    expect(body).not.toBeNull();
    expect(body!.contains(actions!)).toBe(true);

    // Last in flow: a row pinned to the bottom edge must not have further
    // fields below it, or those fields would be unreachable behind the bar.
    expect(actions!.parentElement!.lastElementChild).toBe(actions);
  });

  it("keeps both actions in the row that gets pinned", () => {
    render(
      <Dialog title="Neue Anforderung" onClose={() => undefined}>
        <form>
          <ArtifactFormActions actions={makeActions()} onCancel={() => undefined} />
        </form>
      </Dialog>
    );

    const actions = screen.getByTestId(SAVE_TEST_ID).parentElement!;
    expect(actions.querySelector('[data-testid="artifact-form-cancel"]')).not.toBeNull();
    expect(actions.querySelector(`[data-testid="${SAVE_TEST_ID}"]`)).not.toBeNull();
    expect(actions.querySelectorAll("button")).toHaveLength(2);
  });
});

const CSS = readFileSync(join(__dirname, "ArtifactForm.module.css"), "utf-8");
const SHEET_QUERY = "@media (max-width: 640px)";
const [BASE_CSS, ...sheetParts] = CSS.split(SHEET_QUERY);
const SHEET_CSS = sheetParts.join(SHEET_QUERY);

/** Declarations of the first `.actions { … }` block in `source`. */
function actionBlock(source: string): string {
  const match = /\.actions\s*\{([^}]*)\}/.exec(source);
  expect(match, "…the .actions rule must exist").not.toBeNull();
  return match![1];
}

describe("ArtifactForm.module.css — pinned action row contract (#2114)", () => {
  it("has exactly one sheet media query to split on", () => {
    expect(sheetParts.length).toBe(1);
    expect(SHEET_CSS).toBeTruthy();
  });

  it("leaves the desktop / in-page action row static", () => {
    expect(actionBlock(BASE_CSS)).not.toContain("position: sticky");
  });

  it("pins the row to the bottom of the dialog body inside the sheet query", () => {
    expect(SHEET_CSS).toContain(":global([data-dialog-body]) .actions");
    expect(SHEET_CSS).toMatch(
      /:global\(\[data-dialog-body\]\)\s*\.actions\s*\{[^}]*position:\s*sticky;/
    );
    // The clamp is offset by the row's own negative bottom margin (the body's
    // `padding-bottom` it cancels); with `bottom: 0` the "stuck" position
    // pulls the row up over the summary line above it (measured: 4px).
    expect(SHEET_CSS).toMatch(
      /:global\(\[data-dialog-body\]\)\s*\.actions\s*\{[^}]*bottom:\s*calc\(-1 \* var\(--space-5\)\);/
    );
    // Opaque, themed surface — fields scroll underneath the pinned row.
    expect(SHEET_CSS).toMatch(
      /:global\(\[data-dialog-body\]\)\s*\.actions\s*\{[^}]*background:\s*var\(--color-surface-raised\);/
    );
  });

  it("does not pin a form that is not inside a dialog body", () => {
    // A bare `.actions` rule inside the sheet query would also pin every
    // artifact form embedded in a page (edit panes), which is out of scope.
    expect(SHEET_CSS).not.toMatch(/(^|\n)\s*\.actions\s*\{/);
  });

  it("gives the pinned actions the 44px touch-target rung", () => {
    expect(SHEET_CSS).toMatch(
      /:global\(\[data-dialog-body\]\)\s*\.actions button\s*\{[^}]*min-height:\s*var\(--btn-h-lg\);/
    );
  });
});
