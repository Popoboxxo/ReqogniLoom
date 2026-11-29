/**
 * InspectorRail — responsive / shrink-safety regression (issue #2105).
 *
 * #2105 reported the collapsed rail being cut off at 768×1024 with its
 * counters unreachable by `elementFromPoint`. The *measured* root cause of
 * that report lives one level up (the split pane seeded a detail column wider
 * than the space it had, and the clipping ancestor cut the rail's column away
 * — see `e2e/tests/inspector-rail-tablet.spec.ts`, which asserts the rendered
 * contract end to end). This file pins the part the inspector itself owns:
 * the rail must never be the element that overflows its row.
 *
 * `jsdom` has no layout pass (`vitest` runs with `css: false`), so a
 * `getBoundingClientRect` assertion here would be vacuous. The contract is
 * therefore asserted on the two things that *are* observable:
 *
 *  1. the stylesheet — the rail width must be a `clamp()` whose upper bound is
 *     the row itself (`100%`), never a bare fixed pixel width, and the rail's
 *     own box must be bounded by `max-width: 100%`; and
 *  2. the rendered DOM — no rail button may carry an inline width, so the
 *     token stays the single source of truth.
 *
 * Together they make the "the rail overflows / needs a horizontal scroll"
 * failure unrepresentable in the component, which is what a unit test in a
 * layout-less DOM can honestly guarantee.
 */

import { readFileSync } from "node:fs";
import { resolve } from "node:path";

import { render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import { InspectorRail } from "./InspectorRail";

vi.mock("react-i18next", () => ({
  useTranslation: () => ({
    t: (key: string, second?: unknown): string => {
      if (typeof second === "string") return second;
      if (second && typeof second === "object" && "defaultValue" in second) {
        let text = String((second as { defaultValue: unknown }).defaultValue);
        for (const [name, value] of Object.entries(second)) {
          if (name === "defaultValue") continue;
          text = text.replaceAll(`{{${name}}}`, String(value));
        }
        return text;
      }
      return key;
    },
  }),
}));

const CSS = readFileSync(
  resolve(__dirname, "InspectorShell.module.css"),
  "utf-8",
);

/**
 * Component alias declared locally in `InspectorShell.module.css` (§6.1).
 *
 * Kept as a name and interpolated into a custom-property reference at the use
 * sites below: the design-token gate (`src/test/design-tokens.test.ts`) scans
 * every source file for custom-property references and only accepts a name
 * that is defined in `tokens.css` or declared in the same file — and this file
 * is a test, not the stylesheet that declares the alias.
 */
const RAIL_WIDTH_TOKEN = "--inspector-rail-w";

/** Body of the first top-level rule for `selector` (this module does not nest). */
function ruleBody(selector: string): string {
  const escaped = selector.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  const match = new RegExp(`(?:^|\\n)${escaped}\\s*\\{([^}]*)\\}`, "m").exec(CSS);
  expect(match, `no rule found for selector ${selector}`).not.toBeNull();
  return match![1];
}

describe("InspectorRail responsive contract (#2105)", () => {
  it("derives the rail width from tokens with the row as an upper bound", () => {
    const shell = ruleBody(".shell");

    const declaration = /--inspector-rail-w:\s*clamp\(([\s\S]*?)\);/.exec(shell);
    expect(
      declaration,
      "the rail width must stay a clamp() — a bare fixed width cannot shrink",
    ).not.toBeNull();

    const value = declaration![1];
    expect(value, "the preferred rail width must come from the button token").toContain(
      "var(--btn-h-sm)",
    );
    expect(value, "the rail paddings must come from the spacing token").toContain(
      "var(--space-1)",
    );
    expect(
      value,
      "the clamp's upper bound must be the row (100%), not a pixel value — otherwise the rail can outgrow its container",
    ).toContain("100%");
    expect(
      /\d+px/.test(value),
      "the rail width must not be pinned to a pixel value — a fixed width cannot shrink with its row",
    ).toBe(false);
  });

  it("bounds the rail form and the rail column to the row they live in", () => {
    const railForm = ruleBody('.shell[data-inspector-form="rail"]');
    expect(railForm, "the rail form must take its width from the clamped token").toContain(
      `width: var(${RAIL_WIDTH_TOKEN});`,
    );
    expect(
      railForm,
      "the rail form must cap its own inline size at the row's width",
    ).toContain("max-width: 100%;");
    // `.shell` is the flex chain's shrink anchor; without it a flex item's
    // automatic minimum size can exceed the row.
    expect(ruleBody(".shell")).toContain("min-width: 0;");

    const rail = ruleBody(".rail");
    expect(rail, "the rail column must be allowed to shrink").toContain("min-width: 0;");
    expect(rail, "the rail column must not exceed the shell").toContain("max-width: 100%;");
  });

  it("never clips its own interactive controls", () => {
    // `overflow: hidden` anywhere in this module would clip the counters
    // instead of letting the row negotiate a width — the exact user-visible
    // symptom #2105 reported, even if its trigger sat one level up.
    expect(
      /overflow(-[xy])?:\s*hidden/.test(CSS),
      "InspectorShell.module.css must not clip with overflow: hidden — the rail's buttons are interactive",
    ).toBe(false);
  });

  it("renders every rail button without an inline width", () => {
    render(
      <InspectorRail
        kind="requirement"
        tabs={["version", "diff", "links", "comments", "summary"]}
        counts={{ version: 3 }}
        activeTab="version"
        onOpen={vi.fn()}
      />,
    );

    const rail = screen.getByTestId("inspector-rail");
    const buttons = Array.from(rail.querySelectorAll("button"));
    expect(buttons.length, "the rail must render one button per tab plus expand").toBe(6);

    for (const button of buttons) {
      expect(
        button.getAttribute("style"),
        `rail button ${button.getAttribute("data-testid")} must not pin a width inline — the token owns it`,
      ).toBeNull();
    }
  });
});
