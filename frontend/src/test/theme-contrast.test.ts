/**
 * WCAG 2.1 AA contrast tests for every registered theme (multi-palette
 * theming Phase 3, Task 3, issue #568).
 *
 * `styles/tokens.css`'s own header promises that "every new theme runs the
 * same 4.5:1 contrast check as ch. 8.5 before it is released" — until this
 * file that check was a manual, undocumented step. Nothing verified it for
 * ANY theme, including the two pre-existing ones (`dark`/`light`), so this
 * test covers all five.
 *
 * What it does, end to end:
 *   1. reads the REAL `styles/tokens.css` (no fixture copy — a fixture would
 *      drift silently from the file the app actually ships),
 *   2. parses it into one `{token -> raw value}` map per theme, applying the
 *      same cascade a browser applies (`:root[data-theme="x"]` overlays the
 *      bare `:root` blocks, so a theme block inherits the shared primitive
 *      pool without redeclaring it),
 *   3. walks each var() reference chain down to a literal `#hex` / `rgba(...)`
 *      value (written without a concrete token name on purpose — the sibling
 *      `design-tokens.test.ts` scanner treats any literal var() reference in
 *      any source file, comments included, as a real token usage),
 *   4. alpha-composites translucent values over the SAME theme's own
 *      `--color-surface` (the dark-style badge fills are `rgba(..., 0.2)`;
 *      their effective rendered contrast is nothing like their full-opacity
 *      hex, so skipping this step would silently over-report every dark
 *      theme's badge contrast),
 *   5. computes the WCAG 2.1 relative luminance / contrast ratio and asserts
 *      >= 4.5:1 for the foreground/background token pairs below.
 *
 * No new dependency: the WCAG math is ~15 lines and fully specified in
 * https://www.w3.org/TR/WCAG21/#dfn-relative-luminance and #dfn-contrast-ratio.
 *
 * Pairs that do not clear AA today are pinned at their exact measured ratio
 * in `KNOWN_AA_SHORTFALLS` rather than excluded — see the comment there.
 *
 * Set `CONTRAST_TABLE=1` when running this file to print the full measured
 * ratio table (used for the Phase 3 task reports):
 *   cd frontend && CONTRAST_TABLE=1 npx vitest run src/test/theme-contrast.test.ts
 */
import { readFileSync } from "node:fs";
import { join, resolve } from "node:path";
import { describe, expect, it } from "vitest";
const TOKENS_FILE = join(resolve(__dirname, ".."), "styles", "tokens.css");

/** WCAG 2.1 AA minimum for normal-size text. */
const AA_MIN_RATIO = 4.5;

/**
 * WCAG 2.1 SC 1.4.11 minimum for non-text UI components / graphical objects,
 * including the keyboard focus indicator (axe does NOT audit this, so an
 * axe-green suite can still hide a real AA violation). Kept deliberately
 * separate from `AA_MIN_RATIO` — a focus ring is not text and must never be
 * held to (or excused by) the 4.5:1 text floor.
 */
const NON_TEXT_MIN_RATIO = 3;

/** Every theme id the app ships (`dark` lives on the bare `:root` block). */
const THEME_IDS = ["dark", "light", "bauhaus", "nordic", "sepia"] as const;
type ThemeId = (typeof THEME_IDS)[number];

/**
 * Foreground/background token pairs that carry text and therefore must clear
 * AA. Deliberately NOT an exhaustive sweep of all 72 tokens: only pairs where
 * this codebase actually paints one token's color as text on the other's
 * background (see StatusBadge, the badge variants in `global.css`, and the
 * primary-button rule set).
 *
 * 3rd element: the backdrop token a translucent `bg` composites over —
 * `--color-surface` (the page background) for every pair above. Task 10
 * (contrast remediation, GESAMTTEST_BERICHT_2026-08-21 §5 findings 4-5)
 * added the sidebar/nav-chrome pairs below, which live on `--color-nav-bg`
 * instead — a permanently-dark chrome background that does NOT track
 * `--color-surface` (it is frozen to the same navy value in all 5 themes),
 * so those two explicitly override it. Always written out (rather than left
 * optional) — an optional tuple element made `it.each`'s inferred parameter
 * types collapse to `string | undefined` for every element, not just the
 * omitted one.
 */
const CONTRAST_PAIRS: ReadonlyArray<readonly [fg: string, bg: string, backdrop: string]> = [
  ["--color-text", "--color-surface", "--color-surface"],
  ["--color-on-primary", "--color-primary", "--color-surface"],
  // Contrast-audit follow-up (#140/#161 blast-radius analysis, 2026-08-28):
  // --color-on-danger/-success/-warning were added so the dozens of call
  // sites hardcoding `color: "white"` on these three backgrounds (badges,
  // buttons, MetricsDashboard tiles) could pick a text color that actually
  // clears AA per theme, instead of assuming white always works. See
  // tokens.css's own comments at each --color-on-* declaration for the
  // full per-theme measured ratios (including bauhaus's new
  // --palette-bauhaus-terracotta-650, which fixed a real, previously
  // unreported 4.25:1 shortfall). All 15 (3 pairs x 5 themes) clear AA
  // today — none needed a KNOWN_AA_SHORTFALLS entry.
  ["--color-on-danger", "--color-danger", "--color-surface"],
  ["--color-on-success", "--color-success", "--color-surface"],
  ["--color-on-warning", "--color-warning", "--color-surface"],
  ["--color-badge-success-text", "--color-badge-success-bg", "--color-surface"],
  ["--color-badge-danger-text", "--color-badge-danger-bg", "--color-surface"],
  ["--color-badge-warning-text", "--color-badge-warning-bg", "--color-surface"],
  ["--color-badge-neutral-text", "--color-badge-neutral-bg", "--color-surface"],
  ["--color-badge-info-text", "--color-badge-info-bg", "--color-surface"],
  // Task 10: --color-text-muted-on-surface (GESAMTTEST_BERICHT_2026-08-21
  // §10.1 — was failing in bauhaus/sepia specifically, 4.21:1/3.80:1).
  ["--color-text-muted", "--color-surface", "--color-surface"],
  // Task 10: SidebarNavigation.module.css's .buildVersion (was
  // --color-text-muted at 70% opacity — 1.69-3.85:1 in all 5 themes) now
  // uses --color-nav-text-muted, the token this file's own .terminologyLabel
  // sibling already used for the same role. Fix round 1: .langNotice had the
  // identical bug (plain --color-text-muted, no opacity, on --color-nav-bg —
  // 2.17:1/2.61:1/2.78:1 in light/bauhaus/sepia) and got the identical fix,
  // so this one token-pair entry covers both components — no separate row
  // needed since CONTRAST_PAIRS asserts per token pair, not per component.
  ["--color-nav-text-muted", "--color-nav-bg", "--color-nav-bg"],
  // Task 10: .presetBadge (was --color-primary on a hardcoded translucent
  // royal-blue chip — 2.06:1 in 4 of 5 themes) now uses the dedicated,
  // frozen --color-nav-badge-* pair sized for the sidebar chrome.
  ["--color-nav-badge-text", "--color-nav-badge-bg", "--color-nav-bg"],
  // #1280 (WCAG 1.4.3): primary-as-TEXT. --color-primary is a *fill* colour
  // (white text sits on it), so as text on the page surface it measures only
  // 2.76:1 in dark (dashboard KPI numbers, /audit's "Modify" action). The
  // dedicated --color-primary-text token is the readable variant per theme and
  // must clear AA everywhere it is painted as text.
  ["--color-primary-text", "--color-surface", "--color-surface"],
  // #1258 (WCAG 1.4.3): `.btn-danger` is an OUTLINE button — its label is
  // painted on the page/card surface, NOT on --color-danger. --color-danger is
  // tuned as a border/icon accent and measured only 3.89:1 as text on the dark
  // raised card surface (3.13:1 on nordic's), so the label uses the dedicated
  // --color-danger-text token instead. Both surfaces are asserted because the
  // same button renders both on --color-surface (page background) and inside
  // cards/rails on --color-surface-raised.
  ["--color-danger-text", "--color-surface", "--color-surface"],
  ["--color-danger-text", "--color-surface-raised", "--color-surface-raised"],
  // WCAG 1.4.3: --color-warning is a border/icon accent; as text it clears AA
  // in dark/light but not in bauhaus (2.66:1) or sepia (2.86:1). Text uses the
  // dedicated --color-warning-text token, asserted on both surfaces.
  ["--color-warning-text", "--color-surface", "--color-surface"],
  ["--color-warning-text", "--color-surface-raised", "--color-surface-raised"],
];

/* ==========================================================================
 * tokens.css parsing
 * ========================================================================== */

interface CssBlock {
  /** `null` for a bare `:root {}` block, else the `data-theme` value. */
  theme: string | null;
  /**
   * `null` unless the block is a mode-qualified overlay
   * (`:root[data-theme="x"][data-theme-mode="light"]`, issue #2112).
   */
  mode: "dark" | "light" | null;
  body: string;
}

/**
 * Split `tokensCss` into its top-level `:root {...}` /
 * `:root[data-theme="id"] {...}` blocks.
 *
 * Comments are blanked of braces first: declaration values never contain a
 * literal `{`/`}`, but the file's doc comments occasionally do, and a naive
 * non-greedy match would stop at the first one. (Same approach as the sibling
 * scanner in `design-tokens.test.ts`; duplicated rather than shared so each
 * test file stays self-contained, matching this suite's existing style.)
 */
function collectCssBlocks(tokensCss: string): CssBlock[] {
  const withoutComments = tokensCss.replace(/\/\*[\s\S]*?\*\//g, (comment) =>
    comment.replace(/[{}]/g, " ")
  );

  const blocks: CssBlock[] = [];
  const selectorPattern =
    /:root(?:\[data-theme="([a-zA-Z0-9_-]+)"\])?(?:\[data-theme-mode="(dark|light)"\])?\s*\{/g;
  let match: RegExpExecArray | null;
  while ((match = selectorPattern.exec(withoutComments)) !== null) {
    const bodyStart = selectorPattern.lastIndex;
    let depth = 1;
    let i = bodyStart;
    while (i < withoutComments.length && depth > 0) {
      if (withoutComments[i] === "{") depth++;
      else if (withoutComments[i] === "}") depth--;
      i++;
    }
    blocks.push({
      theme: match[1] ?? null,
      mode: (match[2] as "dark" | "light" | undefined) ?? null,
      body: withoutComments.slice(bodyStart, i - 1),
    });
    selectorPattern.lastIndex = i;
  }
  return blocks;
}

/** `--name: value` declarations of a block body, in source order. */
function collectDeclarations(body: string): Array<[string, string]> {
  const out: Array<[string, string]> = [];
  const pattern = /(--[a-zA-Z0-9-]+)\s*:\s*([^;]+);/g;
  let match: RegExpExecArray | null;
  while ((match = pattern.exec(body)) !== null) {
    out.push([match[1], match[2].trim()]);
  }
  return out;
}

/**
 * Build one `{token -> raw value}` map per theme, mirroring the browser
 * cascade: the bare `:root` blocks (primitive pool + `dark` semantics +
 * theme-independent tokens) form the base, and each
 * `:root[data-theme="id"]` block overlays it. So `nordic`'s map still sees
 * every `--palette-*` primitive, and `dark`'s map is simply the base itself.
 */
function buildThemeMaps(tokensCss: string): Record<ThemeId, Map<string, string>> {
  const blocks = collectCssBlocks(tokensCss);

  const base = new Map<string, string>();
  for (const block of blocks) {
    if (block.theme !== null || block.mode !== null) continue;
    for (const [name, value] of collectDeclarations(block.body)) base.set(name, value);
  }

  const maps = {} as Record<ThemeId, Map<string, string>>;
  for (const themeId of THEME_IDS) {
    const map = new Map(base);
    if (themeId !== "dark") {
      const block = blocks.find((b) => b.theme === themeId);
      if (!block) throw new Error(`tokens.css has no :root[data-theme="${themeId}"] block`);
      for (const [name, value] of collectDeclarations(block.body)) map.set(name, value);
    }
    maps[themeId] = map;
  }
  return maps;
}

/* ==========================================================================
 * var() chain resolution + color parsing
 * ========================================================================== */

interface Rgba {
  r: number;
  g: number;
  b: number;
  a: number;
}

const VAR_REFERENCE = /^var\(\s*(--[a-zA-Z0-9-]+)\s*\)$/;

/**
 * Follow a var() reference chain (e.g. `--color-badge-danger-bg` ->
 * `--palette-bauhaus-terracotta-100` -> `#f4eceb`) until a literal
 * value is reached. Throws on an unknown token or a reference cycle rather
 * than returning a silent fallback — either would be a real bug in
 * `tokens.css`, and a silent fallback is exactly what the sibling
 * `design-tokens.test.ts` exists to prevent.
 */
function resolveRawValue(map: Map<string, string>, token: string): string {
  const seen = new Set<string>();
  let current = token;
  for (;;) {
    if (seen.has(current)) {
      throw new Error(`var() reference cycle at ${current} (chain: ${[...seen].join(" -> ")})`);
    }
    seen.add(current);
    const value = map.get(current);
    if (value === undefined) throw new Error(`token ${current} is not defined in tokens.css`);
    const reference = VAR_REFERENCE.exec(value);
    if (!reference) return value;
    current = reference[1];
  }
}

/** Parse `#rgb`, `#rrggbb`, `rgb(r, g, b)` or `rgba(r, g, b, a)`. */
function parseColor(value: string): Rgba {
  const hex = /^#([0-9a-fA-F]{3}|[0-9a-fA-F]{6})$/.exec(value.trim());
  if (hex) {
    const digits =
      hex[1].length === 3
        ? hex[1]
            .split("")
            .map((c) => c + c)
            .join("")
        : hex[1];
    return {
      r: parseInt(digits.slice(0, 2), 16),
      g: parseInt(digits.slice(2, 4), 16),
      b: parseInt(digits.slice(4, 6), 16),
      a: 1,
    };
  }

  const functional = /^rgba?\(([^)]+)\)$/.exec(value.trim());
  if (functional) {
    const parts = functional[1].split(",").map((p) => Number(p.trim()));
    if (parts.length >= 3 && parts.every((n) => Number.isFinite(n))) {
      return { r: parts[0], g: parts[1], b: parts[2], a: parts.length > 3 ? parts[3] : 1 };
    }
  }

  throw new Error(`cannot parse color value: ${value}`);
}

/**
 * Source-over composite of a translucent `top` onto an opaque `bottom` —
 * what the browser actually paints, and therefore what the eye actually
 * sees. Both the dark base theme and `nordic` build their badge fills from
 * `rgba(..., 0.2)` primitives over the page surface.
 */
function compositeOver(top: Rgba, bottom: Rgba): Rgba {
  return {
    r: top.r * top.a + bottom.r * (1 - top.a),
    g: top.g * top.a + bottom.g * (1 - top.a),
    b: top.b * top.a + bottom.b * (1 - top.a),
    a: 1,
  };
}

/**
 * Fully resolve `token` for `themeId` into the opaque color a browser paints:
 * walk the `var()` chain, then, if the result is translucent, composite it
 * over `backdrop` (the theme's own already-resolved `--color-surface`).
 */
function resolveRenderedColor(map: Map<string, string>, token: string, backdrop: Rgba): Rgba {
  const color = parseColor(resolveRawValue(map, token));
  return color.a >= 1 ? color : compositeOver(color, backdrop);
}

/** A theme's `--color-surface`, which must itself be opaque (it is the page). */
function resolveSurface(map: Map<string, string>): Rgba {
  return resolveBackdrop(map, "--color-surface");
}

/**
 * Resolve any token to use as a compositing backdrop — must itself be
 * opaque, since a translucent backdrop would need a backdrop of its own.
 * Generalizes `resolveSurface` (Task 10, contrast remediation) so
 * nav-chrome pairs can composite over `--color-nav-bg` instead of the page
 * `--color-surface`.
 */
function resolveBackdrop(map: Map<string, string>, token: string): Rgba {
  const color = parseColor(resolveRawValue(map, token));
  if (color.a < 1)
    throw new Error(`${token} must be an opaque color to use as a compositing backdrop`);
  return color;
}

/* ==========================================================================
 * WCAG 2.1 math (https://www.w3.org/TR/WCAG21/#dfn-relative-luminance)
 * ========================================================================== */

/** sRGB 8-bit channel -> linear-light value. */
function linearize(channel8Bit: number): number {
  const c = channel8Bit / 255;
  return c <= 0.03928 ? c / 12.92 : Math.pow((c + 0.055) / 1.055, 2.4);
}

/** WCAG relative luminance of an opaque color. */
function relativeLuminance({ r, g, b }: Rgba): number {
  return 0.2126 * linearize(r) + 0.7152 * linearize(g) + 0.0722 * linearize(b);
}

/** WCAG contrast ratio, 1:1 .. 21:1. Argument order does not matter. */
function contrastRatio(a: Rgba, b: Rgba): number {
  const [lighter, darker] = [relativeLuminance(a), relativeLuminance(b)].sort((x, y) => y - x);
  return (lighter + 0.05) / (darker + 0.05);
}

/**
 * Pairs that do NOT clear AA today, recorded with their exact measured ratio
 * instead of being silently excluded — this suite's established ratchet
 * philosophy (see `ui-ratchet.test.ts`): measure reality, pin it, make any
 * movement in either direction fail loudly.
 *
 * A recorded entry is a known defect, not a blessing. `themeContrastFloor`
 * below asserts the exact value, so the pair cannot quietly get worse, and
 * `known shortfalls are still shortfalls` asserts it is still below AA, so a
 * fixed pair fails until its entry is deleted here.
 */
const KNOWN_AA_SHORTFALLS: Record<string, { ratio: number; note: string }> = {
  // 2026-08-21 fix: `dark`'s --color-primary now points at indigo-600 (was
  // indigo-500), the same darkening `light` already used for this exact
  // reason. white-on-indigo-600 measures 6.29:1 — the "dark|on-primary|
  // primary" entry that used to live here is gone; see tokens.css's own
  // comment at --color-primary (dark block) for the fix's history.
};

/* ==========================================================================
 * Tests
 * ========================================================================== */

const themeMaps = buildThemeMaps(readFileSync(TOKENS_FILE, "utf-8"));

/**
 * Measured ratio for one token pair in one theme, rounded to 2 decimals.
 * `backdropToken` defaults to `--color-surface` (correct for every
 * page-level pair); pass an override for chrome that lives on a different,
 * non-`--color-surface`-tracking background (Task 10).
 */
function measure(
  themeId: ThemeId,
  fgToken: string,
  bgToken: string,
  backdropToken?: string
): number {
  const map = themeMaps[themeId];
  const backdrop = resolveBackdrop(map, backdropToken ?? "--color-surface");
  const bg = resolveRenderedColor(map, bgToken, backdrop);
  const fg = resolveRenderedColor(map, fgToken, bg);
  return Math.round(contrastRatio(fg, bg) * 100) / 100;
}

/**
 * First declaration block of the given selector in a CSS-module source.
 *
 * Shared by the call-site ratchets below (#1280's primary-as-text sites and
 * #1379's review-row title): each reads the component's REAL module CSS, so a
 * rule that stops declaring the token fails here instead of only at runtime.
 */
function rulesFor(css: string, selector: string): string {
  const match = new RegExp(`${selector.replace(/\./g, "\\.")}\\s*\\{([^}]*)\\}`).exec(css);
  if (match === null) throw new Error(`no rule for ${selector}`);
  return match[1];
}

describe("WCAG AA contrast per theme (theming phase 3, Task 3, #568)", () => {
  it("resolves a var() chain down to the literal primitive value", () => {
    // Sanity check on the resolver itself: a 3-link chain, an alpha
    // composite, and the theme cascade (nordic inherits --palette-white from
    // the bare :root primitive block it never redeclares).
    expect(resolveRawValue(themeMaps.bauhaus, "--color-badge-danger-bg")).toBe("#f4eceb");
    expect(resolveRawValue(themeMaps.nordic, "--color-on-primary")).toBe("#ffffff");
    expect(resolveRawValue(themeMaps.nordic, "--color-badge-success-bg")).toBe(
      "rgba(163, 190, 140, 0.2)"
    );
    // 20% #A3BE8C (163, 190, 140) over the #1B2430 (27, 36, 48) surface:
    // 0.2*163 + 0.8*27 = 54.2 / 0.2*190 + 0.8*36 = 66.8 / 0.2*140 + 0.8*48 = 66.4
    expect(
      resolveRenderedColor(
        themeMaps.nordic,
        "--color-badge-success-bg",
        resolveSurface(themeMaps.nordic)
      )
    ).toEqual({ r: 54.2, g: 66.8, b: 66.4, a: 1 });
  });

  it("computes the WCAG reference ratios (black/white = 21:1, identical colors = 1:1)", () => {
    const black = { r: 0, g: 0, b: 0, a: 1 };
    const white = { r: 255, g: 255, b: 255, a: 1 };
    expect(contrastRatio(black, white)).toBeCloseTo(21, 5);
    expect(contrastRatio(white, black)).toBeCloseTo(21, 5);
    expect(contrastRatio(black, black)).toBeCloseTo(1, 5);
    // Independent spot check against a published value: #767676 on white is
    // the canonical "just passes AA" gray (4.54:1).
    expect(contrastRatio({ r: 118, g: 118, b: 118, a: 1 }, white)).toBeCloseTo(4.54, 2);
  });

  describe.each(THEME_IDS)("theme '%s'", (themeId) => {
    it.each(CONTRAST_PAIRS)(
      "%s on %s meets its contrast floor",
      (fgToken, bgToken, backdropToken) => {
        const ratio = measure(themeId, fgToken, bgToken, backdropToken);
        const known = KNOWN_AA_SHORTFALLS[`${themeId}|${fgToken}|${bgToken}`];

        if (known) {
          expect(
            ratio,
            `theme '${themeId}': ${fgToken} on ${bgToken} is a recorded AA shortfall pinned at ${known.ratio}:1 (${known.note}) but now measures ${ratio}:1 — if this improved, delete the KNOWN_AA_SHORTFALLS entry; if it got worse, fix the palette`
          ).toBe(known.ratio);
          return;
        }

        expect(
          ratio,
          `theme '${themeId}': ${fgToken} on ${bgToken} measures ${ratio}:1, below the WCAG AA minimum of ${AA_MIN_RATIO}:1`
        ).toBeGreaterThanOrEqual(AA_MIN_RATIO);
      }
    );
  });

  it("every recorded shortfall is still an actual shortfall", () => {
    for (const [key, known] of Object.entries(KNOWN_AA_SHORTFALLS)) {
      const [themeId, fgToken, bgToken] = key.split("|") as [ThemeId, string, string];
      expect(
        measure(themeId, fgToken, bgToken),
        `${key} is recorded as a known AA shortfall but now clears ${AA_MIN_RATIO}:1 — delete its KNOWN_AA_SHORTFALLS entry so the pair is held to the full AA bar again`
      ).toBeLessThan(AA_MIN_RATIO);
      expect(known.note.length).toBeGreaterThan(0);
    }
  });

  // Opt-in reporting aid, not an assertion — prints the full measured matrix
  // so a palette change can be reviewed quantitatively, not just pass/fail.
  it("prints the full ratio matrix when CONTRAST_TABLE=1", () => {
    // Reached through `globalThis` rather than the bare `process` global:
    // this package's tsconfig deliberately ships no `@types/node`, so the
    // bare identifier would be an unresolved name here.
    const env = (globalThis as { process?: { env?: Record<string, string | undefined> } }).process
      ?.env;
    if (!env?.CONTRAST_TABLE) return;
    const rows = THEME_IDS.flatMap((themeId) =>
      CONTRAST_PAIRS.map(([fg, bg, backdrop]) => ({
        theme: themeId,
        pair: `${fg} / ${bg}`,
        ratio: measure(themeId, fg, bg, backdrop),
        pass: measure(themeId, fg, bg, backdrop) >= AA_MIN_RATIO,
      }))
    );
    console.table(rows);
    expect(rows).toHaveLength(THEME_IDS.length * CONTRAST_PAIRS.length);
  });
});

/* ==========================================================================
 * A11Y-004 / WCAG 2.1 SC 1.4.11 — keyboard focus-ring non-text contrast.
 *
 * `global.css` paints the focus ring as `outline: 2px solid var(--color-focus)`.
 * SC 1.4.11 requires that indicator to clear 3:1 against the adjacent
 * background. axe does not check this, so the 4.5:1 text-pair suite above can
 * be fully green while this is broken — hence a dedicated non-text floor.
 * Both backdrops are asserted: the ring is drawn on the page surface and
 * inside cards/rails on `--color-surface-raised`.
 * ========================================================================== */
describe("focus-ring non-text contrast (WCAG 2.1 SC 1.4.11, A11Y-004)", () => {
  it.each(THEME_IDS)("theme '%s': --color-focus clears 3:1 on every focus backdrop", (themeId) => {
    const onSurface = measure(themeId, "--color-focus", "--color-surface");
    expect(
      onSurface,
      `theme '${themeId}': --color-focus on --color-surface measures ${onSurface}:1, below the SC 1.4.11 non-text minimum of ${NON_TEXT_MIN_RATIO}:1`
    ).toBeGreaterThanOrEqual(NON_TEXT_MIN_RATIO);

    const onRaised = measure(themeId, "--color-focus", "--color-surface-raised");
    expect(
      onRaised,
      `theme '${themeId}': --color-focus on --color-surface-raised measures ${onRaised}:1, below the SC 1.4.11 non-text minimum of ${NON_TEXT_MIN_RATIO}:1`
    ).toBeGreaterThanOrEqual(NON_TEXT_MIN_RATIO);
  });
});

/* ==========================================================================
 * #1280 — primary-as-text readability ratchet
 *
 * The token half of the fix lives in `CONTRAST_PAIRS` above; this suite is
 * the *regression* half: it pins the two call sites the issue named
 * (dashboard KPI numbers, /audit's "Modify" action) to the readable token, so
 * a later edit cannot silently put `--color-primary` back as text and
 * reintroduce the 2.76:1 / 2.82:1 shortfall.
 * ========================================================================== */
describe("primary-as-text readability ratchet (#1280)", () => {
  it("keeps --color-primary-text at or above the AA floor in every theme", () => {
    for (const themeId of THEME_IDS) {
      const ratio = measure(themeId, "--color-primary-text", "--color-surface");
      expect(
        ratio,
        `theme '${themeId}': --color-primary-text on --color-surface measures ${ratio}:1`
      ).toBeGreaterThanOrEqual(AA_MIN_RATIO);
    }
  });

  it("every theme declares a resolvable --color-primary-text", () => {
    for (const themeId of THEME_IDS) {
      expect(
        () => parseColor(resolveRawValue(themeMaps[themeId], "--color-primary-text")),
        `theme '${themeId}' declares no resolvable --color-primary-text`
      ).not.toThrow();
    }
  });

  it("paints the dashboard KPI numbers with the readable primary token", () => {
    const css = readFileSync(
      join(resolve(__dirname, ".."), "components", "DashboardViews", "WorkspaceCard.module.css"),
      "utf-8"
    );
    const rule = rulesFor(css, ".statValue");
    expect(rule).toMatch(/color:\s*var\(--color-primary-text\)/);
    expect(rule).not.toMatch(/color:\s*var\(--color-primary\)\s*;/);
  });

  it("paints the /audit Modify action with the readable primary token", () => {
    const css = readFileSync(
      join(resolve(__dirname, ".."), "components", "Audit", "audit-dashboard.module.css"),
      "utf-8"
    );
    const rule = rulesFor(css, ".modifyButton");
    expect(rule).toMatch(/color:\s*var\(--color-primary-text\)/);
    expect(rule).not.toMatch(/color:\s*var\(--color-primary\)\s*;/);
  });
});

/* ==========================================================================
 * #1258 — danger-as-text readability ratchet
 *
 * The token half of the fix lives in `CONTRAST_PAIRS` above; this suite is the
 * *regression* half, mirroring the #1280 primary-as-text ratchet: it pins the
 * outline `.btn-danger` rule to the readable token so a later edit cannot put
 * `--color-danger` back as the label colour and silently reintroduce the
 * 3.89:1 (dark) / 3.13:1 (nordic) shortfall.
 * ========================================================================== */
describe("danger-as-text readability ratchet (#1258)", () => {
  const globalCss = readFileSync(join(resolve(__dirname, ".."), "styles", "global.css"), "utf-8");

  it("paints the .btn-danger outline label with the readable danger token", () => {
    const rule = rulesFor(globalCss, ".btn-danger");
    expect(rule).toMatch(/color:\s*var\(--color-danger-text\)/);
    // `--color-danger` may still drive the BORDER (SC 1.4.11, 3:1) — it must
    // simply not be the label colour. The `(?:^|;)` anchor is load-bearing:
    // a bare /color: var(--color-danger);/ also matches inside
    // `border-color: var(--color-danger);`, which is exactly the declaration
    // that must stay.
    expect(rule).not.toMatch(/(?:^|;)\s*color:\s*var\(--color-danger\)\s*;/);
  });

  it("keeps --color-danger-text at or above the AA floor in every theme", () => {
    for (const themeId of THEME_IDS) {
      for (const backdrop of ["--color-surface", "--color-surface-raised"]) {
        const ratio = measure(themeId, "--color-danger-text", backdrop, backdrop);
        expect(
          ratio,
          `theme '${themeId}': --color-danger-text on ${backdrop} measures ${ratio}:1`
        ).toBeGreaterThanOrEqual(AA_MIN_RATIO);
      }
    }
  });

  it("every theme declares a resolvable --color-danger-text", () => {
    for (const themeId of THEME_IDS) {
      expect(
        () => parseColor(resolveRawValue(themeMaps[themeId], "--color-danger-text")),
        `theme '${themeId}' declares no resolvable --color-danger-text`
      ).not.toThrow();
    }
  });
});

/* ==========================================================================
 * #1379 — review-row title readability ratchet
 *
 * The row is a `<button>`, and form controls do NOT inherit `color` from
 * `body` (the UA stylesheet gives them `color: buttontext`). Before the fix,
 * neither `.reviewItem` (the button) nor `.reviewItemTitle` (the `<div>`
 * inside it) declared a colour, so the title inherited the UA default
 * `rgb(0, 0, 0)` while every other text node on /reviews inherited
 * `--color-text` from `body`. On the review row's card background that is
 * 1.18:1 in `dark` and 1.34:1 in `nordic` — far below AA.
 *
 * `.reviewItem` gained a `color: var(--color-text)` declaration in a later
 * refactor, which masks the bug by accident: the title still declares no
 * colour of its own, so any future change to the button's class list (exactly
 * what happened here) silently drops the title back to UA black. This block
 * pins the declaration on the title itself and holds the resulting colour to
 * AA on BOTH row backgrounds (selected/unselected), for every theme.
 * ========================================================================== */
describe("review-row title readability ratchet (#1379)", () => {
  const css = readFileSync(
    join(resolve(__dirname, ".."), "components", "Reviews", "ReviewsView.module.css"),
    "utf-8"
  );

  /** The colour token a rule references, or a loud failure. */
  function colorTokenOf(selector: string): string {
    const rule = rulesFor(css, selector);
    const match = /color:\s*var\((--[a-zA-Z0-9-]+)\)/.exec(rule);
    if (match === null) {
      throw new Error(
        `${selector} declares no colour token — a missing declaration falls back to the UA ` +
          `button colour (rgb(0,0,0)) and re-opens #1379`
      );
    }
    return match[1];
  }

  /** The background token a rule references, or a loud failure. */
  function backgroundTokenOf(selector: string): string {
    const rule = rulesFor(css, selector);
    const match = /background:\s*var\((--[a-zA-Z0-9-]+)\)/.exec(rule);
    if (match === null) throw new Error(`${selector} declares no background token`);
    return match[1];
  }

  it("reproduces the defect: an undeclared title colour is UA black and fails AA in dark/nordic", () => {
    // Exactly the ratio the issue reports for /reviews (1.18:1). Pinned so
    // the reproduction stays executable, not just prose in a comment: if a
    // palette change makes UA black readable on the dark surface, the
    // rationale below the assertion needs revisiting.
    expect(measure("dark", "--palette-black", "--color-surface")).toBe(1.18);
    for (const themeId of ["dark", "nordic"] as const) {
      expect(
        measure(themeId, "--palette-black", "--color-surface"),
        `theme '${themeId}': UA black on --color-surface is AA-safe, so the #1379 ` +
          `guard logic (why the title must declare its own colour) is stale`
      ).toBeLessThan(AA_MIN_RATIO);
    }
  });

  it("paints the review-row title with the theme text token", () => {
    expect(colorTokenOf(".reviewItemTitle")).toBe("--color-text");
  });

  it("keeps the review-row title at or above the AA floor on both row backgrounds", () => {
    const fgToken = colorTokenOf(".reviewItemTitle");
    // The two backgrounds the row itself paints: unselected = page surface,
    // selected = the translucent accent tint composited over that surface.
    // Read from the module instead of hardcoding the token names, so the
    // measured pair cannot drift away from what renders.
    const backgrounds = [
      backgroundTokenOf(".reviewItemUnselected"),
      backgroundTokenOf(".reviewItemSelected"),
    ];
    for (const themeId of THEME_IDS) {
      for (const bgToken of backgrounds) {
        const ratio = measure(themeId, fgToken, bgToken);
        expect(
          ratio,
          `theme '${themeId}': ${fgToken} on ${bgToken} measures ${ratio}:1, below the ` +
            `WCAG AA minimum of ${AA_MIN_RATIO}:1 (review-row title, #1379)`
        ).toBeGreaterThanOrEqual(AA_MIN_RATIO);
      }
    }
  });
});

/* ==========================================================================
 * DB-palette light-mode counterparts (theme presets, Task 8)
 *
 * bauhaus/nordic/sepia ship as dark-oriented palettes today; their light
 * modes exist ONLY as ThemePalette seed data (backend/admin_ops/
 * theme_seed_data.py), authored from the same primitives as `default`'s
 * existing dark/light pair. This fixture mirrors that seed data — both are
 * generated from one source (see the seed-data module's docstring) — and
 * holds every new palette/mode combination to the same AA bar the CSS
 * themes above already enforce.
 * ========================================================================== */

// The authored light palettes live in the backend as the single source of
// truth (backend/admin_ops/fixtures/themePalettes.light.json) — the same
// file the DB seed loads, so what ships is byte-identical to what is
// contrast-checked here.
const LIGHT_PALETTES_FILE = join(
  resolve(__dirname, "../../.."),
  "backend/admin_ops/fixtures/themePalettes.light.json"
);

const LIGHT_TOKENS = JSON.parse(readFileSync(LIGHT_PALETTES_FILE, "utf-8")) as Record<
  string,
  Record<string, string>
>;

describe.each(["bauhaus", "nordic", "sepia"])("%s light mode contrast", (paletteKey) => {
  const tokens = LIGHT_TOKENS[paletteKey];

  it("fixture carries a complete token map", () => {
    expect(Object.keys(tokens).length).toBeGreaterThanOrEqual(71);
  });

  it("meets WCAG AA for text-on-surface", () => {
    expect(
      contrastRatio(parseColor(tokens["--color-text"]), parseColor(tokens["--color-surface"]))
    ).toBeGreaterThanOrEqual(AA_MIN_RATIO);
  });

  it("meets WCAG AA for primary-on-surface", () => {
    expect(
      contrastRatio(parseColor(tokens["--color-on-primary"]), parseColor(tokens["--color-primary"]))
    ).toBeGreaterThanOrEqual(AA_MIN_RATIO);
  });
});

/* ==========================================================================
 * A11Y-002 (S3.3 gate expansion) — call-site ratchets for the five live axe
 * color-contrast findings. The token-pair half already lives in CONTRAST_PAIRS
 * / the primary-text ratchet above; these pin the CALL SITES the gate named,
 * so a later edit cannot silently put a fill colour back as text.
 *
 * jsdom cannot measure rendered contrast; the measured-ratio assertions below
 * use the real tokens.css values (same resolver as the rest of this file),
 * which is the strongest check available without a browser paint.
 * ========================================================================== */
const COMPONENTS_DIR = join(resolve(__dirname, ".."), "components");

/** Regex-escape every metacharacter so attribute selectors (`[x="y"]`) match
 *  literally — the older `rulesFor` helper only escapes dots. */
function cssBlock(source: string, selector: string): string {
  const escaped = selector.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  const match = new RegExp(`(?:^|\\n)\\s*${escaped}\\s*\\{([^}]*)\\}`).exec(source);
  if (match === null) throw new Error(`no CSS rule for ${selector}`);
  return match[1];
}

describe("A11Y-002 /settings active tab contrast (axe #settings-tab-general)", () => {
  const css = readFileSync(
    join(COMPONENTS_DIR, "WorkspaceSettings", "WorkspaceSettings.module.css"),
    "utf-8"
  );
  const activeTab = cssBlock(css, '.tab[aria-selected="true"]');

  it("paints the active tab label with --color-on-primary, not --color-text", () => {
    expect(activeTab).toMatch(/color:\s*var\(--color-on-primary\)/);
    expect(activeTab).not.toMatch(/(?:^|;)\s*color:\s*var\(--color-text\)\s*;/);
  });

  it("--color-on-primary clears AA on the primary fill in every theme", () => {
    for (const themeId of THEME_IDS) {
      const ratio = measure(themeId, "--color-on-primary", "--color-primary");
      expect(
        ratio,
        `theme '${themeId}': --color-on-primary on --color-primary measures ${ratio}:1`
      ).toBeGreaterThanOrEqual(AA_MIN_RATIO);
    }
  });
});

describe("A11Y-002 /settings token link contrast (axe ._tokenLink_*)", () => {
  const source = readFileSync(
    join(COMPONENTS_DIR, "WorkspaceSettings", "McpConnectionSection.tsx"),
    "utf-8"
  );
  const linkStyle = /const linkStyle[\s\S]*?\n};/.exec(source)?.[0] ?? "";

  it("paints the personal-access-token link with --color-primary-text, not --color-primary", () => {
    expect(linkStyle).toMatch(/color:\s*"var\(--color-primary-text\)"/);
    expect(linkStyle).not.toMatch(/color:\s*"var\(--color-primary\)"/);
  });

  it("--color-primary-text clears AA on the page surface in every theme", () => {
    for (const themeId of THEME_IDS) {
      const ratio = measure(themeId, "--color-primary-text", "--color-surface");
      expect(
        ratio,
        `theme '${themeId}': --color-primary-text on --color-surface measures ${ratio}:1`
      ).toBeGreaterThanOrEqual(AA_MIN_RATIO);
    }
  });
});

describe("A11Y-002 /workflows entity count contrast (axe .entityItemActive > .entityItemCount)", () => {
  const css = readFileSync(
    join(COMPONENTS_DIR, "WorkflowEditor", "WorkflowEditor.module.css"),
    "utf-8"
  );
  const count = cssBlock(css, ".entityItemCount");

  it("paints the count with --color-text, not --color-text-muted", () => {
    expect(count).toMatch(/color:\s*var\(--color-text\)/);
    expect(count).not.toMatch(/(?:^|;)\s*color:\s*var\(--color-text-muted\)\s*;/);
  });

  it("clears AA on the active-item fill over the panel surface in every theme", () => {
    for (const themeId of THEME_IDS) {
      const ratio = measure(
        themeId,
        "--color-text",
        "--color-card-active-bg",
        "--color-surface-raised"
      );
      expect(
        ratio,
        `theme '${themeId}': --color-text on --color-card-active-bg over ` +
          `--color-surface-raised measures ${ratio}:1`
      ).toBeGreaterThanOrEqual(AA_MIN_RATIO);
    }
  });
});

/* ==========================================================================
 * Issue #2112 — the light-mode cascade of the TEXT-VARIANT semantics.
 *
 * The three readable-text tokens (`--color-primary-text` #1280,
 * `--color-danger-text` #1258, `--color-warning-text`) and the glass pair
 * (`--glass-bg` / `--glass-border`) are NOT part of the DB palette vocabulary
 * (`admin_ops/models.py::CANONICAL_COLOR_TOKEN_KEYS` — the last three postdate
 * it, the glass pair is deliberately outside the `--color-*` set), so a named
 * palette's light mode resolves them from its CSS block — which for `nordic`
 * is the DARK block. That is exactly the 1.85:1 `.btn-danger` label and the
 * 1.43:1 workflow state node the issue reports.
 *
 * These assertions resolve what a browser resolves:
 *   bare :root primitives
 *   -> :root[data-theme="<palette>"]          (the dark-authored block)
 *   -> :root[data-theme="<palette>"][data-theme-mode="light"]  (the overlay)
 *   -> ThemeContext.applyPalette's inline props from the DB light palette
 * and hold both the page surface and the raised card surface to AA (the
 * `.btn-danger`/`.btn-ghost` labels render on both).
 * ========================================================================== */

/** `tokensCss` is read once and shared by the resolvers above. */
const tokensCssSource = readFileSync(TOKENS_FILE, "utf-8");

/**
 * The effective `{token -> value}` map of a named palette rendered in LIGHT
 * mode — the stylesheet cascade above, with the DB palette applied last
 * (inline custom properties beat every stylesheet rule).
 */
function buildLightModeMap(paletteKey: string): Map<string, string> {
  const blocks = collectCssBlocks(tokensCssSource);
  const map = new Map<string, string>();

  const apply = (body: string): void => {
    for (const [name, value] of collectDeclarations(body)) map.set(name, value);
  };
  for (const block of blocks) if (block.theme === null && block.mode === null) apply(block.body);
  for (const block of blocks)
    if (block.theme === paletteKey && block.mode === null) apply(block.body);
  for (const block of blocks)
    if (block.theme === paletteKey && block.mode === "light") apply(block.body);
  for (const [name, value] of Object.entries(LIGHT_TOKENS[paletteKey])) map.set(name, value);
  return map;
}

describe.each(["bauhaus", "nordic", "sepia"])(
  "%s light mode: text-variant tokens clear AA (issue #2112)",
  (paletteKey) => {
    const map = buildLightModeMap(paletteKey);
    const backdrops = ["--color-surface", "--color-surface-raised"] as const;

    it.each(["--color-primary-text", "--color-danger-text", "--color-warning-text"])(
      "%s clears AA on both surfaces",
      (token) => {
        for (const backdropToken of backdrops) {
          const backdrop = resolveBackdrop(map, backdropToken);
          const fg = resolveRenderedColor(map, token, backdrop);
          const ratio = Math.round(contrastRatio(fg, backdrop) * 100) / 100;
          expect(
            ratio,
            `theme '${paletteKey}' in light mode: ${token} on ${backdropToken} measures ${ratio}:1 — a dark-authored value is leaking into the light mode (issue #2112)`
          ).toBeGreaterThanOrEqual(AA_MIN_RATIO);
        }
      }
    );

    it("paints --color-text and --color-text-muted on the LIGHT glass surface", () => {
      // `.stateNode` in WorkflowEditor.module.css is `background: var(--glass-bg)`
      // with `color: var(--color-text)` / `--color-text-muted` children — the
      // node measured 3.63:1 / 1.43:1 before #2112.
      const surface = resolveBackdrop(map, "--color-surface");
      const glassRaw = parseColor(resolveRawValue(map, "--glass-bg"));
      const glass = glassRaw.a < 1 ? compositeOver(glassRaw, surface) : glassRaw;

      for (const token of ["--color-text", "--color-text-muted"]) {
        const fg = resolveRenderedColor(map, token, glass);
        const ratio = Math.round(contrastRatio(fg, glass) * 100) / 100;
        expect(
          ratio,
          `theme '${paletteKey}' in light mode: ${token} on --glass-bg over --color-surface measures ${ratio}:1 — --glass-bg still carries the dark-mode value (issue #2112)`
        ).toBeGreaterThanOrEqual(AA_MIN_RATIO);
      }
    });
  }
);

/* --------------------------------------------------------------------------
 * Issue #2112 — the workflow scope-notice link.
 *
 * `--color-primary` is a FILL token: as text on the notice's
 * `--color-badge-info-bg` tint it measured 2.18:1 in dark and 3.84:1 in
 * nordic's light mode. The call site must paint with the notice's own readable
 * pair (`--color-badge-info-text`, already AA-checked against
 * `--color-badge-info-bg` via CONTRAST_PAIRS above), for the label AND for the
 * non-text focus ring (SC 1.4.11, 3:1).
 * ------------------------------------------------------------------------ */
describe("issue #2112 /workflows scope-notice link contrast", () => {
  const css = readFileSync(
    join(COMPONENTS_DIR, "WorkflowEditor", "WorkflowEditor.module.css"),
    "utf-8"
  );

  it("paints the label and the focus ring with --color-badge-info-text", () => {
    const rule = cssBlock(css, ".scopeNoticeLink");
    expect(rule).toMatch(/color:\s*var\(--color-badge-info-text\)/);
    // `(?:^|;)` anchor: a bare /color: var(--color-primary);/ also matches
    // inside `border-color:` / `outline:`-adjacent declarations.
    expect(rule).not.toMatch(/(?:^|;)\s*color:\s*var\(--color-primary\)\s*;/);

    const ring = cssBlock(css, ".scopeNoticeLink:focus-visible");
    expect(ring).toMatch(/outline:\s*2px solid var\(--color-badge-info-text\)/);
    expect(ring).not.toMatch(/outline:\s*2px solid var\(--color-primary\)/);
  });

  it("clears AA (text) and 3:1 (ring) on the notice tint in every theme", () => {
    for (const themeId of THEME_IDS) {
      const textRatio = measure(
        themeId,
        "--color-badge-info-text",
        "--color-badge-info-bg",
        "--color-surface"
      );
      expect(
        textRatio,
        `theme '${themeId}': --color-badge-info-text on --color-badge-info-bg measures ${textRatio}:1`
      ).toBeGreaterThanOrEqual(AA_MIN_RATIO);
      // The ring is the same colour, so the text assertion is the stricter
      // one; kept explicit so a future split of the two declarations fails here.
      expect(textRatio).toBeGreaterThanOrEqual(NON_TEXT_MIN_RATIO);
    }
  });
});
