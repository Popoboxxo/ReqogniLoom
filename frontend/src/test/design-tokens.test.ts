/**
 * Token-existence test (Task 7.1, UI-Konzept-Vollrollout).
 *
 * Every `var(--token-name)` reference anywhere in `src/` must correspond to
 * a custom property actually defined in `styles/tokens.css`. This exact bug
 * class bit the codebase twice before: `--font-size-md` and
 * `--color-background` were referenced for a long time without ever being
 * defined, silently falling back to an inherited (or no) value instead of
 * failing loudly. This test catches that class of bug at CI time.
 *
 * Approach mirrors `src/test/ui-ratchet.test.ts`: a small recursive file
 * walker plus regex scanning, no external dependencies.
 */
import { readdirSync, readFileSync, statSync } from "node:fs";
import { join, relative, resolve } from "node:path";
import { describe, expect, it } from "vitest";

const SRC_DIR = resolve(__dirname, "..");
const TOKENS_FILE = join(SRC_DIR, "styles", "tokens.css");

/**
 * Recursively collect files under `dir` whose basename matches `extPattern`.
 */
function collectFiles(dir: string, extPattern: RegExp): string[] {
  const out: string[] = [];
  for (const entry of readdirSync(dir)) {
    const full = join(dir, entry);
    const stat = statSync(full);
    if (stat.isDirectory()) {
      out.push(...collectFiles(full, extPattern));
    } else if (extPattern.test(entry)) {
      out.push(full);
    }
  }
  return out;
}

/**
 * `.tsx`, `.ts`, `.css`, `.module.css` and `.scss` source files under `src/`,
 * excluding this test file itself — its own docstring/examples contain the
 * literal string `var(--token-name)`, which is documentation, not a real
 * token reference, and would otherwise show up as a false positive.
 */
function collectScannableFiles(dir: string): string[] {
  return collectFiles(dir, /\.tsx$|\.ts$|\.css$|\.scss$/).filter(
    (f) => resolve(f) !== resolve(__filename),
  );
}

/**
 * The `src/` walk plus the file contents, read ONCE per worker process.
 *
 * Three tests in this file each need "every scannable source file and its
 * text". Reading it three times cost ~5.3 s of the suite's wall clock and made
 * the file the slowest in the run; the walk is deterministic within a single
 * vitest worker, so caching it changes no assertion and removes two thirds of
 * the I/O. The cache is keyed per worker rather than global so parallel workers
 * do not share mutable state.
 */
let _sourceCache: { file: string; text: string }[] | null = null;
function readScannableSources(): { file: string; text: string }[] {
  if (_sourceCache === null) {
    _sourceCache = collectScannableFiles(SRC_DIR).map((file) => ({
      file,
      text: readFileSync(file, "utf-8"),
    }));
  }
  return _sourceCache;
}

/**
 * Wall-clock budget for a whole-`src/` scan.
 *
 * These are static source scans over the entire tree, not unit tests: they were
 * measured at 2.9-3.7 s against vitest's default 5 s `testTimeout`, which made
 * the file fail intermittently whenever the suite ran under load (several
 * agents hit exactly that flake). A source scan should not share a budget with
 * a pure function test, so it gets an explicit one. If a scan ever approaches
 * this, the real problem is the scan, not the budget.
 */
const SOURCE_SCAN_TIMEOUT_MS = 60_000;

/**
 * Parse `tokens.css` and return the set of every `--token-name` custom
 * property defined across ALL blocks (`:root`, `:root[data-theme="light"]`,
 * and any future theme/scope blocks) — the file uses a two-layer
 * `--palette-*` (primitives) / `--color-*` (semantics, per theme) system,
 * plus theme-independent blocks for spacing/typography/etc. A definition is
 * any line of the form `--name: value;` regardless of which block it lives
 * in, so no block-boundary parsing is needed.
 */
function collectDefinedTokens(tokensCss: string): Set<string> {
  const defined = new Set<string>();
  const definitionPattern = /^\s*(--[a-zA-Z0-9-]+)\s*:/gm;
  let match: RegExpExecArray | null;
  while ((match = definitionPattern.exec(tokensCss)) !== null) {
    defined.add(match[1]);
  }
  return defined;
}

/**
 * Collect `--name: value;` declarations found anywhere in `text` (i.e. not
 * restricted to `tokens.css`). CSS allows component-scoped custom
 * properties declared and consumed entirely within one stylesheet (e.g.
 * `.stateNode { --wf-accent: var(--color-primary); ... border-left: 4px
 * solid var(--wf-accent); }` in `WorkflowEditor.module.css`) — a distinct,
 * valid mechanism from the global design-token vocabulary in
 * `styles/tokens.css` and not the bug class this test targets. Declarations
 * are scoped per-file (see `collectDefinedTokens` usage below) so a local
 * variable in one file cannot mask a genuinely undefined global token
 * reference in another.
 */
function collectLocalDeclarations(text: string): Set<string> {
  return collectDefinedTokens(text);
}

interface TokenReference {
  name: string;
  file: string;
  line: number;
}

/**
 * Scan `text` for `var(--token-name)` and `var(--token-name, fallback)`
 * references, returning the token name (never the fallback) plus its
 * 1-based line number.
 */
function collectTokenReferences(text: string, file: string): TokenReference[] {
  const references: TokenReference[] = [];
  const referencePattern = /var\(\s*(--[a-zA-Z0-9-]+)\s*(?:,[^)]*)?\)/g;
  const lines = text.split("\n");
  lines.forEach((line, index) => {
    let match: RegExpExecArray | null;
    referencePattern.lastIndex = 0;
    while ((match = referencePattern.exec(line)) !== null) {
      references.push({ name: match[1], file, line: index + 1 });
    }
  });
  return references;
}

/**
 * Structural (non-themeable) custom properties consumed via `var(--name)`
 * in stylesheets but *set* dynamically per element through React inline
 * styles (`style={{ ['--name']: value }}`), not via a declaration in
 * tokens.css.
 *
 * These are not design tokens: they carry per-instance layout state
 * (e.g. tree depth for connector-line geometry), vary per row/node rather
 * than globally, and are meaningless as a themable global default. Adding
 * them to tokens.css would create a fake token entry just to silence this
 * test — hence this explicit, documented allow-list instead.
 *
 * When adding a name here:
 *  1. Confirm the property is set inline per element (search for the name
 *     inside a `style={{ ... }}` block) and is purely structural.
 *  2. Reference the defining component below so the exemption is auditable.
 */
const STRUCTURAL_INLINE_STYLE_TOKENS: ReadonlyMap<string, string> = new Map([
  [
    "--tree-depth",
    "WorkspaceTree/workspace-tree.tsx sets it per row <li> from the node depth; workspace-tree.module.css uses it to offset connector lines (var(--tree-depth, 0)).",
  ],
  [
    "--wf-inspector-width",
    "WorkflowEditor/InspectorPanel.tsx sets it inline on the inspector <aside> from the user's persisted/resized panel width (issue #2121); WorkflowEditor.module.css consumes it (var(--wf-inspector-width, 320px)) so the phone layout can clamp the panel to the viewport without !important against an inline width.",
  ],
]);

describe("design token existence (Task 7.1)", () => {
  it(
    "every var(--token) reference in src/ resolves to a token defined in styles/tokens.css",
    () => {
      const tokensCss = readFileSync(TOKENS_FILE, "utf-8");
      const definedTokens = collectDefinedTokens(tokensCss);
      expect(definedTokens.size).toBeGreaterThan(0);

      const undefinedReferences: TokenReference[] = [];

      for (const { file, text } of readScannableSources()) {
        const localDeclarations = collectLocalDeclarations(text);
        const references = collectTokenReferences(text, file);
        for (const ref of references) {
          if (!definedTokens.has(ref.name) && !localDeclarations.has(ref.name)) {
            undefinedReferences.push(ref);
          }
        }
      }

      // Structural inline-style tokens are exempt only when they are NOT also
      // accidentally defined in tokens.css — if someone adds a definition there,
      // the global one wins and the exemption must be re-evaluated.
      const exempt = [...STRUCTURAL_INLINE_STYLE_TOKENS.keys()].filter(
        (name) => !definedTokens.has(name),
      );
      const filteredReferences = undefinedReferences.filter(
        (ref) => !exempt.includes(ref.name),
      );

      if (filteredReferences.length > 0) {
        const details = filteredReferences
          .map((ref) => `  ${relative(SRC_DIR, ref.file)}:${ref.line} -> ${ref.name}`)
          .join("\n");
        throw new Error(
          `Found ${filteredReferences.length} reference(s) to token(s) not defined in styles/tokens.css:\n${details}`,
        );
      }

      expect(filteredReferences).toEqual([]);
    },
    SOURCE_SCAN_TIMEOUT_MS,
  );

  it(
    "every structural inline-style exemption still points at an actually-referenced token",
    () => {
      // Guards against stale exemptions: if the consuming stylesheet is ever
      // refactored away, the allow-list entry should be removed too, not left
      // behind as dead documentation.
      const referencedNames = new Set<string>();
      for (const { file, text } of readScannableSources()) {
        for (const ref of collectTokenReferences(text, file)) {
          referencedNames.add(ref.name);
        }
      }

      for (const [name] of STRUCTURAL_INLINE_STYLE_TOKENS) {
        expect(
          referencedNames.has(name),
          `stale exemption: '${name}' is listed in STRUCTURAL_INLINE_STYLE_TOKENS but no longer referenced anywhere in src/`,
        ).toBe(true);
      }
    },
    SOURCE_SCAN_TIMEOUT_MS,
  );
});

/**
 * Shared button system (issue #954). The admin dialogs used to hand-roll their
 * own button geometry inline, which produced nine distinct button heights
 * (20-54px) and two radii (6px vs 12px) inside the same button family. The
 * convergence point is the canonical `.btn-*` contract in `global.css`: every
 * variant takes its height and radius from the shared button metric tokens,
 * and no variant re-declares its own geometry (that is exactly how the
 * primary/secondary radius drift crept in before).
 */
describe("shared button system tokens (#954)", () => {
  const tokensCss = readFileSync(TOKENS_FILE, "utf-8");
  const globalCss = readFileSync(join(SRC_DIR, "styles", "global.css"), "utf-8");

  const BUTTON_METRIC_TOKENS = [
    "--btn-h-xs",
    "--btn-h-sm",
    "--btn-h-md",
    "--btn-h-lg",
    "--radius-btn",
  ];

  /**
   * The shared base rule that carries the height/radius for every variant.
   * Matched once and stripped before the per-variant scan below, because the
   * `.btn-ghost` line inside this selector list would otherwise be picked up
   * as a standalone rule.
   */
  const BASE_RULE =
    /\.btn-primary,\s*\.btn-secondary,\s*\.btn-danger,\s*\.btn-ghost\s*\{[^}]*\}/g;

  it("defines the button metric token scale", () => {
    const defined = collectDefinedTokens(tokensCss);
    const missing = BUTTON_METRIC_TOKENS.filter((name) => !defined.has(name));
    expect(
      missing,
      `styles/tokens.css is missing button metric token(s): ${missing.join(", ")}`,
    ).toEqual([]);
  });

  it("defines the icon-button height token --btn-h-xs as 24px", () => {
    // ENT-C6 = B: the 24px icon-button target (WCAG 2.2 SC 2.5.8) joins the
    // button height scale instead of being a separate `--target-min` alias.
    expect(tokensCss).toMatch(/^\s*--btn-h-xs\s*:\s*24px\s*;/m);
  });

  it("routes .btn-tab through the shared height and radius tokens", () => {
    const rule = /^\.btn-tab\s*\{([^}]*)\}/m.exec(globalCss);
    expect(rule, "expected a `.btn-tab { ... }` rule in styles/global.css").not.toBeNull();
    expect(rule![1]).toContain("min-height: var(--btn-h-sm)");

    const first = /^\.btn-tab:first-child\s*\{([^}]*)\}/m.exec(globalCss);
    const last = /^\.btn-tab:last-child\s*\{([^}]*)\}/m.exec(globalCss);
    expect(first, "expected a `.btn-tab:first-child { ... }` rule").not.toBeNull();
    expect(last, "expected a `.btn-tab:last-child { ... }` rule").not.toBeNull();
    expect(first![1]).toContain("var(--radius-btn)");
    expect(last![1]).toContain("var(--radius-btn)");

    // No `.btn-tab` rule may fall back to the 12px `--radius-md` again.
    expect(globalCss).not.toMatch(/^\.btn-tab[^{]*\{[^}]*--radius-md/m);
  });

  it("routes the base .btn-* rule through the shared metric tokens", () => {
    const base = new RegExp(BASE_RULE.source).exec(globalCss);
    expect(
      base,
      "expected the base `.btn-primary, .btn-secondary, .btn-danger, .btn-ghost` rule in styles/global.css",
    ).not.toBeNull();

    const body = /^[^{]*\{([^}]*)\}$/.exec(base![0])![1];
    expect(body).toContain("min-height: var(--btn-h-md)");
    expect(body).toContain("border-radius: var(--radius-btn)");
  });

  it.each(["btn-primary", "btn-secondary", "btn-danger", "btn-ghost"])(
    "the standalone .%s variant does not re-declare its own geometry",
    (variant) => {
      const withoutBase = globalCss.replace(new RegExp(BASE_RULE.source, "g"), "");
      const rule = new RegExp(`^\\.${variant}\\s*\\{([^}]*)\\}`, "m").exec(withoutBase);
      expect(rule, `expected a standalone .${variant} { ... } rule`).not.toBeNull();

      // Height/radius/padding come from the shared base rule and the button
      // metric tokens; a per-variant re-declaration is what let the nine
      // heights diverge in the first place.
      expect(rule![1]).not.toMatch(/border-radius|min-height|padding\s*:/);
    },
  );
});

/**
 * Per-theme key-set parity (multi-palette theming Phase 3, Task 2, issue
 * #568). The single generic scanner above only confirms every `var(--x)`
 * *reference* resolves to *some* declaration somewhere in the file — it does
 * not confirm that each named theme block (`:root[data-theme="..."]`)
 * defines the SAME set of `--color-*` semantic tokens as the others. A theme
 * block that is missing a token would not be caught by the scanner above
 * (the token is still "defined" elsewhere, e.g. in the `dark` block), but
 * would silently fall back to an unstyled/inherited value for that token
 * whenever the theme is active — exactly the bug class Task 7.1 was
 * written to catch, just one layer down (per-theme instead of global).
 */

interface CssBlock {
  /** `null` for a bare `:root {}` block, else the `data-theme` value. */
  theme: string | null;
  body: string;
}

/**
 * Split `tokensCss` into its top-level `:root {...}` /
 * `:root[data-theme="id"] {...}` blocks. Declaration values never contain a
 * literal `{`/`}`, but doc comments occasionally do (e.g. a `{id}` path
 * placeholder in a code example inside a comment) — a naive non-greedy match
 * up to the first `}` would stop early on those. Comments are stripped first
 * so only real block-boundary braces remain, then a simple depth counter
 * finds each top-level block's true extent.
 */
function collectCssBlocks(tokensCss: string): CssBlock[] {
  const withoutComments = tokensCss.replace(/\/\*[\s\S]*?\*\//g, (comment) =>
    // Preserve line count (for debuggability) and non-brace length roughly,
    // while removing any brace characters the comment body might contain.
    comment.replace(/[{}]/g, " "),
  );

  const blocks: CssBlock[] = [];
  const selectorPattern = /:root(?:\[data-theme="([a-zA-Z0-9_-]+)"\])?\s*\{/g;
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
    const bodyEnd = i - 1; // position of the matching closing brace
    blocks.push({ theme: match[1] ?? null, body: withoutComments.slice(bodyStart, bodyEnd) });
    selectorPattern.lastIndex = i;
  }
  return blocks;
}

/** `--color-*` token names (not `--palette-*`, `--space-*`, etc.) defined directly in `body`. */
function collectColorTokenNames(body: string): Set<string> {
  const names = new Set<string>();
  const pattern = /^\s*(--color-[a-zA-Z0-9-]+)\s*:/gm;
  let match: RegExpExecArray | null;
  while ((match = pattern.exec(body)) !== null) {
    names.add(match[1]);
  }
  return names;
}

describe("per-theme --color-* key-set parity (theming phase 3, Task 2, #568)", () => {
  const tokensCss = readFileSync(TOKENS_FILE, "utf-8");
  const blocks = collectCssBlocks(tokensCss);

  // The `dark` theme has no `data-theme` attribute (it lives on bare
  // `:root {}` so it also applies before ThemeContext writes data-theme onto
  // <html>) — tokens.css has multiple bare `:root {}` blocks (primitives,
  // dark semantics, theme-independent spacing/typography), so the reference
  // key set is the union of `--color-*` names across all of them; only the
  // dark-semantics block actually contains any.
  const darkColorTokens = new Set<string>();
  for (const block of blocks) {
    if (block.theme === null) {
      for (const name of collectColorTokenNames(block.body)) {
        darkColorTokens.add(name);
      }
    }
  }

  it("the dark (bare :root) block defines a non-trivial set of --color-* tokens", () => {
    expect(darkColorTokens.size).toBeGreaterThan(0);
  });

  it.each(["bauhaus", "nordic", "sepia"])(
    "theme '%s' defines the same --color-* key set as the dark theme",
    (themeId) => {
      const themeBlock = blocks.find((b) => b.theme === themeId);
      expect(themeBlock, `expected a :root[data-theme="${themeId}"] block in tokens.css`).toBeDefined();

      const themeColorTokens = collectColorTokenNames(themeBlock!.body);
      const darkList = Array.from(darkColorTokens).sort();
      const themeList = Array.from(themeColorTokens).sort();

      const missing = darkList.filter((name) => !themeColorTokens.has(name));
      const extra = themeList.filter((name) => !darkColorTokens.has(name));

      expect(
        missing,
        `theme '${themeId}' is missing --color-* tokens present in dark: ${missing.join(", ")}`,
      ).toEqual([]);
      expect(
        extra,
        `theme '${themeId}' defines --color-* tokens not present in dark: ${extra.join(", ")}`,
      ).toEqual([]);
      expect(themeList).toEqual(darkList);
    },
  );
});
