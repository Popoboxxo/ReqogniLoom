/**
 * audit-dashboard.module.css — card clipping contract (M-1931).
 *
 * The rule-info popover (#1262) is absolutely positioned inside the group
 * header. An `overflow: hidden` on the group card cut it off, so the popover
 * was unreadable for short groups and near the card's edges. jsdom computes no
 * layout, so the contract is pinned against the stylesheet itself (same
 * approach as InspectorRail.responsive.test.tsx).
 */

import { readFileSync } from "node:fs";
import { join } from "node:path";
import { describe, it, expect } from "vitest";

const CSS = readFileSync(join(__dirname, "audit-dashboard.module.css"), "utf-8");

/** Body of the first rule whose selector is exactly `selector`. */
function ruleBody(selector: string): string {
  const escaped = selector.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  const match = CSS.match(new RegExp(`${escaped}\\s*\\{([^}]*)\\}`));
  expect(match, `missing rule ${selector}`).not.toBeNull();
  return match?.[1] ?? "";
}

describe("audit-dashboard.module.css", () => {
  it("does not clip the rule-info popover of a finding group (M-1931)", () => {
    expect(
      /overflow(-[xy])?:\s*hidden/.test(ruleBody(".groupSection")),
      ".groupSection must not clip with overflow: hidden — the rule-id popover opens inside its header"
    ).toBe(false);
  });
});
