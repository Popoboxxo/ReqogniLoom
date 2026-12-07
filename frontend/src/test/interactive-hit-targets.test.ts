/**
 * Interactive hit-target contract (issue #1395, WCAG 2.2 AA SC 2.5.8).
 *
 * jsdom has no layout engine, so a rendered box cannot be asserted here. Like
 * `theme-contrast.test.ts` (its `rulesFor()` helper) and
 * `responsive-card-grids.test.ts`, this suite asserts the *stylesheet
 * declarations* that decide the box instead, and resolves the referenced
 * custom property to real pixels so "uses a token" cannot silently mean
 * "uses a 20px token".
 *
 * Why exactly these controls:
 * - `<IdChip>`'s copy button and the Requirement list's per-row delete trigger
 *   were the two measured failures (24x20 and 22x22). Both capped their own
 *   box below the inherited `.btn-*` geometry, so the floor has to live in
 *   their own rule — a descendant/global rule cannot win against it.
 * - The Requirement detail's section toggles and the TraceSpine verification
 *   badge carry no geometry of their own; they are >=24px because they keep
 *   the `btn-ghost` chrome (`min-height: --btn-h-md` in global.css). That
 *   composition is pinned so a later rewrite cannot strip the class and
 *   silently reintroduce the 20/23.6px boxes without a red test.
 */
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { describe, expect, it } from "vitest";

const SRC_DIR = join(__dirname, "..");
const TOKENS_CSS = readFileSync(join(SRC_DIR, "styles", "tokens.css"), "utf-8");
const GLOBAL_CSS = readFileSync(join(SRC_DIR, "styles", "global.css"), "utf-8");

/** WCAG 2.2 SC 2.5.8 minimum target size, in CSS px. */
const HIT_TARGET_MIN_PX = 24;

function readSource(relativePath: string): string {
  return readFileSync(join(SRC_DIR, relativePath), "utf-8");
}

/** First declaration block of the given selector (same shape as theme-contrast's `rulesFor`). */
function rulesFor(css: string, selector: string): string {
  const match = new RegExp(`${selector.replace(/\./g, "\\.")}\\s*\\{([^}]*)\\}`).exec(css);
  if (match === null) throw new Error(`no rule for ${selector}`);
  return match[1];
}

/** The `--name: <value>` declaration of a token, or null when undefined. */
function tokenValue(css: string, name: string): string | null {
  const match = new RegExp(`^\\s*${name}\\s*:\\s*([^;]+);`, "m").exec(css);
  return match === null ? null : match[1].trim();
}

/**
 * Resolve a spacing/size token to CSS px. Only the two units the token file
 * actually uses are supported (`rem` against the 16px default root the app
 * never overrides, and `px`); anything else fails loudly so a unit change is
 * not silently read as 0.
 */
function tokenPx(css: string, name: string): number {
  const raw = tokenValue(css, name);
  if (raw === null) throw new Error(`token ${name} is not defined`);
  const value = /^(\d*\.?\d+)(rem|px)$/.exec(raw);
  if (value === null) throw new Error(`token ${name} has unsupported value '${raw}'`);
  return Number(value[1]) * (value[2] === "rem" ? 16 : 1);
}

/** `min-height`/`min-width` of a rule, resolved through its token. */
function declaredFloor(ruleBody: string, property: "min-height" | "min-width"): number {
  const match = new RegExp(`${property}\\s*:\\s*var\\((--[a-z0-9-]+)\\)`).exec(ruleBody);
  if (match === null) throw new Error(`no token-based ${property} in rule`);
  return tokenPx(TOKENS_CSS, match[1]);
}

describe("interactive hit targets meet WCAG 2.2 SC 2.5.8 (issue #1395)", () => {
  it("builds every floored control on a token that is at least 24px", () => {
    // The fix reuses the existing spacing scale instead of introducing a new
    // size token: --space-6 is the first step at or above the WCAG minimum.
    expect(tokenPx(TOKENS_CSS, "--space-6")).toBeGreaterThanOrEqual(HIT_TARGET_MIN_PX);
    // The button scale starts above the minimum too, which is why a control
    // that keeps the shared `.btn-*` chrome needs no floor of its own.
    expect(tokenPx(TOKENS_CSS, "--btn-h-sm")).toBeGreaterThanOrEqual(HIT_TARGET_MIN_PX);
  });

  it("floors the IdChip copy control at 24x24 (was 24x20)", () => {
    const rule = rulesFor(readSource("components/shared/IdChip/IdChip.module.css"), ".copyButton");

    expect(declaredFloor(rule, "min-height")).toBeGreaterThanOrEqual(HIT_TARGET_MIN_PX);
    expect(declaredFloor(rule, "min-width")).toBeGreaterThanOrEqual(HIT_TARGET_MIN_PX);
    // The 20px (--space-5) cap this control used to carry must not come back:
    // it beat the inherited `.btn-sm` min-height by cascade order.
    expect(rule).not.toMatch(/min-height\s*:\s*var\(--space-5\)/);
  });

  it("floors the Requirement list delete control at 24x24 (was 22x22)", () => {
    const rule = rulesFor(
      readSource("components/RequirementEditors/RequirementList.module.css"),
      ".deleteButton"
    );

    expect(declaredFloor(rule, "min-height")).toBeGreaterThanOrEqual(HIT_TARGET_MIN_PX);
    expect(declaredFloor(rule, "min-width")).toBeGreaterThanOrEqual(HIT_TARGET_MIN_PX);
    // A fixed pixel box was what made it 22x22; only the token floors remain.
    expect(rule).not.toMatch(/(^|[^-])(width|height)\s*:\s*\d+px/);
    // The 14px glyph must stay legible and centred, not be shrunk to fit.
    expect(rule).toMatch(/justify-content\s*:\s*center/);
  });

  it("keeps the shared btn-ghost chrome on the detail-route disclosure controls", () => {
    // These two controls declare no height of their own: their >=24px box
    // comes entirely from `.btn-ghost`'s `min-height: var(--btn-h-md)`. Pin
    // both halves of that composition.
    const base = rulesFor(GLOBAL_CSS, ".btn-ghost");
    expect(base).toMatch(/min-height\s*:\s*var\(--btn-h-md\)/);
    expect(tokenPx(TOKENS_CSS, "--btn-h-md")).toBeGreaterThanOrEqual(HIT_TARGET_MIN_PX);

    const sections = readSource("components/shared/ArtifactForm/ArtifactSections.tsx");
    expect(sections).toContain("`btn-ghost ${styles.sectionHeader}`");

    const traceSpine = readSource("components/shared/TraceSpine/TraceSpine.tsx");
    expect(traceSpine).toMatch(/className=\{`btn-ghost \$\{/);
  });

  // Task 11 (Schnitt 4b) — mobile sheet controls. SC 2.5.8 AA is 24px (the
  // floor pinned above); the mobile *touch* contract of plan §3.5 raises the
  // sheet controls (trace-footer bar, expand/collapse, inspector sheet close,
  // impact drawer close) to >=44px. A rendered box cannot be measured in
  // jsdom, so this suite pins the token that provides the 44px floor and the
  // E2E spec that performs the real bounding-box measurement. Keeping the two
  // linked here stops the runtime check from being silently deleted.
  it("provides a 44px touch-floor token and a mobile E2E >=44px bounding-box check", () => {
    expect(tokenPx(TOKENS_CSS, "--btn-h-lg")).toBe(44);

    const e2eSpec = readFileSync(
      join(SRC_DIR, "..", "..", "e2e", "tests", "mobile-sheets.spec.ts"),
      "utf-8"
    );
    const mobileHelper = readFileSync(
      join(SRC_DIR, "..", "..", "e2e", "helpers", "mobile.ts"),
      "utf-8"
    );
    expect(mobileHelper).toMatch(/TOUCH_TARGET_MIN_PX\s*=\s*44/);
    expect(mobileHelper).toMatch(/boundingBox\(\)/);
    // The mobile spec must actually call the measurement helper (not just
    // import it) so the >=44px check cannot silently disappear from the run.
    expect(e2eSpec).toMatch(/expectTouchTarget\(/);
  });
});

// ---------------------------------------------------------------------------
// Issue #2108 — the *touch* rung.
//
// The gate above pins the 24px AA floor. The beta.8 audit (#2108) measured the
// same controls at 36/32/24/13px and asked for the 44px platform touch size on
// touch hardware. The fix therefore cannot grow the desktop chrome (36px page
// headers, 32px tabs, 24px row actions, the 26px dense nav rail of #2113 are
// all deliberate and stay), so every enlargement lives in an
// `@media (pointer: coarse)` block — the split this repo already uses for the
// sidebar (#2113) and the mobile sheets (plan §3.5).
//
// jsdom has no layout engine, so this block pins the declarations that decide
// the box; the rendered bounding box (including the 13px glyph's LABEL row) is
// measured by e2e/tests/touch-targets-2108.spec.ts. The pair is asserted
// together at the bottom so the runtime gate cannot be deleted silently.
// ---------------------------------------------------------------------------

/** Remove block comments — a rule's docstring may *mention* a declaration. */
function stripComments(css: string): string {
  return css.replace(/\/\*[\s\S]*?\*\//g, "");
}

/**
 * Bodies of every `@media (pointer: coarse)` block of a stylesheet.
 *
 * Brace-counted (not "up to the first `}`"), because the block contains nested
 * rules — an `indexOf("}")` would return after the first declaration. All
 * blocks are returned: a stylesheet legitimately carries more than one (global
 * `global.css` has the iOS focus-zoom block and the touch-rung block), and
 * taking only the first would silently pass a selector that lives in the
 * second.
 */
function coarseBlocks(css: string): string[] {
  const source = stripComments(css);
  const blocks: string[] = [];
  let from = 0;
  for (;;) {
    const start = source.indexOf("@media (pointer: coarse)", from);
    if (start === -1) return blocks;
    const open = source.indexOf("{", start);
    let depth = 0;
    let close = -1;
    for (let index = open; index < source.length; index += 1) {
      if (source[index] === "{") depth += 1;
      else if (source[index] === "}") {
        depth -= 1;
        if (depth === 0) {
          close = index;
          break;
        }
      }
    }
    if (close === -1) throw new Error("unterminated @media (pointer: coarse) block");
    blocks.push(source.slice(open + 1, close));
    from = close + 1;
  }
}

/** Declaration body of `selector` inside any coarse block. */
function coarseRule(css: string, selector: string): string {
  const escaped = selector.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  for (const block of coarseBlocks(css)) {
    // The selector may be one entry of a selector list, so match it at a rule
    // boundary and then read the block that follows (`{` … `}`).
    const match = new RegExp(`(^|[\\s,])${escaped}\\s*[,{]`, "m").exec(block);
    if (match === null) continue;
    const open = block.indexOf("{", match.index + match[0].length - 1);
    const close = block.indexOf("}", open);
    if (open === -1 || close === -1) continue;
    return block.slice(open + 1, close);
  }
  throw new Error(`${selector} has no floor inside @media (pointer: coarse)`);
}

/** `selector → declarations` for every rule inside a coarse block. */
function rulesIn(block: string): Array<{ selector: string; body: string }> {
  const rules: Array<{ selector: string; body: string }> = [];
  let index = 0;
  while (index < block.length) {
    const open = block.indexOf("{", index);
    if (open === -1) break;
    const selector = block.slice(index, open).trim();
    const close = block.indexOf("}", open);
    if (close === -1) break;
    rules.push({ selector, body: block.slice(open + 1, close) });
    index = close + 1;
  }
  return rules;
}

/** Assert a coarse rule carries the 44px touch rung on every named property. */
function expectTouchRung(
  ruleBody: string,
  properties: ReadonlyArray<"min-height" | "min-width" | "height" | "width">,
  selector: string
): void {
  for (const property of properties) {
    const match = new RegExp(`${property}\\s*:\\s*var\\((--[a-z0-9-]+)\\)`).exec(ruleBody);
    expect(match, `${selector} has no token-based ${property} in its coarse block`).not.toBeNull();
    const px = tokenPx(TOKENS_CSS, match![1]);
    expect(
      px,
      `${selector} ${property} = ${px}px is below the 44px touch rung`
    ).toBeGreaterThanOrEqual(44);
  }
}

/**
 * Every control the audit measured below 44x44 (issue #2108, 390x844 coarse
 * pointer), with the box it had. `measure: width+height` rows are square-ish
 * targets whose width matters too; the rest are already wide enough and only
 * needed their height raised.
 */
const TOUCH_RUNG_CONTROLS: ReadonlyArray<{
  control: string;
  file: string;
  selector: string;
  properties: ReadonlyArray<"min-height" | "min-width" | "height" | "width">;
  measuredBefore: string;
}> = [
  {
    control: "sidebar burger",
    file: "components/NavigationShell/SidebarNavigation.module.css",
    selector: ".burgerButton",
    properties: ["width", "height"],
    measuredBefore: "36x36",
  },
  {
    control: "list toolbar filters",
    file: "components/shared/ListToolbar.module.css",
    selector: ".control",
    properties: ["height", "min-height", "min-width"],
    measuredBefore: "h32 / 37w at 768",
  },
  {
    control: "requirement row actions",
    file: "components/RequirementEditors/RequirementList.module.css",
    selector: ".deleteButton",
    properties: ["min-width", "min-height"],
    measuredBefore: "24x24",
  },
  {
    control: "ID chip copy",
    file: "components/shared/IdChip/IdChip.module.css",
    selector: ".copyButton",
    properties: ["min-width", "min-height"],
    measuredBefore: "24x24",
  },
  {
    control: "interview dock toggle",
    file: "components/InterviewWidget/InterviewWidget.module.css",
    selector: ".toggle",
    properties: ["width", "height"],
    measuredBefore: "40x40",
  },
  {
    control: "audit filter selects",
    file: "components/Audit/audit-dashboard.module.css",
    selector: ".select",
    properties: ["min-height"],
    measuredBefore: "h30",
  },
  {
    control: "audit rule-id disclosure",
    file: "components/Audit/audit-dashboard.module.css",
    selector: ".groupRuleId",
    properties: ["min-height"],
    measuredBefore: "h24",
  },
  {
    control: "backup fields",
    file: "components/WorkspaceSettings/BackupRestoreSection.module.css",
    selector: ".input",
    properties: ["min-height"],
    measuredBefore: "h38",
  },
  {
    control: "backup restore trigger",
    file: "components/WorkspaceSettings/BackupRestoreSection.module.css",
    selector: ".restoreLinkButton",
    properties: ["min-height"],
    measuredBefore: "h32",
  },
  {
    control: "backup create",
    file: "components/WorkspaceSettings/BackupRestoreSection.module.css",
    selector: ".createButton",
    properties: ["min-height"],
    measuredBefore: "h36",
  },
  {
    control: "MCP token link",
    file: "components/WorkspaceSettings/McpConnectionSection.module.css",
    selector: ".tokenLink",
    properties: ["min-height"],
    measuredBefore: "h24",
  },
  {
    control: "clone-name field",
    file: "components/SystemSettings/WorkspaceAdminSection.module.css",
    selector: ".cloneInput",
    properties: ["min-height"],
    measuredBefore: "h38",
  },
  {
    control: "empty-state CTA",
    file: "components/shared/EmptyState/EmptyState.module.css",
    selector: ".primaryButton",
    properties: ["min-height"],
    measuredBefore: "h36",
  },
  {
    control: "settings tabs",
    file: "components/WorkspaceSettings/WorkspaceSettings.module.css",
    selector: ".tablist .tab",
    properties: ["min-height"],
    measuredBefore: "h36",
  },
  {
    control: "workspace banner save",
    file: "components/WorkspaceSettings/WorkspaceBannerSection.module.css",
    selector: ".saveButton",
    properties: ["min-height"],
    measuredBefore: "h36",
  },
  {
    control: "workspace card preset badge",
    file: "components/DashboardViews/WorkspaceCard.module.css",
    selector: ".presetBadge",
    properties: ["min-height"],
    measuredBefore: "h36",
  },
  {
    control: "tree disclosure chevron",
    file: "components/shared/WorkspaceTree/workspace-tree.module.css",
    selector: ".toggle",
    properties: ["width", "height", "min-width", "min-height"],
    measuredBefore: "24x24",
  },
];

describe("touch targets reach the 44px rung on coarse pointers (issue #2108)", () => {
  it("floors the shared primitives in global.css without touching fine pointers", () => {
    const touchBlock = coarseBlocks(GLOBAL_CSS).find((block) => block.includes(".btn-primary"));
    expect(touchBlock, "global.css carries no coarse-pointer touch-rung block").toBeDefined();
    const block = touchBlock!;

    // The text-button scale and the segmented tabs.
    for (const selector of [
      ".btn-primary",
      ".btn-secondary",
      ".btn-danger",
      ".btn-ghost",
      ".btn-sm",
      ".btn-lg",
      ".btn-tab",
    ]) {
      expect(block, `${selector} must be floored in the coarse block`).toContain(selector);
    }
    expectTouchRung(coarseRule(GLOBAL_CSS, ".btn-tab"), ["min-height"], ".btn-tab");
    expectTouchRung(
      coarseRule(GLOBAL_CSS, ".btn-icon"),
      ["width", "min-width", "min-height"],
      ".btn-icon"
    );
    expectTouchRung(coarseRule(GLOBAL_CSS, ".field-input"), ["min-height"], ".field-input");

    // The checkbox/radio hit area is the wrapping LABEL, never the glyph
    // (ENT-G4=A) — the 13x13 input stays native and is not sized here.
    expect(block).toMatch(/label:has\(> input\[type="checkbox"\]/);
    expect(block).toMatch(/label:has\(> input\[type="radio"\]/);
    for (const { selector } of rulesIn(block)) {
      if (/input\[type="(checkbox|radio)"\]/.test(selector)) {
        expect(selector, "only the wrapping label may carry the hit area").toMatch(/^label:has\(/);
      }
    }
  });

  it("keeps the desktop (fine pointer) density the audit did not ask to change", () => {
    // The md/sm/xs rungs are the desktop design; the fix is a coarse-pointer
    // override, so the top-level rules must still declare them.
    expect(GLOBAL_CSS).toMatch(
      /\.btn-primary,\s*\.btn-secondary,\s*\.btn-danger,\s*\.btn-ghost\s*\{[^}]*min-height\s*:\s*var\(--btn-h-md\)/
    );
    expect(rulesFor(GLOBAL_CSS, ".btn-sm")).toMatch(/min-height\s*:\s*var\(--btn-h-sm\)/);
    expect(rulesFor(GLOBAL_CSS, ".btn-tab")).toMatch(/min-height\s*:\s*var\(--btn-h-sm\)/);
    expect(tokenPx(TOKENS_CSS, "--btn-h-md")).toBeLessThan(44);
    expect(tokenPx(TOKENS_CSS, "--btn-h-sm")).toBeLessThan(44);
  });

  it.each(TOUCH_RUNG_CONTROLS)(
    "floors $control (was $measuredBefore) at 44px on coarse pointers",
    ({ file, selector, properties }) => {
      expectTouchRung(coarseRule(readSource(file), selector), properties, selector);
    }
  );

  it("pairs the declaration gate with a rendered-box E2E sweep at 44px", () => {
    const spec = readFileSync(
      join(SRC_DIR, "..", "..", "e2e", "tests", "touch-targets-2108.spec.ts"),
      "utf-8"
    );
    // The measurement must be a real bounding box at the touch floor ...
    expect(spec).toMatch(/MIN_TOUCH_TARGET_PX\s*=\s*44/);
    expect(spec).toMatch(/boundingBox\(\)/);
    // ... on a coarse-pointer device (the media query the fix is scoped to) ...
    expect(spec).toMatch(/devices\['Pixel 7'\]/);
    // ... and the label row, not the raw 13px glyph, must be the measured box.
    expect(spec).toMatch(/labelRowOf\(/);
  });
});
