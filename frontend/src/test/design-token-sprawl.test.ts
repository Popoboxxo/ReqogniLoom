/**
 * Design-token sprawl ratchet (issue #2122).
 *
 * ## What #2122 measured and what this file freezes
 *
 * The UI audit behind the issue counted, across 28 routes: 7 distinct button
 * heights, 5 border radii, 14 font sizes, 11 text colours / 14 backgrounds and
 * 597 inline colour styles. Its proposal asked for one thing in the test layer:
 * *"Gate im Frontend-Test: Snapshot der gezählten Token-Werte, CI schlägt bei
 * neuem Wert an."* This file is that gate. It is a **ratchet**, in the shape the
 * repo already uses (`ui-ratchet.test.ts`, `design-system-ratchet.test.ts`,
 * `hardcoded-styles.test.ts`): measure the reality, pin it, fail on any
 * movement — and only ever move the pin down.
 *
 * Four checks, each closing a specific gap `tokens.css` cannot close by itself:
 *
 * 1. **Same-value registry.** Two `--color-*` tokens that resolve to the same
 *    colour in *every* theme and mode are either a deliberate role split or an
 *    accident. Ten differ today only by accident-free convention (`--color-
 *    metric-healthy` and `--color-summary-passed` are both emerald-500, but one
 *    means "SE metric health" and the other "test run passed"); they are listed
 *    in `SAME_VALUE_DISTINCT_ROLE` with the reason. Any *unregistered* pair is
 *    a new duplicate and fails. Entries are also checked backwards: a registered
 *    pair whose two members have drifted apart is a stale claim and fails.
 *
 * 2. **Forbidden names.** The tokens #2122 deleted must not come back. A
 *    resurrections fails with the reason they were removed, so the next
 *    contributor does not repeat the investigation.
 *
 * 3. **No unreferenced `--color-*` token.** The semantic layer is a *vocabulary*,
 *    not a colour dump: a declared-but-never-consumed colour token is a one-off
 *    (the issue's "one-off tokens") that every future theme then has to keep
 *    filling in. Three are kept on purpose and say why in
 *    `KEEP_UNREFERENCED_COLOR_TOKENS`.
 *
 * 4. **Literal value-set ceiling for `font-size` / `border-radius`.** The two
 *    properties the issue measured by *value*. Every remaining literal value is
 *    frozen with its occurrence count: a new value fails (it is a new rung in a
 *    scale that has no business growing), and a new use of an already-frozen
 *    value fails too (it spreads the one-off). A value that disappears must be
 *    removed from the baseline in the same commit — a pin nobody re-measures is
 *    how a gate stops being a gate.
 *
 * ## Why these numbers are NOT lowered further here
 *
 * #2122 asks for "one scale" (32/36/40 heights, 6px radius, 12/14/16/20/24 font
 * sizes). Adopting that scale is a **visual change**, and this issue is an
 * explicitly value-preserving refactor: every merge has to render byte-identical
 * in all 5 themes × 2 modes. So the gate freezes the current scale and blocks
 * its growth; converging the remaining off-scale values is a separate, visual
 * change that needs a design owner, not a ratchet.
 *
 * ## Why the baseline lives inline instead of in a JSON file
 *
 * The repo's other ratchets store their baseline next to the suite in JSON and
 * regenerate it through `DESIGN_SYSTEM_REBASELINE=1 …` (`ratchet-framework.ts`,
 * #1103 / REQ-193). That table mirrors a Python contract
 * (`backend/mcp_server/tests/ratchet_framework.py`), so registering a *new*
 * ratchet there is a cross-language change, not a frontend one. These pins are
 * small enough to read in the diff, and a code diff is exactly where a raise
 * must be argued — an inline map makes "who raised this, and why" a review
 * comment instead of an opaque JSON regeneration.
 *
 * No new dependency: same hand-rolled block/declaration scanning as the sibling
 * suites, so this runs in plain vitest with no dev stack.
 */
import { readdirSync, readFileSync, statSync } from "node:fs";
import { join, relative, resolve } from "node:path";
import { describe, expect, it } from "vitest";

const SRC_DIR = resolve(__dirname, "..");
const TOKENS_FILE = join(SRC_DIR, "styles", "tokens.css");

/** Every theme the app ships; `dark` lives on the bare `:root` block. */
const THEME_IDS = ["dark", "light", "bauhaus", "nordic", "sepia"] as const;

/* ==========================================================================
 * tokens.css parsing — one {token -> value} map per (theme, mode) scope
 * ========================================================================== */

interface CssBlock {
  /** `null` for a bare `:root {}` block, else the `data-theme` value. */
  theme: string | null;
  /** `null` unless this is a mode-qualified overlay (issue #2112). */
  mode: "dark" | "light" | null;
  body: string;
}

/**
 * Split `tokens.css` into its top-level `:root …` blocks.
 *
 * Comments are blanked of braces first: declaration values never contain `{`/`}`
 * but the file's doc comments do, and a naive non-greedy match would stop at the
 * first one. Same approach as `src/test/design-tokens.test.ts`.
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
 * One resolved-value map per (theme, mode) scope — 10 in total.
 *
 * Mirrors the browser cascade exactly as `theme-contrast.test.ts` does: the bare
 * `:root` blocks (primitive pool + `dark` semantics + the theme-independent
 * scales) are the base, a `:root[data-theme="x"]` block overlays it, and a
 * `:root[data-theme="x"][data-theme-mode="light"]` overlay (issue #2112) goes on
 * top of that. Resolving without the mode overlays would silently miss the one
 * place where `nordic`'s light mode differs from its dark mode.
 */
function buildScopeMaps(tokensCss: string): Map<string, Map<string, string>> {
  const blocks = collectCssBlocks(tokensCss);

  const base = new Map<string, string>();
  for (const block of blocks) {
    if (block.theme !== null || block.mode !== null) continue;
    for (const [name, value] of collectDeclarations(block.body)) base.set(name, value);
  }

  const scopes = new Map<string, Map<string, string>>();
  for (const themeId of THEME_IDS) {
    const themed = new Map(base);
    if (themeId !== "dark") {
      const block = blocks.find((b) => b.theme === themeId && b.mode === null);
      if (!block) throw new Error(`tokens.css has no :root[data-theme="${themeId}"] block`);
      for (const [name, value] of collectDeclarations(block.body)) themed.set(name, value);
    }

    const darkScope = new Map(themed);
    const darkOverlay = blocks.find((b) => b.theme === themeId && b.mode === "dark");
    if (darkOverlay) {
      for (const [name, value] of collectDeclarations(darkOverlay.body)) darkScope.set(name, value);
    }
    scopes.set(`${themeId}:dark`, darkScope);

    const lightScope = new Map(themed);
    const lightOverlay = blocks.find((b) => b.theme === themeId && b.mode === "light");
    if (lightOverlay) {
      for (const [name, value] of collectDeclarations(lightOverlay.body))
        lightScope.set(name, value);
    }
    scopes.set(`${themeId}:light`, lightScope);
  }
  return scopes;
}

const VAR_ONLY = /^var\(\s*(--[a-zA-Z0-9-]+)\s*\)$/;

/**
 * Follow a `var()` chain to its literal value. Throws on an unknown token or a
 * cycle rather than returning a silent fallback — either is a real bug in
 * `tokens.css`, and a silent fallback is what `design-tokens.test.ts` exists to
 * prevent.
 */
function resolveChain(map: Map<string, string>, token: string): string {
  const seen = new Set<string>();
  let current = token;
  for (;;) {
    if (seen.has(current)) {
      throw new Error(`var() reference cycle at ${current} (chain: ${[...seen].join(" -> ")})`);
    }
    seen.add(current);
    const value = map.get(current);
    if (value === undefined) throw new Error(`token ${current} is not defined in tokens.css`);
    const reference = VAR_ONLY.exec(value);
    if (!reference) return value;
    current = reference[1];
  }
}

/**
 * Canonical form of a resolved value, so `#FFF`/`#ffffff` and
 * `rgba(255,255,255,0.10)`/`rgba(255, 255, 255, 0.1)` compare equal. Only the
 * literal shapes `tokens.css` uses are handled; anything else is compared as
 * written.
 */
function canonical(value: string): string {
  const trimmed = value.trim();
  const hex = /^#([0-9a-fA-F]{3}|[0-9a-fA-F]{6})$/.exec(trimmed);
  if (hex) {
    let digits = hex[1];
    if (digits.length === 3) {
      digits = digits
        .split("")
        .map((c) => c + c)
        .join("");
    }
    return `#${digits.toLowerCase()}`;
  }
  const functional = /^rgba?\(([^)]+)\)$/.exec(trimmed);
  if (functional) {
    const parts = functional[1].split(",").map((part) => Number(part.trim()));
    if (parts.length >= 3 && parts.every((n) => Number.isFinite(n))) {
      const alpha = parts.length > 3 ? parts[3] : 1;
      return `rgba(${parts[0]}, ${parts[1]}, ${parts[2]}, ${alpha})`;
    }
  }
  return trimmed.replace(/\s+/g, " ");
}

/** Every `--color-*` token name declared anywhere in `tokens.css`. */
function collectColorTokenNames(scopes: Map<string, Map<string, string>>): string[] {
  const names = new Set<string>();
  for (const map of scopes.values()) {
    for (const name of map.keys()) {
      if (name.startsWith("--color-")) names.add(name);
    }
  }
  return [...names].sort();
}

const TOKENS_CSS = readFileSync(TOKENS_FILE, "utf-8");
const SCOPE_MAPS = buildScopeMaps(TOKENS_CSS);
const COLOR_TOKENS = collectColorTokenNames(SCOPE_MAPS);

/** Resolved value of `token` in every scope, canonicalised. */
function valuesAcrossScopes(token: string): Map<string, string> {
  const out = new Map<string, string>();
  for (const [scope, map] of SCOPE_MAPS) {
    out.set(scope, canonical(resolveChain(map, token)));
  }
  return out;
}

/* ==========================================================================
 * Check 1 — the same-value registry
 * ========================================================================== */

/**
 * `--color-*` token groups that resolve to the same value in **all five themes
 * and both modes**, with the reason each member is a distinct role rather than a
 * duplicate. Counted at #2122's baseline: 11 groups, 38 tokens.
 *
 * The bar for an entry is "these two are the same colour *by design, for
 * different jobs*". Two tokens that are the same colour because nobody noticed
 * belong in neither list: collapse them, or split their values — the point of
 * the gate is that the decision gets made on purpose.
 *
 * Every entry is checked in both directions (see the two tests below), so an
 * entry that goes stale fails just like an unregistered pair.
 */
const SAME_VALUE_DISTINCT_ROLE: ReadonlyArray<{ members: readonly string[]; reason: string }> = [
  {
    members: ["--color-surface-raised", "--color-surface-muted"],
    reason:
      "surface-muted is an ALIAS (`var(--color-surface-raised)` in every theme block), " +
      "not a second value: it names the disabled-control background at 14 call sites. " +
      "Collapsing it would make those sites claim a card-surface role and would take " +
      "away the one hook a theme needs to make disabled controls differ from cards.",
  },
  {
    members: [
      "--color-nav-text",
      "--color-nav-badge-text",
      "--color-reqtype-default-text",
      "--color-danger-banner-bg",
      "--color-print-surface",
    ],
    reason:
      "All #ffffff, five jobs: sidebar chrome text (frozen, permanently dark nav), the " +
      "sidebar preset badge's own frozen pair (Task 10: deliberately NOT the nav text " +
      "token, so nobody re-points it at a theme-reactive colour), the 'unknown type' " +
      "badge's white text, the MermaidEditor error banner background (chosen over " +
      "rose-100 for 4.83:1 contrast), and the print sheet.",
  },
  {
    members: ["--color-level-l0", "--color-diff-note-text", "--color-linktype-badge-text"],
    reason:
      "All sky-800: the L0 architecture-level badge fill, the diff 'note' text, and the " +
      "trace-link-type pill text. The level ramp is a fixed L0-L4 scale with its own " +
      "contrast regime; the other two are text on a near-white info tint.",
  },
  {
    members: ["--color-level-l1", "--color-artifacttype-stakeholderneed"],
    reason:
      "Both blue-500: a rung of the frozen L0-L4 level ramp vs. one entry of the " +
      "artifact-type graph ramp. Two independent ramps that happen to share a hue step.",
  },
  {
    members: [
      "--color-level-l3",
      "--color-summary-passed",
      "--color-reqtype-syreq",
      "--color-artifacttype-requirement",
      "--color-metric-healthy",
    ],
    reason:
      "All emerald-500, five semantic domains the codebase keeps apart on purpose: " +
      "architecture level L3, test-run 'passed' tile, requirement-type badge, " +
      "artifact-type graph, SE metric health. Explicitly documented at the metric-healthy " +
      "declaration ('kept as distinct tokens here since the semantic domain is different'), " +
      "and the reason the whole idea of one shared 'success' token was rejected.",
  },
  {
    members: ["--color-diagram-edge-primary", "--color-artifacttype-architectureelement"],
    reason:
      "Both indigo-500: the diagram/workflow edge stroke vs. the artifact-type ramp. The " +
      "edge colour is frozen on purpose (SVG stroke, theme-independent) and must not " +
      "follow a palette change made for badges.",
  },
  {
    members: [
      "--color-diagram-edge-dependency",
      "--color-reqtype-featurereq",
      "--color-artifacttype-glossaryterm",
      "--color-metric-warning",
    ],
    reason:
      "All amber-500: edge stroke, requirement-type badge, artifact-type ramp, SE metric " +
      "warning dot. Same pattern as the emerald group above — same hue, four owners.",
  },
  {
    members: [
      "--color-diff-unchanged-text",
      "--color-summary-notrun",
      "--color-reqtype-default",
      "--color-artifacttype-default",
      "--color-metric-neutral",
      "--color-errorboundary-text",
    ],
    reason:
      "All gray-600 ('neutral/muted'), six roles: diff 'unchanged' text, test-run 'not " +
      "run' tile, unknown requirement type, unknown artifact type, SE metric neutral, " +
      "ErrorBoundary fallback text. Each was migrated onto this primitive by a separate " +
      "audit and each is documented at its declaration.",
  },
  {
    members: ["--color-summary-failed", "--color-artifacttype-risk", "--color-metric-critical"],
    reason:
      "All red-500: test-run 'failed' tile, artifact-type ramp, SE metric critical dot. NOT " +
      "--color-danger, which is a theme-reactive border/icon accent — these three are " +
      "frozen, theme-independent status colours.",
  },
  {
    members: ["--color-reqtype-usecase", "--color-artifacttype-goal"],
    reason:
      "Both purple-500, which is this project's established violet family (no violet-500 " +
      "primitive exists): requirement-type badge vs. artifact-type ramp.",
  },
  {
    members: [
      "--color-reqtype-syreq-text",
      "--color-reqtype-usecase-text",
      "--color-reqtype-featurereq-text",
      "--color-print-text",
    ],
    reason:
      "All #000000. The three requirement-type text colours are a per-variant contrast " +
      "decision (the badges are emerald/amber/purple, all of which fail 4.5:1 with white); " +
      "print-text is the ink of the print sheet. Collapsing them would tie the print sheet " +
      "to the badge contrast audit.",
  },
];

/** Stable lookup key for a group of token names. */
function groupKey(members: readonly string[]): string {
  return [...members].sort().join("|");
}

/**
 * Measured same-value groups: every set of `--color-*` tokens that resolve
 * identically in all 10 scopes and share that identity across scopes.
 *
 * Two tokens that are equal in *some* scopes only (e.g. `--color-primary-text`
 * and `--color-primary` are the same in light/sepia but diverge in dark/nordic/
 * bauhaus) are a legitimate per-theme coincidence and never appear here — that is
 * why the identity is required across *all* scopes.
 */
function measureSameValueGroups(): Map<string, { members: string[]; value: string }> {
  const bySignature = new Map<string, string[]>();
  for (const token of COLOR_TOKENS) {
    const perScope = valuesAcrossScopes(token);
    const signature = JSON.stringify([...perScope.entries()].sort());
    const bucket = bySignature.get(signature);
    if (bucket) bucket.push(token);
    else bySignature.set(signature, [token]);
  }

  const groups = new Map<string, { members: string[]; value: string }>();
  for (const members of bySignature.values()) {
    if (members.length < 2) continue;
    groups.set(groupKey(members), {
      members: [...members].sort(),
      value: valuesAcrossScopes(members[0]).get("dark:dark") ?? "",
    });
  }
  return groups;
}

describe("no unregistered same-value --color-* duplicates (#2122)", () => {
  const measured = measureSameValueGroups();

  it("every token group that resolves identically in all 5 themes x 2 modes is registered", () => {
    const registered = new Set(SAME_VALUE_DISTINCT_ROLE.map((entry) => groupKey(entry.members)));
    const unregistered = [...measured.entries()].filter(([key]) => !registered.has(key));

    const details = unregistered
      .map(
        ([, group]) =>
          `  ${group.value}: ${group.members.join(", ")}\n` +
          "      -> two tokens with one colour is either a duplicate (collapse it) or a " +
          "role split (register it in SAME_VALUE_DISTINCT_ROLE with the reason)"
      )
      .join("\n");

    expect(
      unregistered.length,
      `\n${unregistered.length} unregistered same-value group(s) in tokens.css:\n${details}\n`
    ).toBe(0);
  });

  it("every registered group still reproduces exactly, and still shares one value", () => {
    const stale: string[] = [];
    for (const entry of SAME_VALUE_DISTINCT_ROLE) {
      const key = groupKey(entry.members);
      const found = measured.get(key);
      if (!found) {
        stale.push(
          `  ${entry.members.join(", ")} no longer form one group — a member diverged, ` +
            "or was removed; update or delete this SAME_VALUE_DISTINCT_ROLE entry"
        );
        continue;
      }
      // Membership in `measured` already implies "same value in all 10 scopes"
      // (the group key is built from the full per-scope value map). Assert the
      // pairwise invariant explicitly anyway: it is the property the registry
      // entry claims, and asserting it is what makes the claim a test rather
      // than a comment.
      const reference = valuesAcrossScopes(entry.members[0]);
      for (const member of entry.members.slice(1)) {
        expect(
          [...valuesAcrossScopes(member).entries()],
          `${member} and ${entry.members[0]} are registered as one same-value group but ` +
            "their per-scope values differ"
        ).toEqual([...reference.entries()]);
      }
      // A group must be equal *within each scope*: two tokens that are equal in
      // only some themes (--color-primary-text vs --color-primary match in
      // light/sepia, diverge elsewhere) are never a group, which is exactly why
      // the grouping key spans all 10 scopes.
    }
    expect(stale.join("\n")).toBe("");
  });

  it("the registry is not silently empty", () => {
    // A registry that got emptied (e.g. by a bad merge) would make check 1
    // vacuously strict and bury the eleven deliberate decisions #2122 documented.
    expect(SAME_VALUE_DISTINCT_ROLE.length).toBe(11);
    for (const entry of SAME_VALUE_DISTINCT_ROLE) {
      expect(entry.members.length).toBeGreaterThan(1);
      expect(entry.reason.length).toBeGreaterThan(40);
    }
  });
});

/* ==========================================================================
 * Check 2 — the tokens #2122 removed must not reappear
 * ========================================================================== */

/**
 * Removed in #2122, with the measurement that justified each removal. The names
 * are forbidden rather than merely absent, so a future theme block cannot
 * re-introduce them by copying an old block forward without meeting the reason.
 *
 * All seven had **zero** `var()` references anywhere in `src/`; five were also
 * pure colour duplicates of tokens that still exist, and the other two belonged
 * to a button the codebase deleted.
 */
const FORBIDDEN_TOKENS: ReadonlyArray<{ name: string; reason: string }> = [
  ...["l0", "l1", "l2", "l3", "l4"].map((level) => ({
    name: `--color-level-${level}-text`,
    reason:
      "only consumer was workspace-tree.tsx's coloured level badge, which dropped the " +
      "colour in favour of the deliberately neutral shared <LevelBadge> (a level is not " +
      "a state); the values duplicated --color-print-text / --color-on-primary and " +
      "--palette-black. Use --color-print-text if a level badge ever paints its own text",
  })),
  {
    name: "--color-gradient-ai-start",
    reason:
      "the .aiGradientButton gradient mark it fed was deleted in #1092 in favour of one " +
      "titled <AiActionSection>; there is no AI gradient in the UI any more",
  },
  {
    name: "--color-gradient-ai-end",
    reason: "same as --color-gradient-ai-start: the .aiGradientButton it fed was deleted in #1092",
  },
];

/**
 * Recursively collect production source files under `dir`.
 *
 * Comments are stripped by the caller before scanning: every one of the removed
 * tokens is *mentioned* in the historical prose that explains why it is gone, and
 * a mention in a comment is documentation, not a reference.
 */
function collectSourceFiles(dir: string, files: string[] = []): string[] {
  for (const entry of readdirSync(dir)) {
    const full = join(dir, entry);
    if (statSync(full).isDirectory()) {
      collectSourceFiles(full, files);
      continue;
    }
    if (/\.(ts|tsx|css)$/.test(entry)) files.push(full);
  }
  return files;
}

/** Blank out `/* … *\/` and `// …` comments, preserving offsets and line numbers. */
function blankComments(source: string): string {
  let out = "";
  let i = 0;
  while (i < source.length) {
    const two = source.slice(i, i + 2);
    if (two === "/*") {
      const end = source.indexOf("*/", i + 2);
      const stop = end === -1 ? source.length : end + 2;
      out += source.slice(i, stop).replace(/[^\n]/g, " ");
      i = stop;
      continue;
    }
    if (two === "//") {
      let end = source.indexOf("\n", i);
      if (end === -1) end = source.length;
      out += " ".repeat(end - i);
      i = end;
      continue;
    }
    out += source[i];
    i += 1;
  }
  return out;
}

/**
 * Every reference to `token` in the scanned sources: a `var(…)` reference naming
 * the token (with or without a fallback), or a quoted string literal naming it
 * (the JS side, e.g. the theme runtime).
 */
function findTokenReferences(
  token: string,
  sources: ReadonlyArray<{ file: string; text: string }>
) {
  const escaped = token.replace(/-/g, "\\-");
  const pattern = new RegExp(`var\\(\\s*${escaped}(?=[\\s,)])|["'\`]${escaped}["'\`]`, "g");
  const hits: string[] = [];
  for (const { file, text } of sources) {
    pattern.lastIndex = 0;
    let match: RegExpExecArray | null;
    while ((match = pattern.exec(text)) !== null) {
      const line = text.slice(0, match.index).split("\n").length;
      hits.push(`${relative(SRC_DIR, file)}:${line}`);
    }
  }
  return hits;
}

const PRODUCTION_SOURCES = (() => {
  const cache: Array<{ file: string; text: string }> = [];
  for (const file of collectSourceFiles(SRC_DIR)) {
    // Test code is not production usage: it asserts on tokens by name, which is
    // a contract check, not a consumer.
    if (/\.(test|spec)\.tsx?$/.test(file)) continue;
    cache.push({ file, text: blankComments(readFileSync(file, "utf-8")) });
  }
  return cache;
})();

describe("removed duplicate tokens stay removed (#2122)", () => {
  it("no forbidden token is declared in tokens.css again", () => {
    const defined = new Set(
      collectCssBlocks(TOKENS_CSS).flatMap((b) => collectDeclarations(b.body).map(([n]) => n))
    );
    const resurrected = FORBIDDEN_TOKENS.filter((entry) => defined.has(entry.name));
    expect(
      resurrected.map((entry) => `  ${entry.name}: ${entry.reason}`).join("\n"),
      `#2122 removed these tokens; they must not be re-declared:\n${resurrected
        .map((entry) => `  ${entry.name}`)
        .join("\n")}`
    ).toBe("");
  });

  it.each(FORBIDDEN_TOKENS.map((entry) => [entry.name, entry.reason] as const))(
    "%s is not referenced anywhere in src/",
    (token, reason) => {
      const hits = findTokenReferences(token, PRODUCTION_SOURCES);
      expect(
        hits,
        `${token} was removed in #2122 because ${reason}.\n` +
          `Reference(s) found:\n${hits.map((hit) => `  ${hit}`).join("\n")}`
      ).toEqual([]);
    }
  );
});

/* ==========================================================================
 * Check 3 — no unreferenced --color-* token
 * ========================================================================== */

/**
 * Colour tokens deliberately declared without a production consumer.
 *
 * Every entry needs a reason strong enough that deleting it would be wrong, not
 * just inconvenient — otherwise it belongs in the removal list instead.
 */
const KEEP_UNREFERENCED_COLOR_TOKENS: ReadonlyMap<string, string> = new Map([
  [
    "--color-on-success",
    "part of the --color-on-* contract triple. theme-contrast.test.ts asserts its AA " +
      "ratio against --color-success in all 5 themes; call sites that paint text on a " +
      "solid success background use it instead of assuming white. Keeping only the two " +
      "members that happen to have a current call site would delete the per-theme " +
      "contrast answer the third member exists to give.",
  ],
  [
    "--color-on-warning",
    "see --color-on-success: same contract triple, asserted per theme (dark/nordic/" +
      "bauhaus/sepia need black text on their warning fills, light does not).",
  ],
  [
    "--color-level-l2",
    "one rung of the closed L0-L4 architecture-level ramp. The ramp is declared in full " +
      "(same convention as the --btn-h-* scale and the --palette-* pool); today's consumer " +
      "(MemoryVisualizationSection's cluster legend) happens to use l0/l1/l3/l4, but a " +
      "four-rung ramp with a hole in the middle is not the documented vocabulary.",
  ],
]);

describe("every --color-* token has a consumer (#2122)", () => {
  it("no colour token is declared and never used, outside the documented exceptions", () => {
    const unreferenced: string[] = [];
    for (const token of COLOR_TOKENS) {
      if (KEEP_UNREFERENCED_COLOR_TOKENS.has(token)) continue;
      if (findTokenReferences(token, PRODUCTION_SOURCES).length === 0) unreferenced.push(token);
    }

    expect(
      unreferenced,
      `\n${unreferenced.length} colour token(s) in tokens.css have no consumer in src/:\n` +
        unreferenced.map((token) => `  ${token}`).join("\n") +
        "\n\nA declared-but-unused colour token is a one-off that every theme then has to " +
        "keep filling in (#2122). Either use it, delete it, or — if it is a deliberate " +
        "contract/scale entry — add it to KEEP_UNREFERENCED_COLOR_TOKENS with the reason.\n"
    ).toEqual([]);
  });

  it("every documented exception is still needed and still declared", () => {
    const defined = new Set(
      collectCssBlocks(TOKENS_CSS).flatMap((b) => collectDeclarations(b.body).map(([n]) => n))
    );
    for (const [token, reason] of KEEP_UNREFERENCED_COLOR_TOKENS) {
      expect(
        defined.has(token),
        `${token} is on KEEP_UNREFERENCED_COLOR_TOKENS but is no longer declared — ` +
          "delete the exception entry"
      ).toBe(true);
      expect(reason.length).toBeGreaterThan(40);
    }
  });
});

/* ==========================================================================
 * Check 4 — literal value-set ceiling for font-size and border-radius
 * ========================================================================== */

/**
 * Every literal (non-`var()`) `font-size` in `src/**,*.css`, with its occurrence
 * count, measured at #2122 on top of #2108 + #2112.
 *
 * `12 distinct / 49 occurrences`. Was `16 / 55` before this issue converted the
 * six declarations that were exact duplicate values of an existing token
 * (`0.875rem` -> `--font-size-sm`, `0.75rem` x2 -> `--font-size-xs`, `1rem` x2 ->
 * `--font-size-base`, `1.25rem` -> `--font-size-xl`) — a ratchet moves DOWN, and
 * that is the only movement recorded here.
 *
 * The twelve that remain are the genuinely off-scale rungs (0.85rem = 13.6px,
 * 13px, 0.7rem = 11.2px, …). They cannot be snapped onto `--font-size-*` without
 * changing rendered pixels, which #2122 forbids; they are frozen so the scale
 * cannot sprawl further. Converging them is a visual change for a design owner.
 */
const FONT_SIZE_LITERAL_BASELINE: Readonly<Record<string, number>> = {
  "0.85rem": 13,
  "13px": 11,
  "0.7rem": 10,
  "0.8rem": 4,
  "1.1rem": 3,
  "0.9rem": 2,
  "0.65rem": 1,
  "0.7em": 1,
  "10px": 1,
  "11px": 1,
  "1em": 1,
};

/**
 * Every literal `border-radius` in `src/**,*.css`, with its occurrence count,
 * measured at #2122. Unchanged by this issue: 5 of the issue's "5 radii" are
 * already tokenised (6px/12px/16px/9999px via --radius-sm/-md/-lg/-full) and the
 * rest are shape keywords or deliberate sub-`--radius-sm` one-offs:
 *
 *   50%      — a circle (avatar, status dot, switch knob); not a radius step
 *   4px      — ArtifactDiff / TraceabilityPanel chip radius, below --radius-sm
 *   0        — radius reset
 *   999px    — the sidebar switch pill. Renders identically to --radius-full
 *              (9999px) because CSS clamps a radius to half the box, but the
 *              RESOLVED value differs, so #2122's value-preserving rule keeps it
 *              as-is. Converting these two declarations is the single best
 *              follow-up: it is the only remaining off-token radius and needs a
 *              painted-geometry gate rather than a value gate.
 *   8px, 2px — same class of one-off as 4px
 *   inherit  — `:focus-visible { border-radius: inherit }` in global.css
 */
const BORDER_RADIUS_LITERAL_BASELINE: Readonly<Record<string, number>> = {
  "50%": 9,
  "4px": 8,
  "0": 2,
  "999px": 2,
  "2px": 1,
  "8px": 1,
  inherit: 1,
};

/** Blank `/* … *\/` in a stylesheet, preserving offsets (CSS has no `//`). */
function blankCssComments(source: string): string {
  return source.replace(/\/\*[\s\S]*?\*\//g, (comment) => comment.replace(/[^\n]/g, " "));
}

/** Every `.css` file under `src/`, excluding `styles/tokens.css`. */
function collectStylesheets(dir: string, files: string[] = []): string[] {
  for (const entry of readdirSync(dir)) {
    const full = join(dir, entry);
    if (statSync(full).isDirectory()) {
      collectStylesheets(full, files);
      continue;
    }
    if (!entry.endsWith(".css")) continue;
    // tokens.css is the primitive/semantic *definition* layer: its custom
    // properties legitimately carry the raw values these baselines chase.
    if (resolve(full) === resolve(TOKENS_FILE)) continue;
    files.push(full);
  }
  return files;
}

/**
 * Count literal declarations of `property` across `src/**` stylesheets.
 *
 * The declaration anchor is `(?:^|[;{}])` so `--font-size-sm: …` is not mistaken
 * for a `font-size` declaration (the property is preceded by `-`) while a
 * single-line rule (`{ font-size: 10px; }`) is still measured. `var()` values are
 * the token form and are not literals.
 */
function countLiteralDeclarations(property: string): Map<string, number> {
  const counts = new Map<string, number>();
  const declaration = new RegExp(`(?:^|[;{}])\\s*${property}\\s*:\\s*([^;}]+)`, "g");
  for (const file of collectStylesheets(SRC_DIR)) {
    const text = blankCssComments(readFileSync(file, "utf-8"));
    let match: RegExpExecArray | null;
    while ((match = declaration.exec(text)) !== null) {
      const value = match[1]
        .trim()
        .replace(/\s*!\s*important\s*$/i, "")
        .replace(/\s+/g, " ");
      if (value.includes("var(")) continue;
      counts.set(value, (counts.get(value) ?? 0) + 1);
    }
  }
  return counts;
}

interface PropertyRatchetCase {
  property: string;
  baseline: Readonly<Record<string, number>>;
  /** What to do instead of adding a value / a use. */
  guidance: string;
}

const PROPERTY_RATCHETS: readonly PropertyRatchetCase[] = [
  {
    property: "font-size",
    baseline: FONT_SIZE_LITERAL_BASELINE,
    guidance:
      "Use a --font-size-* token (xs 12px, sm 14px, base 16px, xl 20px, 2xl 24px, " +
      "3xl 30px). If none fits, this is a new rung in the type scale, not a local " +
      "decision — it needs the design owner (#2122's proposed scale is 12/14/16/20/24).",
  },
  {
    property: "border-radius",
    baseline: BORDER_RADIUS_LITERAL_BASELINE,
    guidance:
      "Use --radius-sm (6px), --radius-md (12px), --radius-lg (16px), --radius-full " +
      "(pills/circles) or --radius-btn (buttons). `50%` stays a keyword for a true " +
      "circle; a new px value is a new radius step and needs the design owner.",
  },
];

describe.each(PROPERTY_RATCHETS)(
  "literal $property scale ceiling (#2122)",
  ({ property, baseline, guidance }) => {
    const measured = countLiteralDeclarations(property);

    it("introduces no value that is not in the baseline", () => {
      const introduced = [...measured.keys()].filter((value) => !(value in baseline)).sort();
      const details = introduced
        .map((value) => `  ${property}: ${value}  (x${measured.get(value)})`)
        .join("\n");
      expect(
        introduced,
        `\n${introduced.length} new literal ${property} value(s):\n${details}\n\n${guidance}\n`
      ).toEqual([]);
    });

    it("grows no existing value beyond its frozen occurrence count", () => {
      const grown = [...measured.entries()]
        .filter(([value, count]) => value in baseline && count > baseline[value])
        .map(([value, count]) => `  ${property}: ${value}  ${baseline[value]} -> ${count}`);
      expect(
        grown,
        `\n${grown.length} literal ${property} value(s) spread to new call sites:\n${grown.join("\n")}\n\n` +
          `${guidance}\n`
      ).toEqual([]);
    });

    it("carries no stale baseline entry", () => {
      const stale = Object.keys(baseline)
        .filter((value) => !measured.has(value))
        .sort();
      expect(
        stale,
        `\n${stale.length} baselined ${property} value(s) no longer occur:\n` +
          stale.map((value) => `  ${property}: ${value}`).join("\n") +
          "\n\nLower the baseline in the same commit — a pin that is no longer measured " +
          "is worse than no pin.\n"
      ).toEqual([]);
    });

    it("does not exceed the frozen total occurrence count", () => {
      const total = [...measured.values()].reduce((sum, count) => sum + count, 0);
      const frozen = Object.values(baseline).reduce((sum, count) => sum + count, 0);
      expect(
        total,
        `literal ${property} declarations grew from ${frozen} to ${total}. ${guidance}`
      ).toBeLessThanOrEqual(frozen);
    });
  }
);
