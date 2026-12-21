/**
 * UI concept ratchet guards (Task 7.4, UI-Konzept-Vollrollout).
 *
 * These tests implement the "Sperrklinke" (ratchet) principle from the UI
 * concept plan (16.2), mirroring the backend pattern in
 * `backend/rest_api/tests/test_architecture.py`: legacy violations that
 * cannot be fixed in a single change get a frozen numeric ceiling instead.
 * A test fails the moment the measured value *increases* past its baseline;
 * it stays green as long as the value holds steady or drops.
 *
 * Why introduce this now (Phase 7, ahead of Phases 2-5): the whole point of
 * a ratchet is that it works *during* the migration, not after it — it must
 * be in place before the bulk of the structural refactoring starts so that
 * every subsequent PR is checked against it automatically.
 *
 * Updating a baseline: when a PR genuinely lowers one of these counts (e.g.
 * migrating an inline `style={{...}}` block onto a CSS custom property, or
 * collapsing a duplicate tree/status-badge implementation into the shared
 * one), lower the matching `*_BASELINE` constant below to the new measured
 * value in the SAME PR. Never raise a baseline to make a test pass — that
 * defeats the ratchet's purpose. No external baseline file is used
 * deliberately; the constants below ARE the baseline.
 */
import { readdirSync, readFileSync, statSync } from "node:fs";
import { join, resolve } from "node:path";
import { describe, expect, it } from "vitest";

const SRC_DIR = resolve(__dirname, "..");
const COMPONENTS_DIR = join(SRC_DIR, "components");

/** Recursively collect files under `dir` whose basename matches `extPattern`. */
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

/** `.tsx` source files, excluding `*.test.tsx`. */
function collectNonTestTsxFiles(dir: string): string[] {
  return collectFiles(dir, /\.tsx$/).filter((f) => !f.endsWith(".test.tsx"));
}

/** CSS and module.css files. */
function collectCssFiles(dir: string): string[] {
  return collectFiles(dir, /\.module\.css$|\.css$/);
}

function countOccurrences(text: string, pattern: RegExp): number {
  const matches = text.match(pattern);
  return matches ? matches.length : 0;
}

/**
 * Strip `/* ... *\/` block comments before counting — including JSX-style
 * `{/* ... *\/}` comments, since the `{` is just JSX syntax wrapping an
 * ordinary block comment underneath. `[\s\S]*?` (not `.`) so the match
 * spans newlines, because these routinely wrap across several lines (see
 * e.g. `PageHeader.tsx`'s multi-line `{/* issue #314: ... *\/}`).
 *
 * Without this, a naive scan for hex literals also matches decimal GitHub
 * issue references inside a JSX comment (e.g. `{/* #340: ... *\/}`), since
 * digits 0-9 are valid hex characters too and a JSX comment's opening `{/*`
 * doesn't start a line with `//`, `*`, or `/*` the way a JSDoc/line comment
 * does — so a purely line-prefix-based skip (an earlier revision of this
 * function) misses it. Verified against the current tree: fixing this drops
 * the count from 36 files / 120 occurrences to 27 files / 90 occurrences,
 * with zero files losing a *real* hex literal — see the lowered baselines
 * below, updated in the same change per the ratchet rule.
 */
function stripBlockComments(text: string): string {
  return text.replace(/\/\*[\s\S]*?\*\//g, "");
}

/**
 * Remove `//` line comments — including the TRAILING form that follows code on
 * the same line (issue #2585).
 *
 * The previous revision of `countNonCommentOccurrences` only skipped a line
 * whose *trimmed* content starts with `//`. That misses the codebase's dominant
 * comment style, `group: NavGroupId; // issue #317 — section grouping`, and the
 * hex scanner then read the issue number after `//` as a hex color literal
 * (digits are valid hex characters, so `#317` is a perfect match for
 * `#[0-9a-fA-F]{3,8}`). Exactly one counted occurrence was such a false
 * positive (`SidebarNavigation.tsx`).
 *
 * HEURISTIC, deliberately not a parser: `//` is a comment start UNLESS the
 * character in front of it is `:` — `://` is a URL scheme inside a string
 * literal (`"https://…"`), which must not be cut, or a real hex value later on
 * that line would silently stop being counted. That single exception is what
 * the issue asked for; a full string/regex/template tracker would be a parser,
 * and this file's other scanners are line-based on purpose.
 *
 * Known limits, all of which can only ever leave a comment counted (never
 * invent one): a `//` inside a non-URL string literal, e.g. a path
 * `"a//b"`, is treated as a comment; a real comment introduced directly by a
 * colon (`key: // note`) is not stripped. Neither shape exists in the scanned
 * tree today.
 */
function stripLineComments(text: string): string {
  return text.replace(/(^|[^:])\/\/.*$/gm, "$1");
}

/**
 * Count `pattern` matches in `text`, skipping comments — mirroring
 * `_count_orm_lines` in `backend/rest_api/tests/test_architecture.py`,
 * which skips lines whose trimmed content starts with `#`. Block comments
 * (including JSX-style `{/* ... *\/}`) are stripped first via
 * `stripBlockComments`, then `//` line comments (leading AND trailing) via
 * `stripLineComments`; what remains is scanned line by line, skipping any line
 * that is itself a `//` line comment.
 */
function countNonCommentOccurrences(text: string, pattern: RegExp): number {
  let count = 0;
  for (const line of stripLineComments(stripBlockComments(text)).split("\n")) {
    const trimmed = line.trim();
    if (trimmed.startsWith("//")) {
      continue;
    }
    count += countOccurrences(line, pattern);
  }
  return count;
}

// --- (a) Inline `style={{` usage in components/ ---------------------------
//
// Plan baseline (2026-08-01, .superpowers/sdd/2026-08-01-ui-konzept-vollrollout/task-7.4-brief.md): 1462.
// Actually measured on this branch (feat/ui-konzept-vollrollout-phase0,
// after Tasks 0.1-0.3): 1468. The +6 delta is plausible drift from Phase 0
// work landing between the plan's measurement date and this task; the
// measured value is used as the enforced baseline per the task instructions
// (measure the real current value, don't blindly trust the plan number).
//
// Task 1.6 (status-badge consolidation) removed the inline `style={{...}}`
// blocks from the deleted `TestRuns/StatusBadge.tsx`, the local `StatusBadge`
// in `TestRuns.tsx`, and the three hand-rolled pill returns in
// `WorkspaceSettings/DefaultStatusBadge.tsx` — all now render through the
// single `shared/StatusBadge`, which owns its own inline style. Re-measured
// after that change: 1463.
//
// Task 1.3 (dialog migration) replaced the hand-built overlay/panel/header
// `style={{...}}` chrome of eleven modals (SystemHealthDialog,
// TriLabelOverviewDialog, CreateWorkspaceModal, SignatureDialog,
// CreateTraceLinkDialog, WorkspaceAdminSection's delete confirmation,
// WorkflowModal and its ArchitectureEditors/ArchitectureForm/
// RequirementEditors call sites) with `<Dialog>`, which owns that chrome via
// CSS Modules instead of inline styles. Re-measured after that change: 1437.
// Baseline lowered in the same PR per the ratchet rule above.
//
// Task 2.1 (ADR concept remodel) replaced AdrList's inline-styled `<h3>`
// heading, "+ New" button and inline create `<form>` with `<PageHeader>` +
// `<Dialog>` + `<ArtifactRow>`/`<EmptyState>` (all of which own their own
// chrome via CSS Modules or a handful of already-counted inline styles), and
// moved the row list's own layout into `AdrList.module.css`. Re-measured
// after that change: 1433. Baseline lowered in the same PR per the ratchet
// rule above.
//
// Task 2.2 (Risk concept remodel) applied the same replacement to
// RiskList/RiskEditors, plus removed the floating inline-styled "Neue
// Verknüpfung" button and its bespoke CreateTraceLinkDialog wiring in favor
// of the already-existing `<TraceLinkPanel>` (which owns its own new-link
// action). Re-measured after that change: 1428. Baseline lowered in the same
// PR per the ratchet rule above.
//
// Task 2.3 (Issue concept remodel) applied the same replacement to
// IssueList/IssueEditors — including dropping IssueList's inline-styled
// `<h3>` heading, "+ New" button and inline create `<form>` (formerly
// rendered via WorkspaceTree instead of ArtifactRow) — plus removed the
// floating inline-styled "Neue Verknüpfung" button and its bespoke
// CreateTraceLinkDialog wiring in favor of `<TraceLinkPanel>`. Re-measured
// after that change: 1423. Baseline lowered in the same PR per the ratchet
// rule above.
//
// Task 5.1 (ICDs/Diagrams frame) replaced IcdView's and DiagramView's
// inline-styled `<h3>{count}</h3>` + ad-hoc `<ul>/<li>` list markup with
// `<PageHeader>` + the new `IcdList`/`DiagramList` (`ListToolbar` +
// `ArtifactRow` + `EmptyState`). Re-measured after that change: 1404.
// Baseline lowered in the same PR per the ratchet rule above.
//
// Task 5.3 (Reviews, Traceability, Impact) replaced ReviewsView's and
// ImpactView's inline-styled `<h1>`/`<h2>` headings with `<PageHeader>`, and
// restructured TraceabilityView's bare `<h2>` + ad-hoc header row into
// `<PageHeader>` + `<SplitView>` (list: cycle warning + grouped trace-link
// list; detail: the Impact-Analysis panel), dropping several inline-styled
// wrapper elements in the process. Re-measured after that change: 1388.
// Baseline lowered in the same PR per the ratchet rule above.
//
// Task 4.2: `DecompositionTree.tsx` (fully inline-styled, no CSS module) was
// removed as confirmed dead code — see the tree-implementation-count note
// below for why. Re-measured after the deletion: 1376. Baseline lowered in
// the same PR per the ratchet rule above.
//
// Issue #119: `PromptTemplateSection.tsx` (dead duplicate) was deleted and
// the heavily inline-styled `AiPromptsSection.tsx` was rebuilt on hoisted
// style constants instead of per-element object literals. Re-measured after
// that change: 1316. Baseline lowered in the same PR per the ratchet rule
// above.
//
// Header unification (audit-2026-07 follow-up, no issue number): replaced
// the bespoke inline-styled `<h1>` (plus, for MetricsDashboard and the
// Audit dashboard, the wrapping flex row that combined the heading with the
// filter/action controls) on WorkspaceSettings, SystemSettings,
// UserProfileSettings, MetricsDashboard, CsvImport, DashboardViews and the
// Audit dashboard with `<PageHeader>`, matching the ~21 already-migrated
// artifact routes. Re-measured after that change: 1307.
//
// Issue #161 (inline-style ratchet reach) follow-up: moved the two worst
// offenders, `CsvImport.tsx` (59 inline `style={{...}}` blocks) and
// `NavigationShell/SidebarNavigation.tsx` (43 blocks), onto co-located CSS
// Modules (`CsvImport.module.css`, extended `SidebarNavigation.module.css`),
// eliminating both files' inline styles entirely (0 remaining in either).
// Genuinely stateful visuals (drag-over highlight, radio/nav-link/workspace
// selection, hover feedback, the optional-artifacts toggle knob) were
// expressed as a second, mutually-exclusive CSS class or a `:hover`/
// `:disabled` pseudo-class instead of JS-computed inline styles, so the
// associated `hoveredPath`/`hoveredButton`/`hoveredOptionId`/`hoveredHitId`
// state in SidebarNavigation was removed as dead code in the same change.
// Re-measured (whole `components/` tree, includes unrelated concurrent
// changes to other files present in the working tree at measurement time):
// 1091. Baseline lowered in the same PR per the ratchet rule above.
// Phase 6 / decision E2-D4 (Diagrams preview): `DiagramDetailView` no longer
// mounts an editable `<CanvasEditor>` in the overview's detail pane (its
// inline-styled sizing wrapper went with it) and its Mermaid preview box now
// shares the hoisted `previewBoxStyle` constant from `diagram-view-shared.ts`
// with the new canvas SVG preview instead of an inline object literal. One
// inline style was added back for the "canvas is still empty" hint.
// Re-measured after that change: 1090. Baseline lowered in the same PR per
// the ratchet rule above.
// Issue #344 (silent Requirement save failure): `RequirementForm`'s save-error
// banner moved from the bottom of the form up next to the Save button and now
// uses the hoisted `saveErrorStyle` constant instead of an inline object
// literal. Re-measured after that change: 1089. Baseline lowered in the same
// PR per the ratchet rule above.
//
// Issue #238 (Goals route remodel): the route's create form moved from a
// bare, fully inline-styled field stack in the detail pane into `<Dialog>` +
// `Goals.module.css` (`GoalFormDialog`), its hand-rolled empty/no-match
// blocks became `<EmptyState>`, its list rows became `<ArtifactRow>` via
// `WorkspaceTree`'s `renderRow` slot, and the page/detail-pane layout
// wrappers moved onto the same CSS Module. Re-measured after that change:
// 1070. Baseline lowered in the same PR per the ratchet rule above.
//
// Systemaudit 2026-08-27 AP-5 review follow-up (F1/F2): the AP-5 batch (5
// sub-batches, 117 files) added 10 new static `style={{...}}` literals across
// 4 files — `AdrForm.tsx` (+5, the ADR-Supersede-Flow panel), `ReviewsView.tsx`
// (+2, the queue's pagination row), `ArchiveConfirmDialog.tsx` (+2, the
// mandatory archive-reason field) and `MainGoalPanel.tsx` (+1, the mock-
// fallback hint) — pushing the count to 1078 and turning this test red. All
// 10 were hoisted onto named `React.CSSProperties` constants (module-level in
// `AdrForm.tsx`/`ReviewsView.tsx`/`MainGoalPanel.tsx`; the existing
// `Goals.module.css` `.label`/`.textarea` classes in `ArchiveConfirmDialog.tsx`,
// which already existed and additionally restores the `:focus-visible`
// outline the inline version had been suppressing).
//
// Re-measuring after that fix landed at 1068, not 1070 — 2 *below* this
// baseline, not exactly on it. Traced via `git diff HEAD -- frontend/src/
// components | grep 'style={{'`: the same AP-5 batch separately hoisted two
// unrelated static literals in `MetricsDashboard.tsx` (the "not computed"
// value span and the metric-value span, now `notComputedValueStyle`/
// `currentValueStyle`) onto named constants — a legitimate, independent
// reduction already present in the batch before this fix touched anything.
// Net effect: +10 (the 4 files above) - 2 (MetricsDashboard, pre-existing in
// the same batch) = +8 against the previous 1070 baseline, landing at 1078;
// undoing only the +10 this fix is scoped to correctly lands at 1068, not
// 1070. Restoring the two `MetricsDashboard.tsx` literals purely to hit the
// old baseline number would mean deliberately reintroducing static inline
// styles that were already correctly fixed — the opposite of what this
// ratchet exists to enforce. Baseline lowered to the genuinely measured
// value in the same change per the ratchet rule above.
//
// UI-consistency P2 (dashboard workspace-name truncation): `WorkspaceCard.tsx`
// moved the "currently active" pill out of the title row into a new, hoisted
// `META_ROW_STYLE` meta row shared with the terminology label, replacing that
// row's former inline object literal (-1). `DashboardViews.tsx` gained a
// workspace-name filter in the same change but adds none: it reuses the
// shared `ListToolbar` and hoists its own wrapper onto `SEARCH_ROW_STYLE`.
// Net -1 against origin/main's 1068.
//
// UI-consistency P1 (shared page header, issue #719): the Requirements and
// Architecture create dialogs replaced hand-rolled inline button styling with
// the shared `btn-primary`/`btn-secondary` classes (-4), and
// `ArchitectureEditors` lost the wrapper div whose inline width constraint
// moved into `PageHeader.module.css` (-1). `RequirementEditors` gained the
// two-literal page shell (flex column + SplitView host) that every other
// artifact route already uses (+2). Net -3 against origin/main's 1068.
//
// The P1 and P2 changes above were developed independently in the same working
// tree and each lowered this constant against origin/main's 1068 in isolation
// (P2 -> 1067, P1 -> 1065), unaware of the other. Both deltas are real and
// additive (they touch disjoint files), so the combined value is
// 1068 - 1 - 3 = 1064. Re-measured on the merged tree: 1064, matching the
// arithmetic exactly. Baseline lowered to the measured value per the ratchet
// rule above. The trace-link outdated-marking change landed in the same tree
// and contributes 0: its new "deleted artifact" badge and label in
// `TraceLinkPanel.tsx` pass the hoisted `outdatedBadgeStyle`/`outdatedLabelStyle`
// constants, which do not match this pattern.
//
// Badge-consistency pass (#674/#675): -1. `workspace-tree.tsx`'s hand-rolled
// level-badge `<span style={{...}}>` was replaced by the shared, neutral
// `<LevelBadge>` (#674). Its sibling `node.badge` span keeps its `style={{`
// and contributes 0 — it now spreads the shared `BADGE_BASE_STYLE` but still
// merges in the caller-supplied colour, so the literal remains. The three
// badge components themselves are also a net 0: `LevelBadge`/`VersionBadge`
// still have exactly one `style={{` each (their contents shrank to a spread
// plus the semantic overrides) and `StatusBadge` never had one. 1064 - 1 =
// 1063.
//
// A whole-tree measurement taken while this change was written came out far
// *below* 1063 and kept dropping between runs, so it was deliberately not
// used. Same situation as the P1/P2 note above: a large, independent
// CSS-module refactor of the artifact *forms* (`ArchitectureForm`, `AdrForm`,
// `IssueForm`, `NeedForm`, `RiskForm`, `TestCaseForm`, ...) was live in the
// same working tree and removing dozens of literals of its own. Those belong
// to that change, not this one.
//
// The isolated delta was therefore taken per-file the way the P1/P2 note
// prescribes — `git diff HEAD -- <file> | grep '^[+-].*style={{'` — over only
// the files this change touches. Result: `workspace-tree.tsx` +0/-1, and
// `LevelBadge.tsx`/`VersionBadge.tsx` +0/-0. Hence exactly -1, and 1063.
//
// Whichever of the two changes lands second will see a merge conflict on
// exactly this line. That is the intended outcome: it forces a re-measure on
// the settled tree instead of one change silently absorbing the other's
// reduction and leaving the ratchet pointing at a number nobody measured.
//
// Delete-flow + form-styling unification (#669/#670): -47, landing second in
// that shared tree and therefore re-measuring as instructed above rather than
// subtracting from origin/main. Breakdown, all verified file by file:
//   -19 `ArchitectureForm.tsx`  — full CSS-module migration (#669); this is
//        the concurrent refactor the note above already saw in the tree, now
//        actually part of this change
//    -3 `ArchitectureEditors.tsx` — the list-level delete dialog's hand-built
//        footer buttons + body replaced by the shared <ConfirmDialog> (#670)
//   -17 `TestCaseForm.tsx`      — full CSS-module migration (#669)
//    -4 `RequirementList.tsx`   — the inline two-step delete banner replaced
//        by <ConfirmDialog> (#670)
//    -1 each in `AdrForm.tsx` / `RiskForm.tsx` / `IssueForm.tsx` /
//        `NeedForm.tsx` — the inline "Löschen? Ja/Nein" confirm row's
//        `<span style={{...}}>` replaced by <ConfirmDialog> (#670). Their
//        header/field chrome is deliberately NOT migrated here (see the
//        report): those four keep their remaining inline styles.
// 1063 - 47 = 1016. Re-measured on the merged tree: 1016, matching exactly.
//
// UI-consistency PR8 (H-03/M-04/M-03/L-01/L-03/L-04 + #48): -1, from 1016 to
// 1015. Breakdown, measured per file off the diff stream (`git diff HEAD --
// <file> | grep -c '^[+-].*style={{'`) rather than off the tree, so a
// concurrent session's edits cannot be folded into this branch's number:
//   -1 `DashboardViews/DashboardViews.tsx` — the workspace-card grid's
//      literal hoisted to `WORKSPACE_GRID_STYLE` when L-03 added the grid's
//      closing rule to it.
//    0 `ArtifactDiff.tsx` (+5/-5), `WorkspaceSettings.tsx` (+1/-1) — existing
//      literals edited in place (wrap/overflow fixes, tab relocation), not
//      added or removed.
//    0 `BaselinesView.tsx` — the new #48 name field uses named constants
//      (`formLabelStyle`/`formInputStyle`/`formHintStyle`), so it adds none.
// 1016 - 1 = 1015. Re-measured on the tree: 1015, matching exactly.
//
// Task 20 (Issue rollout wave): -15, from 994 to 979. The deleted
// `IssueForm.tsx` (260-line hand-written form, same class as the deleted
// `RiskForm.tsx`, Task 19) is gone; `IssueArtifactForm.tsx` and
// `IssueEditors.tsx`'s edit add zero new `style={{` literals (`ArtifactForm`
// owns layout). Re-measured on the tree: 979, matching exactly.
//
// Task 21 (ADR rollout wave): -14, from 979 to 965, measured in isolation
// (only the ADR-wave files applied). Breakdown, counted with the same
// `style={{` regex the test itself uses, file by file:
//   -15 `AdrForm.tsx` (deleted) — carried both the hand-written
//        title/status/custom-fields/change-reason layout (now
//        `ArtifactForm`-owned, zero `style={{` literals) AND the
//        ADR-Supersede-Flow, which moved unchanged into
//        `AdrSupersedePanel.tsx` (0 `style={{` literals there — the
//        supersede UI never used inline styles).
//   +1 `AdrEditors.tsx` (10 → 11) — one added inline style.
//   0 `AdrArtifactForm.tsx` — zero `style={{` literals.
// 979 - 14 = 965. Re-measured on the isolated ADR-only tree: 965, matching
// exactly.
//
// Task 24 (ArchitectureElement rollout wave): 0 of its own, measured in
// isolation on its own tree at 949 — but that commit is a separate, parallel
// rollout wave and not part of this one. This file's constant reflects only
// the Task 21 (ADR) wave's isolated delta above (965); Task 24's own commit
// carries its own re-measured 949 in its own copy of this shared file.
//
// Task 23 fix round (StakeholderNeed R-1/R-2/S-1/S-2, this shared working
// tree): re-measured on the merged tree at the time of this fix round: 951 —
// reflects whatever combination of the Task 21/23/24 waves' concurrent edits
// to this shared file happened to be present at that moment, not an isolated
// per-wave delta (moving target per this round's own task brief; not
// re-derivable in isolation the way the entries above are).
//
// Task 24 fix round (R-1/R-2, this shared working tree, HEAD = 6a284f38 —
// Task 21/ADR already landed on top of Task 24/Architecture): re-ran the
// suite as-is and it was already green at 951, so no change was needed here.
// Still a moving target across the concurrently-landing Task 21/23/24 waves —
// needs one final re-measurement once all three are merged onto a settled
// tree, same caveat as the Task 23 entry above.
//
// Task 22 review round 1, S-3: the TestCase rollout wave (Task 22) had added
// 3 new inline literals to `TestCaseEditors.tsx` (the sibling
// CustomFieldsEditor section wrapper/heading + the "select a test case"
// placeholder — `TestCaseForm.module.css`, deleted in the same wave, used to
// supply this chrome), pushing the count to 954 and turning this test red.
// All 3 moved onto a new, minimal `TestCaseEditors.module.css`. Re-measured
// (fresh, not trusting the reviewer's or the prior round's number, per this
// fix round's instructions): 951 — back to the same value the Task 23/24
// entries above already recorded, confirming no other concurrent wave has
// touched this shared file since. Baseline held at the re-measured value per
// the ratchet rule above.
// Task 25 (last rollout wave): deleting `RequirementForm.tsx` (the biggest
// single style={{ contributor of any of the seven forms — full-page manual
// inline layout, no CSS module) and retiring the dead `attributeVisibility`/
// `EntityTypeProvider` wiring in `RequirementEditors.tsx` dropped the count
// from 951 to 924, the largest single drop of the whole rollout (as the plan
// predicted — Requirement carried the most style={{ literals of the seven).
// The restored `CustomFieldsEditor` sibling (parity fix, see
// `RequirementArtifactForm.tsx`'s docstring) uses CSS classes in
// `RequirementEditors.module.css`, not inline `style={{ }}` — same
// TestCaseEditors.module.css precedent (Task 22) — so the count holds at
// 924. Re-measured fresh immediately before recording, per the Task 23
// runbook note on this exact assertion flapping across concurrent
// orchestrator instances.
//
// Task 27 (remove the legacy field-configuration UI): -57, from 924 to 867.
// Six deleted files carried the drop — the workspace-wide field-definition
// admin section, the per-artifact value editor it fed, the read-only display
// table nothing imported any more, and the attribute-visibility admin panel
// (all four hand-styled with inline literals, all four calling REST endpoints
// retired in Task 9) — plus the `visibility` settings tab and the two mount
// sites in `GoalDetail.tsx` / `RequirementEditors.tsx`. Nothing was added.
// Re-measured fresh on the tree: 867, matching exactly. This was the
// attribute-definition branch's own isolated number, independent of the
// entries below (a different branch, sharing only the 1015 ancestor).
//
// Traceability-Semantik final review (2026-09-10), isolated on its own
// branch, also independent of the attribute-definition entries above (same
// 1015 ancestor, different deletion): -21 `TraceabilityView/TraceLinksForm.tsx`
// — deleted. Exported but never imported outside its own test file, and it
// filtered trace links on retired link-type literals, so it could not have
// worked any more even if it had been mounted. 1015 - 21 = 994, re-measured
// on that branch alone: 994.
//
// Merge of the two branches above (2026-09-10): both sets of deletions are
// now in the same tree, so neither 867 nor 994 alone is correct — re-measured
// fresh on the merged tree per this file's own stated rule (never compute
// deltas across concurrently-landing branches): 846, which also equals
// 867 - 21 since the two branches' deletions touched disjoint files.
//
// Attribut v3 WS3 (#937): `ArtifactId` was generalized onto the new
// `<RevealValue>` engine, which owns its styling via a CSS Module — the last
// inline `style={{...}}` literal in `shared/ArtifactId.tsx` is gone (-1), and
// the WS2 actor-field landing closed one more elsewhere. Re-measured on the
// tree: 844. Baseline lowered to the measured value per the ratchet rule above.
//
// Issue #954 (admin create dialogs onto the design system): -8. The hand-
// styled footer buttons of `CreateWorkspaceModal.tsx`, `SystemHealthDialog.tsx`
// and `TriLabelOverviewDialog.tsx`, the unstyled attribute-create buttons, and
// the workspace-admin triggers/delete-dialog buttons moved onto the shared
// `.btn-*` classes (height/radius now come from --btn-h-md/--radius-btn). Only
// buttons were touched; the remaining inline literals in those files (form
// fields, layout wrappers) are unchanged. Re-measured fresh: 836, matching.
//
// Issue #873 (pseudo-modal migration): -12. Removing the dead legacy
// `TestCases/TestcaseList.tsx` and the `RequirementsList/ModalDialogBase.tsx`
// pseudo-modal (the last two files still carrying hand-rolled overlay styling)
// drops the project-wide inline `style={{` count. Re-measured on the tree: 824.
// Baseline lowered to the measured value per the ratchet rule above.
//
// Bundle B5 #922/#802 (Need + Glossary create onto the shared Dialog): -6.
// `NeedList.tsx`'s inline create form is gone: its hand-rolled label/input/
// textarea/error/button literals moved onto the shared `fieldHints` classes
// (`.createLabel`/`.createInput`/`.fieldError`) and the canonical
// `btn-primary`/`btn-secondary` buttons, exactly like the other five dialog
// create flows; only the (unchanged) flex action row inside the form keeps a
// literal, because the E2E specs submit via `form button[type="submit"]`.
// `GlossaryView.tsx` contributes 0 (it already styled through its CSS module).
// Re-measured on the tree: 818. Baseline lowered to the measured value per the
// ratchet rule above.
//
// Issue #874 (bottom-sheet dialogs on smartphones) contributes exactly 0:
// the sheet is pure CSS in `Dialog.module.css`, the grabber is a
// `className`, and the two new hooks write custom properties through the
// CSSOM (`element.style.setProperty`) rather than through any `style={{`
// literal, which this pattern does not match.
//
// Badge consistency wave (#675): -6, from the clean `HEAD` value of 818 to 812.
// `git show HEAD:<file>` over every non-test `.tsx` under `components/` counts
// exactly 818, so the constant this wave inherited was accurate, not slack —
// which is also why both assertions below (`<=` and `===`) were green at HEAD.
// The delta was taken per file the way the P1/P2 entries above prescribe
// (`git diff -U0 -- <file> | grep '^[+-].*style={{'`) rather than off the
// shared tree, because a concurrent responsive-grid/Dialog wave is live in the
// same working tree:
//   -1 `shared/LevelBadge.tsx`     — the neutral badge `<span style={{...}}>`
//        became `<Badge variant="neutral" style={LEVEL_BADGE_OVERRIDES}>`; only
//        the semantic extras (wide tracking, hairline border) stay local.
//   -1 `shared/VersionBadge.tsx`   — same, with the current/superseded weight
//        override hoisted into `versionBadgeStyle(isCurrent)`.
//   -1 `shared/WorkspaceTree/workspace-tree.tsx` — the last hand-built badge
//        (`node.badge`, spreading `BADGE_BASE_STYLE` plus caller colours) is
//        now `<Badge variant="neutral" style={typeBadgeStyle(...)}>`. Its ramp
//        is a *type* channel, not a state, so it is not one of the five
//        variants — but the badge around it is no longer bespoke.
//   -2 `shared/TraceLinkPanel.tsx` — the two inline upstream/downstream count
//        pills (private `0.8rem`/`--radius-full` geometry plus a hand-copied
//        info colour pair) are now `<Badge variant="info">`.
//   -1 `Audit/audit-dashboard.tsx` — the affected-artifact id chip, likewise.
//    0 `components/shared/Badge.tsx` (new) — it merges base + variant through a
//        hoisted `const mergedStyle` and a `style={mergedStyle}` attribute, and
//        its docstring deliberately avoids writing the counted pattern, so the
//        new component adds no literal of its own.
//    0 `shared/StatusBadge.tsx` — it had no literal before or after; it now
//        delegates to `<Badge>` like the other two.
// The audit count/severity pills this wave migrated were already hoisted
// constants, so they contribute 0 here — the part of #675 they carry is the
// removal of a private variant→colour map, not a literal. #874 (bottom-sheet
// dialogs) contributes 0 as well; see the entry above.
//
// The *measured* value on this shared working tree is 811, not 812, because the
// concurrent responsive-grid wave above is carrying one further unstaged
// `style={{` removal in `MetricsDashboard.tsx` (a whole-file CSS-module
// migration, unrelated to badges). Per this file's rule for concurrently
// landing changes (see the P1/P2 and Task 23/24 entries above) the measured
// value is adopted here; if that wave is reverted rather than landed, this
// constant has to be re-measured — the badge wave's own isolated value is 812.
//
// Issue #926 (Requirements trace-link dialog migration): `ReqTraceLinkPanel`
// lost its legacy inline create `<form>` (the `<form>` wrapper, its submit
// error block and its button row all used inline `style={{...}}` literals) and
// gained the shared `CreateTraceLinkDialog` instead. The new #928 allocation
// block added by the same change uses hoisted `React.CSSProperties` constants
// only, so it contributes 0 and the net is a real reduction. Part 2 of the
// same change also moved `SimilarRequirementsPanel.tsx`'s hand-rolled inline
// primary button onto the canonical `btn-primary` class (-1). The
// design-system control-standard change (issue #986) then moved
// WorkspaceSettings' page-local layout onto `WorkspaceSettings.module.css` and
// the AppShell's route host onto `AppShell.module.css` (-21). Re-measured on
// the tree: 784. Baseline lowered to the measured value per the ratchet rule.
//
// Issue #876 (inline styles / hardcoded hex on tokens.css), bounded hotspot
// pass: -79, from the clean HEAD value of 784 to 705. Eight files were fully
// migrated off inline `style={{...}}` objects and hoisted style constants onto
// co-located CSS Modules — `NavigationShell/LoginPage.tsx` (-17),
// `NavigationShell/ErrorBoundary.tsx` (-3),
// `NavigationShell/CreateWorkspaceModal.tsx` (-1),
// `WorkspaceSettings/BackupRestoreSection.tsx` (-17),
// `WorkspaceSettings/WorkflowPermissionsSection.tsx` (-15),
// `WorkspaceSettings/PermissionsSection.tsx` (-14),
// `WorkspaceSettings/AiPromptsSection.tsx` (-8) and
// `WorkspaceSettings/LlmSettingsSection.tsx` (-4). Re-measured with this
// file's own scanner on the tree: 705, matching the arithmetic exactly.
//
// Issue #876 follow-up (2026-09-23): `TestRuns/TestRunDetailEditor.tsx`
// (29 literals + 1 hoisted constant) and `TestRuns/TestRunsList.tsx`
// (23 literals + 5 hoisted constants) migrated onto co-located CSS Modules,
// dropping both entries from the ESLint exemption list. Re-measured with this
// file's own scanner: 653, matching the arithmetic (705 - 52).
//
// Issue #876 Etappe 2 (2026-09-23): `BaselinesView/BaselinesView.tsx`
// (29 literals + 5 hoisted constants) and `ArtifactDiff/ArtifactDiff.tsx`
// (28 literals + 4 hoisted constants) migrated onto co-located CSS Modules
// (`BaselinesView.module.css` extended, new `ArtifactDiff.module.css`),
// dropping both entries from the ESLint exemption list. Re-measured with this
// file's own scanner: 596, matching the arithmetic (653 - 57).
//
// Issue #876 Etappe 3 (2026-09-23, branch `refactor/876-etappe3-inline-styles`):
// four more carriers were migrated onto co-located CSS Modules and dropped from
// the ESLint exemption list — `TraceabilityView/TraceabilityView.tsx` (25
// literals; `TraceabilityView.module.css` extended) and
// `ImpactView/ImpactView.tsx` (21 literals; `ImpactView.module.css` extended),
// plus `RequirementEditors/ReqTraceLinkPanel.tsx` (23 literals + 13 hoisted
// constants) and `UserProfileSettings/ApiKeysSection.tsx` (23 literals + 6
// hoisted constants) onto new co-located modules. This pass also finally
// covers `ReqTraceLinkPanel.tsx`, which the earlier pass had skipped because of
// the concurrent #318 work in the same tree. Re-measured with this file's own
// scanner: 504, matching the arithmetic (596 - 92).
//
// Etappe 3 bookkeeping (2026-09-23), all measured before/after with this file's
// own scanner: `(b)` hex in `.tsx` unchanged at 3 files / 17 occurrences (none
// of the four migrated files carried a raw hex literal — the earlier #568 pass
// had already moved `ReqTraceLinkPanel.tsx`'s AI-derive gradient onto the
// `--color-gradient-ai-*` tokens, so its remaining inline styles were
// token-only); `(b.1)` hex in CSS unchanged at 1 file / 203 occurrences; `(f)`
// primary fill unchanged at 29 — the new `--color-primary` fills in
// `TraceabilityView.module.css`, `ImpactView.module.css` and
// `ApiKeysSection.module.css` all use the `background-color` long-hand (same
// documented precedent as `LoginPage.module.css`/`BaselinesView.module.css`
// above), so the shorthand-only `PRIMARY_FILL_PATTERN` stays at 29.
//
// Issue #876 Etappe 4 (2026-09-23, branch
// `refactor/876-css-module-migration-etappe-4`): five more carriers were
// migrated onto co-located CSS Modules and dropped from the ESLint exemption
// list — `Audit/audit-dashboard.tsx` (20 literals + 30 hoisted
// constants/factories; new `audit-dashboard.module.css`),
// `shared/TraceLinkPanel.tsx` (19 literals + 3 hoisted constants; new
// `TraceLinkPanel.module.css`), `DiagramView/DiagramDetailView.tsx` (19
// literals; new `DiagramDetailView.module.css`), `Reviews/ReviewsView.tsx`
// (19 literals + 3 hoisted constants; new `ReviewsView.module.css`) and
// `IcdView/IcdView.tsx` (19 literals; new `IcdView.module.css`). Re-measured
// with this file's own scanner: 408, matching the arithmetic (504 - 96).
//
// Etappe 4 bookkeeping (2026-09-23), all measured before/after with this
// file's own scanner: `(b)` hex in `.tsx` unchanged at 3 files / 17
// occurrences (none of the five migrated files carried a raw hex literal —
// `shared/TraceLinkPanel.tsx`'s AI-derive gradient had already moved onto the
// `--color-gradient-ai-*` tokens in the #568 Phase 2 pass, so its remaining
// inline styles were token-only); `(b.1)` hex in CSS unchanged at 1 file / 203
// occurrences — `DiagramDetailView.module.css` drops the shared snippet's
// `var(--color-danger, #ef4444)` fallback rather than carrying the hex over;
// `(f)` primary fill unchanged at 29 — every new `--color-primary` fill
// (`audit-dashboard.module.css` refresh button, `DiagramDetailView.module.css`
// primary/toggle buttons, `IcdView.module.css` reload/submit buttons) uses the
// `background-color` long-hand (same documented precedent as
// BaselinesView.module.css above), so the shorthand-only `PRIMARY_FILL_PATTERN`
// stays at 29.
//
// Issue #876 Etappe 5 (2026-09-23, branch
// `refactor/css-modules-migration-etappe-5`): eight more carriers were migrated
// onto co-located CSS Modules and dropped from the ESLint exemption list —
// `MetricsDashboard/MetricsDashboard.tsx` (18 literals + 4 hoisted constants;
// existing `MetricsDashboard.module.css` extended),
// `ArchitectureEditors/ArchitectureEditors.tsx` (15 AST-visible literals; its
// 16th `style={{` lives only inside a comment and stays in the raw-text count;
// existing `ArchitectureEditors.module.css` extended),
// `SystemSettings/MismatchReviewTable.tsx` (14 literals + 5 hoisted constants;
// new `MismatchReviewTable.module.css`), `Goals/MainGoalPanel.tsx` (14 literals
// + 3 hoisted constants; existing `Goals.module.css` extended),
// `shared/CreateTraceLinkDialog/create-trace-link-dialog.tsx` (13 literals + 8
// hoisted constants; new `create-trace-link-dialog.module.css`),
// `shared/WorkspaceTree/workspace-tree.tsx` (12 literals; existing
// `workspace-tree.module.css` extended — its row `--tree-depth` and the
// virtualized list's measured height stay as computed-identifier `style` props,
// never object literals), `WorkflowStatusEditor/WorkflowStatusEditor.tsx` (13
// literals + 2 hoisted constants; new `WorkflowStatusEditor.module.css`) and
// `AdminDialog/SystemHealthDialog.tsx` (13 literals + 4 hoisted constants;
// existing `SystemHealthDialog.module.css` extended). Re-measured with this
// file's own scanner: 296, matching the arithmetic (408 - 112).
//
// Etappe 5 bookkeeping (2026-09-23), all measured before/after with this file's
// own scanner: `(b)` hex in `.tsx` unchanged at 3 files / 17 occurrences (none
// of the eight migrated files carried a raw hex literal — MetricsDashboard's
// tile palette had already moved onto the `--color-metric-*`/`--palette-*`
// tokens in the #568 checkpoint-4 pass, and `create-trace-link-dialog.tsx`'s
// selected-chip tint already used `--color-on-primary-rgb`); `(b.1)` hex in CSS
// unchanged at 1 file / 203 occurrences; `(f)` primary fill unchanged at 29 —
// every new CSS `--color-primary` fill (`MetricsDashboard.module.css` refresh
// button, `ArchitectureEditors.module.css` reload button,
// `create-trace-link-dialog.module.css` active tab + selected element row) uses
// the `background-color` long-hand (same documented precedent as
// BaselinesView.module.css above), so the shorthand-only `PRIMARY_FILL_PATTERN`
// stays at 29. MetricsDashboard's help-toggle fill is deliberately NOT in the
// CSS module: it stays inline as the `helpToggleStyle` computed identifier
// (documented FINDING), so the CSS-only scanner never sees it and it cannot
// contribute a `PRIMARY_FILL_PATTERN` hit.
//
// Raw-vs-AST reconciliation (unchanged gap of 3): the ratchet counts raw
// `style={{` text in every non-test `.tsx` under `components/` (296), while the
// ESLint rule sees only AST object-literal `style` attributes (293 across 49
// files). The difference is exactly the three `style={{` occurrences that exist
// only inside comments — `RequirementEditors/RequirementTreeNode.tsx`,
// `ArchitectureEditors/ArchitectureEditors.tsx` and
// `WorkspaceSettings/WorkspaceSettings.tsx`. ArchitectureEditors.tsx was
// migrated in this etappe but its comment hit remains, so the reconciliation is
// unchanged from Etappe 4.
//
// Deliberately NOT part of this pass — the issue's other named hotspots
// (`RequirementEditors/*`) are still open; the issue calls its 1.015 inline
// styles a ratchet target, not a big-bang, so this is one bounded slice.
// `ReqTraceLinkPanel.tsx` in particular was skipped because it is touched by
// the concurrent #318 work in the same working tree.
//
// Ratchet bookkeeping, all measured before/after with this file's scanner:
//   - `(b)` hex in `.tsx`: unchanged at 3 files / 17 occurrences. Every
//     remaining literal is genuinely unmigratable — `CanvasEditor.tsx` (15)
//     feeds Fabric.js Canvas2D `fillStyle`/`strokeStyle` and an
//     `<input type="color">`, which cannot resolve `var()`; `GraphEdge.tsx`
//     (1) has no collision-free primitive; `SidebarNavigation.tsx` (1) is the
//     documented `// issue #317` scanner false positive. No lowering possible
//     without breaking the canvas (explicitly out of bounds per #876).
//   - `(b.1)` hex in CSS: unchanged at 1 file / 203 occurrences — all of them
//     the `tokens.css` primitive layer, which is the intentional bottom of the
//     two-layer token architecture and never a migration target.
//   - `(f)` primary fill: unchanged at 29. The #876 follow-up's migrated
//     `TestRunDetailEditor.module.css` (`.btnPrimary`) and
//     `TestRunsList.module.css` (`.submitBtn`) do keep their page-local primary
//     buttons, but via the `background-color` long-hand — the same documented
//     precedent as `LoginPage.module.css`'s decorative `.brandDot` (see its own
//     comment). `PRIMARY_FILL_PATTERN` matches the `background:` shorthand
//     only, so those two do not move this ceiling: the count stays 29 for regex
//     reasons, not because the duplication is gone. "Normalising" their
//     long-hands to `background:` would drive `(f)` to 31.
//
// Etappe 2 bookkeeping (2026-09-23), all measured before/after with this file's
// own scanner: `(b)` hex in `.tsx` unchanged at 3 files / 17 occurrences
// (neither migrated file carried a raw hex literal — ArtifactDiff's diff
// colours already moved onto `--color-diff-*` tokens in the multi-palette
// Phase 2, Checkpoint 3 pass); `(b.1)` hex in CSS unchanged at 1 file / 203
// occurrences; `(f)` primary fill unchanged at 29 — the two `--color-primary`
// fills in `BaselinesView.module.css` use the `background-color` long-hand
// (same documented precedent as `LoginPage.module.css`/`TestRunsList.module.css`
// above), and `ArtifactDiff.module.css` declares none.
//
// Issue #876 Etappe 6 (2026-09-23, branch
// `refactor/css-modules-migration-etappe-6`): twelve more carriers were
// migrated onto co-located CSS Modules and dropped from the ESLint exemption
// list — the six editor routes
// `RequirementEditors/RequirementEditors.tsx` (11 literals + 1 dynamic;
// existing `RequirementEditors.module.css` extended),
// `IssueEditors/IssueEditors.tsx` (11 literals; new `IssueEditors.module.css`),
// `NeedsEditors/NeedsEditors.tsx` (10 literals + 1 dynamic; new
// `NeedsEditors.module.css`), `RiskEditors/RiskEditors.tsx` (11 literals; new
// `RiskEditors.module.css`), `AdrEditors/AdrEditors.tsx` (11 literals; new
// `AdrEditors.module.css`) and `TestCaseEditors/TestCaseEditors.tsx` (10
// literals; existing `TestCaseEditors.module.css` extended), plus
// `IcdView/SimilarIcdsPanel.tsx` (11 literals + 1 dynamic; new
// `SimilarIcdsPanel.module.css`),
// `RequirementEditors/SimilarRequirementsPanel.tsx` (11 literals; new
// `SimilarRequirementsPanel.module.css`),
// `RequirementEditors/TraceabilityPanel.tsx` (10 literals + 1 dynamic; new
// `TraceabilityPanel.module.css`), `DashboardViews/WorkspaceCard.tsx` (10
// literals + 1 dynamic + 5 hoisted constants; new `WorkspaceCard.module.css`),
// `SystemSettings/WorkspaceAdminSection.tsx` (10 literals + 2 dynamic + 6
// hoisted constants; new `WorkspaceAdminSection.module.css`) and
// `UserProfileSettings/UserProfileSettings.tsx` (8 literals + 2 dynamic + 1
// hoisted constant; new `UserProfileSettings.module.css`). Re-measured with
// this file's own scanner: 163, matching the arithmetic (296 - 133).
//
// Etappe 6 bookkeeping (2026-09-23), all measured before/after with this file's
// own scanner: `(b)` hex in `.tsx` unchanged at 3 files / 17 occurrences (none
// of the twelve migrated files carried a raw hex literal); `(b.1)` hex in CSS
// unchanged at 1 file / 203 occurrences; `(f)` primary fill unchanged at 29 —
// `SimilarIcdsPanel.module.css`'s "Find Similar" button is the only new
// `--color-primary` fill and it uses the `background-color` long-hand (same
// documented precedent as `BaselinesView.module.css` above), so the
// shorthand-only `PRIMARY_FILL_PATTERN` stays at 29. The `--color-primary`
// references in `WorkspaceCard.module.css` (border + stat value) and
// `RequirementEditors.module.css` are `border`/`color` declarations, never a
// `background:` fill, so they cannot move `(f)` either.
//
// Raw-vs-AST reconciliation (unchanged gap of 3): the ratchet counts raw
// `style={{` text in every non-test `.tsx` under `components/` (163), while the
// ESLint rule sees only AST object-literal `style` attributes (160 across 37
// files). The difference is exactly the three `style={{` occurrences that exist
// only inside comments — `RequirementEditors/RequirementTreeNode.tsx`,
// `ArchitectureEditors/ArchitectureEditors.tsx` and
// `WorkspaceSettings/WorkspaceSettings.tsx` — unchanged across Etappen 5 and 6.
//
// Etappe 7 bookkeeping (2026-09-23, branch `refactor/876-etappe7-inline-styles`),
// all three batches measured with this file's own scanner. Batch 1 migrated 12
// carriers, batch 2 another 12, batch 3 (final) the last 14 — including the two
// files that had stayed exempt because their remaining declarations are pinned
// by `toHaveStyle`/`getComputedStyle` assertions (`SplitView/SplitView.tsx` and
// `shared/PageHeader.tsx`). Both were resolved with the documented
// hoisted-identifier pattern (a `React.CSSProperties` constant applied as
// `style={identifier}`), which the ESLint rule does not flag because it only
// reports an object literal directly inside the attribute. With those two
// files migrated, `eslint-rules/legacy-static-inline-style-files.js` is EMPTY
// and the rule guards all of `src` with no exemptions.
//
// The raw-text count is now 3, and all three are inside comments (verified by
// `rg` over `components/`): `ArchitectureEditors/ArchitectureEditors.tsx`
// (line 725), `RequirementEditors/RequirementTreeNode.tsx` (line 82) and
// `WorkspaceSettings/WorkspaceSettings.tsx` (line 21). Batch 3 had produced a
// fourth comment-only hit in `SplitView/SplitView.tsx` (its own explanatory
// comment); that wording was reworded to "inline style-object literals", which
// conveys the same thing and no longer contains the raw two-opening-braces
// text, so the historical raw-vs-AST gap of 3 is restored. The ESLint rule's
// AST-visible count under `components/` is 0. `STYLE_BRACE_BASELINE` was
// lowered 163 -> 3 (measured, monotonic: it is an exact-equality assertion).
const STYLE_BRACE_PATTERN = /style=\{\{/g;
const STYLE_BRACE_BASELINE = 3;

// --- (b) Hex color literals in .tsx files (project-wide, no test files) ---
//
// Plan baseline: 145 occurrences in 29 files.
//
// CORRECTION (post-review, see task-7.4-report.md "Fix" section): an
// earlier revision of this file counted 152 occurrences in 48 files using
// a naive full-text `text.match(pattern)` scan. That count was WRONG, not
// just a methodology drift from the plan: `/#[0-9a-fA-F]{3,8}/` also
// matches decimal GitHub issue references in comments (e.g. `// #135`,
// `* ...(issue #173):`), because digits 0-9 are valid hex characters. 15 of
// those 48 files (e.g. App.tsx, LoginPage.tsx, StatusBadge.tsx) contained
// ONLY such comment references and zero real hex colors.
//
// Fixed by skipping comment lines (see countNonCommentOccurrences above),
// mirroring how the backend counterpart skips `#`-prefixed comment lines.
// Actually measured with the fix, whole frontend/src, `.tsx`, excluding
// `*.test.tsx`: 135 occurrences in 36 files. This is close to the plan's
// 145/29 — the small remaining gap is plausible normal drift between the
// plan's 2026-08-01 measurement and now, not a counting bug (spot-checked:
// every remaining match is a real hex color in a style/color context).
//
// Task 1.6 removed the hardcoded hex palette from `TestRuns.tsx`'s local
// `StatusBadge` (`#3b82f6`, `#22c55e`, `#ef4444`, `#eab308`, `#64748b`) and
// the `rgba(...)`/`var(--color-warning, #f59e0b)` fallbacks in
// `WorkspaceSettings/DefaultStatusBadge.tsx`. Re-measured: 128 occurrences
// in 35 files. Baseline lowered in the same PR per the ratchet rule above.
//
// 2026-08-19 (CI fix): `countNonCommentOccurrences` didn't strip JSX-style
// `{/* ... */}` block comments (see the function's docstring above), so
// GitHub issue references inside them — e.g. `{/* #340: ... */}` in
// `NeedList.tsx`, `NavigationShell.tsx`, `PageHeader.tsx`,
// `DeriveRequirementForm.tsx` — were miscounted as hex color literals. That
// inflated the true baseline from 35/128 to 36/120 and made CI flaky-red on
// every branch. Fixed the scanner; re-measured on the corrected logic:
// 27 files / 90 occurrences. Baseline lowered in the same change per the
// ratchet rule above — every remaining match is a real hex literal.
//
// Multi-palette theming Phase 2, Checkpoint 1 (2026-08-21,
// docs/superpowers/plans/2026-08-21-multi-palette-theming-phase2.md):
// migrated `shared/WorkspaceTree/workspace-tree.tsx` (L0/L1/L3/L4 of the
// LEVEL_BADGE_COLORS ramp onto the new `--color-level-l0/l1/l3/l4` tokens),
// `shared/TraceLinkPanel.tsx` (the "Ableiten" button's gradient onto the new
// `--color-gradient-ai-start`/`-end` tokens) and
// `shared/CreateTraceLinkDialog/create-trace-link-dialog.tsx` (the selected
// badge's `#fff` text color onto the existing `--color-on-primary` token).
// `workspace-tree.tsx`'s L2 (cyan, `#06B6D4`) was intentionally left as a
// raw hex literal — no existing `--palette-*` primitive is a close match
// (nearest, emerald-400, is a visibly different hue) — see the checkpoint-1
// report for the color-distance analysis. Re-measured: 25 files / 83
// occurrences. Baseline lowered in the same change per the ratchet rule
// above.
//
// Multi-palette theming Phase 2, Checkpoint 2 (2026-08-21,
// docs/superpowers/plans/2026-08-21-multi-palette-theming-phase2.md):
// migrated `WorkflowEditor/TransitionEdge.tsx` (both edge-stroke colors) and
// 4 of 5 hex values in `DiagramGraphEditor/GraphEdge.tsx` (flow/association/
// dependency edge-type colors + the active-state stroke) onto new,
// deliberately theme-independent `--color-diagram-edge-*` tokens — both
// files previously kept raw hex by hand, citing an SVG-stroke CSS-custom-
// property resolution concern that did not hold up on investigation (see
// tokens.css's comment); the tokens are frozen at the same value in both
// themes regardless, so the rendered result is unchanged either way, but
// this substitution is flagged as worth a manual visual check.
// `GraphEdge.tsx`'s "containment" edge type (`#64748b`) had no
// `--palette-*` primitive close enough without colliding with the
// "association" edge's color and was left as raw hex.
// `canvas/CanvasEditor.tsx` (15 occurrences) was investigated and
// deliberately NOT migrated: every one of its hex values is consumed by
// Fabric.js as Canvas 2D `fillStyle`/`strokeStyle` (which does not resolve
// CSS custom properties — a `var(...)` string is simply an invalid color to
// the Canvas 2D API) and/or an `<input type="color">` value (which requires a
// literal `#rrggbb` string per the HTML spec), so replacing them with
// `var()` references would have broken the actual canvas rendering, not
// been a pure refactor — see the checkpoint-2 report.
// `CanvasEditor.module.css` (4 occurrences) and `WorkflowEditor.module.css`
// (5 occurrences) were fully migrated onto existing tokens
// (`--color-on-primary`, `--color-danger`) and one new one
// (`--color-danger-dark`, added to tokens.css) — see the CSS baseline
// comment below.
// Re-measured (script mirroring this file's own collectNonTestTsxFiles/
// countNonCommentOccurrences logic exactly): 24 files / 77 occurrences.
// Baseline lowered in the same change per the ratchet rule above.
//
// Multi-palette theming Phase 2, Checkpoint 3 (2026-08-21,
// docs/superpowers/plans/2026-08-21-multi-palette-theming-phase2.md):
// migrated all 8 requirement/architecture/traceability/test-run editor
// files this checkpoint targeted. `ArtifactDiff.tsx`'s STATUS_STYLES
// (added/removed/modified/unchanged) plus its error and note banners (12
// occurrences) moved onto new `--color-diff-*` tokens — exact-value
// primitive matches except `-added-text` (~5.2% RGB distance, closest
// primitive already used for the same role elsewhere). `TestRunDetailEditor.tsx`'s
// result-summary tile colors (3) moved onto new `--color-summary-*`
// tokens — `-failed` exact, `-passed` and `-notrun` are closest-primitive
// matches (~9.3%/~12.1% distance) flagged as lower-confidence judgment
// calls in the checkpoint-3 report. `RequirementList.tsx`'s
// `getTypeColor` ramp (4) moved onto new `--color-reqtype-*` tokens —
// `-syreq`/`-featurereq` exact, `-usecase`/`-default` closest-primitive
// matches (~6.8%/~11.3%). `ReqTraceLinkPanel.tsx`'s AI-derive gradient (2)
// reused the existing `--color-gradient-ai-start`/`-end` tokens from
// Checkpoint 1 (identical source value, previously flagged as a known
// duplicate in that checkpoint's report). `ArchitectureEditors.tsx`'s two
// `#ffffff` button-text spots (one on a `--color-primary` background, one
// on `--color-danger`) both reused the existing `--color-on-primary`
// token — confirmed against `WorkflowEditor.module.css`'s `.btnPrimary`/
// `.btnDanger` pairing, which already uses `--color-on-primary` as the
// text color for both button variants, so this isn't a new convention.
// `TraceLinksForm.tsx` and `TraceabilityView.tsx` each carried an
// identical link-type pill (`background: "#eef", color: "#2c5282"`, 2
// occurrences each); both moved onto new, shared `--color-linktype-badge-*`
// tokens — `-text` exact, `-bg` a closest-primitive match (~3.6%).
// `PermissionMatrixEditor.tsx`'s single occurrence was a raw-hex fallback
// value tacked onto an existing --color-success reference — not a real
// color choice, since --color-success is always defined; the fallback was
// simply dropped. All new tokens are
// declared identically in both theme blocks (frozen), matching every prior
// checkpoint's pattern for hex values that were hardcoded regardless of
// theme before migration. Re-measured (same script as above): 16 files /
// 49 occurrences. Baseline lowered in the same change per the ratchet rule
// above.
//
// Multi-palette theming Phase 2, Checkpoint 4 — final checkpoint of the plan
// (2026-08-21, docs/superpowers/plans/2026-08-21-multi-palette-theming-phase2.md):
// migrated the 14 settings/admin/dashboard files this checkpoint targeted.
// The large majority (WorkspaceAdminSection.tsx 6, EnforcementModePanel.tsx
// 5, SystemHealthDialog.tsx 3, ApiKeysSection.tsx 2, CreateWorkspaceModal.tsx
// 1, PermissionDefaultsTab.tsx 1, BackupRestoreSection.tsx 1,
// WorkspaceSettings.tsx 1, plus 2 of MetricsDashboard.tsx's 6) turned out to
// be `var(--color-success/-warning/-danger, #hexfallback)` CSS `var()`
// fallback values, not real color choices — since all three tokens are
// unconditionally defined in both `tokens.css` theme blocks, the fallback is
// dead code regardless of its value (same finding as checkpoint 3's
// `PermissionMatrixEditor.tsx`, generalized here across many more call
// sites); every fallback was simply dropped, including
// `CreateWorkspaceModal.tsx`'s (whose fallback hex, `#f87171`, didn't even
// match either theme's actual `--color-danger` value — still provably dead
// code either way). `MetricsDashboard.tsx`'s remaining 4 occurrences
// (STATUS_COLORS healthy/warning/critical/neutral) were real, hardcoded-
// regardless-of-theme color choices moved onto new `--color-metric-*`
// tokens — `-healthy`/`-warning`/`-critical` are exact primitive matches
// (incidentally the same primitives as checkpoint 3's
// `--color-summary-passed`/`-failed`, kept as separate tokens since the
// semantic domain differs); `-neutral` is a closest-primitive match (~11.3%,
// gray-600, same primitive AND same distance as checkpoint 3's
// `-notrun`/`-default` — an earlier draft of this comment said ~7.4% here,
// which was actually ErrorBoundary.tsx's distance below, copy-pasted by
// mistake; corrected in post-commit review).
// The legacy attribute-visibility admin panel's 3 (file since deleted in
// Task 27) and `BaselinesView.tsx`'s 1 `#ffffff`
// button/banner-text-on-colored-background spots reused the existing
// `--color-on-primary` token (established convention from checkpoint 3).
// `ErrorBoundary.tsx`'s crash-fallback message color (`#666`, the file uses
// no other design tokens either, being the top-level crash fallback) moved
// onto a new `--color-errorboundary-text` token (~7.4%, gray-600 again).
// `global.css`'s 4 occurrences: 3 `#ffffff` button-text-on-primary spots
// (`.btn-primary`, `.btn-danger:hover`, `.btn-tab[aria-selected="true"]`)
// reused `--color-on-primary`; the `a:hover` color (`#818cf8`, commented
// "Indigo 400" in the source) moved onto a new `--color-link-hover` token
// (exact match, kept distinct from `--color-focus` despite the same
// dark-theme value — different UI role, link hover vs. focus ring).
// `MermaidEditor.module.css`'s `.errorBanner` background (`#fef2f2`) moved
// onto a new `--color-danger-banner-bg` token — **white**, not rose-100
// (post-commit review caught this): the banner already has 3 independent
// error signals (red border, red text, an error icon), so the background is
// a decorative 4th cue, not load-bearing, meaning distance/accessibility
// should decide, not hue. White is closer by RGB distance (~4.2% vs.
// rose-100's ~8.6%) and keeps the light-theme banner text
// (`var(--color-danger)` = red-600) at 4.83:1 contrast, passing WCAG AA's
// 4.5:1 minimum; rose-100 drops that same pairing to 3.66:1, failing AA.
// Contrast-audit follow-up (#140/#161 blast-radius analysis, 2026-08-28):
// `workspace-tree.tsx`'s L2 level badge (`#06B6D4`, checkpoint 1's only
// remaining migratable `.tsx` hex literal) moved onto a new
// `--color-level-l2` token backed by a new `--palette-cyan-500` primitive
// (exact value, no hue change — see tokens.css's own comment for why this
// was previously left as raw hex). That is why the count dropped 18 -> 17 in
// that change; the file contributes 0 today.
//
// `GraphEdge.tsx`'s "containment" edge color (`#64748b`) was re-verified
// per this checkpoint's task brief rather than assumed unmigratable: still
// no `--palette-*` primitive close enough without visually colliding with
// the "association" edge's slate-600 (both slate-600 and the next-closest
// candidate, gray-600, render as near-identical grays, ~12.1-12.3% distant
// either way) — checkpoint 2's original judgment holds, left as raw hex.
// Issue #2585 corrected the two stale claims in this paragraph: the file is
// `components/DiagramGraphEditor/GraphEdge.tsx` (the `DiagramView/` path named
// here no longer exists — the graph editor was moved out of it), and the
// `SidebarNavigation.tsx` "occurrence" is gone rather than tolerated: it was
// never a color, it was the issue number in `group: NavGroupId; // issue #317`
// — a TRAILING `//` comment, which `countNonCommentOccurrences` used to skip
// only when the line *started* with `//`. The scanner now strips trailing line
// comments too (see `stripLineComments`), so that false positive is fixed at
// the cause and the baseline drops with it. `CanvasEditor.tsx` (13, was 15 —
// two of its swatches have since moved onto tokens) remains genuinely
// unmigratable (Fabric.js/`<input type="color">`). `workspace-tree.tsx` (1,
// checkpoint 1) is unchanged.
// Re-measured with the corrected scanner over `src/**/*.tsx` (excluding tests):
// 2 files / 14 occurrences — `GraphEdge.tsx` (1) and `CanvasEditor.tsx` (13).
// Baseline lowered in the same change per the ratchet rule above.
const HEX_LITERAL_PATTERN = /#[0-9a-fA-F]{3,8}/g;
const HEX_LITERAL_OCCURRENCE_BASELINE = 14;
const HEX_LITERAL_FILE_BASELINE = 2;

// --- (b.1) Hex color literals in .css / .module.css files (project-wide) ---
//
// Tracked separately from (b) since CSS files were not scanned initially and
// the baseline was only established for .tsx files. CSS files (both .css and
// .module.css) are now included in the hex-literal ratchet to prevent new
// hardcoded colors being introduced via stylesheets.
//
// Initial measurement (2026-08-04, extending the scanner from .tsx to CSS):
// 66 occurrences in 6 files (EmptyState.module.css, WorkflowEditor.module.css,
// CanvasEditor.module.css, MermaidEditor.module.css, global.css, tokens.css).
// This baseline is applied with the same monotonic non-increasing ratchet
// principle as the .tsx baseline above.
//
// Task 8.1 (theming split, UI concept ch. 8.6) rewrote `tokens.css` into a
// primitive layer (`--palette-*`, the only place raw values may live) and a
// semantic layer (`--color-*`, `var(--palette-*)` references only). Raw
// values that appeared once per theme are now declared once in the shared
// primitive pool, so tokens.css dropped 51 -> 40 occurrences and the total
// went 66 -> 55 across the same 6 files. Baseline lowered in the same PR per
// the ratchet rule above.
//
// Multi-palette theming Phase 2, Checkpoint 2 (2026-08-21, see the .tsx
// baseline comment above for the full writeup): fully migrated
// `CanvasEditor.module.css` (the `.swatchTransparent` "no fill" diagonal
// stripe, 2 white stops onto `--color-on-primary`, 2 red stops onto
// `--color-danger`) and `WorkflowEditor.module.css` (4 `#ffffff` button-
// text-on-primary spots onto `--color-on-primary`, 1 `.btnDanger:hover`
// `#dc2626` onto the new `--color-danger-dark`, added to tokens.css's
// semantic block referencing the existing `--palette-red-600` primitive) —
// 0 raw hex remaining in either file. Re-measured with the same script used
// for the .tsx baseline: 3 files / 45 occurrences. Also newly confirmed
// (unrelated to this checkpoint's edits): `EmptyState.module.css`, one of
// the 6 files this baseline's history names, already had 0 raw hex before
// this checkpoint started — a harmless pre-existing drift the `<=`-based
// ratchet always tolerated silently; not treated as part of this
// checkpoint's delta. Baseline lowered in the same change per the ratchet
// rule above.
//
// Multi-palette theming Phase 2, Checkpoint 4 — final checkpoint of the plan
// (2026-08-21, see the .tsx baseline comment above for the full writeup):
// fully migrated `global.css` (3 `#ffffff` button-text-on-primary spots onto
// the existing `--color-on-primary` token; the `a:hover` `#818cf8` onto a
// new `--color-link-hover` token) and `MermaidEditor.module.css` (the
// `.errorBanner` background `#fef2f2` onto a new `--color-danger-banner-bg`
// token) — 0 raw hex remaining in either file. `tokens.css`'s own ~40
// primitive-layer hex values are, as throughout this whole plan, excluded
// from every checkpoint by design (UI concept ch. 8.6 — they are the
// intentional, permanent bottom of the two-layer token architecture, not a
// migration target). Re-measured with the same script used for the .tsx
// baseline: 1 file / 40 occurrences — every non-`tokens.css` CSS hex literal
// in the project is now gone, closing out the plan's CSS scope. Baseline
// lowered in the same change per the ratchet rule above.
//
// #568 Phase 3 Task 1 (2026-08-21): this baseline's "40" was, in hindsight,
// only ever a coincidental snapshot of tokens.css's primitive-layer size at
// Phase 2's close, not an intentional cap on it — the two-layer architecture
// (UI concept ch. 8.6) explicitly allows the primitive block to keep growing
// forever as more themes are added, since that's the one place raw hex is
// supposed to live. Adding bauhaus/nordic/sepia's ~50 primitives each is
// correct, expected growth, not a leak — re-measured with the same script:
// still 1 file (only tokens.css has any raw hex anywhere in the project),
// 197 occurrences. Baseline RAISED here, deliberately, for exactly this one
// reason — the monotonic-only rule this file states above still holds for
// every other CSS file (there are none left) and would still catch a real
// leak (a second file appearing, or tokens.css's SEMANTIC blocks gaining raw
// hex, which the primitive-only exemption above does not cover).
//
// Multi-artifact-interview plan Task 9 (2026-08-25): +3 primitive-layer
// entries (--palette-teal-500/-orange-500/-rose-500), same rationale as the
// raise above — the artifact-type color ramp needs distinct families that
// did not exist yet. Still 1 file; semantic blocks untouched.
//
// Contrast-audit follow-up (#140/#161 blast-radius analysis, 2026-08-28):
// +3 more primitive-layer entries — `--palette-bauhaus-terracotta-650` (new
// WCAG-AA-safe danger rung, see its own tokens.css comment), `--palette-
// cyan-500` (workspace-tree.tsx's L2 badge, see the .tsx baseline comment
// above) and `--palette-gray-500` (MetricsDashboard.tsx's neutral-tile bg).
// Same raise rationale as above — primitive-layer growth is expected, not a
// leak; every accompanying `-rgb` triplet added in the same change is a
// plain number list, not a hex literal, and does not affect this count.
// Re-measured: still 1 file, 203 occurrences. Semantic blocks untouched.
const HEX_LITERAL_CSS_OCCURRENCE_BASELINE = 203;
const HEX_LITERAL_CSS_FILE_BASELINE = 1;

// --- (c) Duplicate tree implementations ------------------------------------
//
// Plan baseline: 3 (WorkspaceTree, DecompositionTree, RequirementTreeNode),
// with a target of 1 after Phase 4. Actually measured: 4 — `GoalsTree.tsx`
// was added under `components/Goals/` after the plan's 2026-08-01
// measurement (Goal/MainGoal traceability work, see commit 3c71b8a6) and
// was not yet accounted for. This fixed list is a deliberate implementation
// choice (not mandated by the task brief) rather than a naming heuristic,
// since generic name matching (e.g. "*tree*") also matches unrelated files
// (TraceSpine, ListToolbar, ArtifactId, etc.) whose basenames merely
// contain the substring "tree" without being tree implementations.
//
// Task 4.2: `DecompositionTree.tsx` was removed as confirmed dead code — it
// had zero consumers (the live Architecture tree in `ArchitectureEditors.tsx`
// renders `WorkspaceTree` directly and explicitly opted out of drag-and-drop
// reparenting on 2026-07-13; `architectureApi.reparent()`, the API it was
// built to drive, was never called from anywhere in the frontend). Measured
// again after the deletion: 3. Baseline lowered in the same PR per the
// ratchet rule above.
//
// Task 4.3: investigated `RequirementTreeNode.tsx` as the next migration
// target (plan's stated goal: 1 tree implementation after Phase 4). Unlike
// `DecompositionTree`, it is NOT dead code — it is live in
// `ReqTraceLinkPanel.tsx`. It was also found NOT to be an accidental
// duplicate of the artifact-tree pattern this gate exists to catch: it is a
// lazy, per-node-fetching explorer over the `derives-from`/`derived-by`
// trace-link graph (async fetch on expand, `MAX_DEPTH` cycle guard, two
// independently-labeled Parent/Child groups per node), not a rendering of a
// known-upfront artifact list — it cannot be expressed through
// `WorkspaceTree`'s synchronous flat-`nodes[]`/single-`parentId` contract
// without either an eager-fetch behavior change or a new lazy-loading /
// multi-group `WorkspaceTree` API (see `docs/UI_KONZEPT.md` §16.3,
// "Dokumentierte Ausnahmen vom Standard" — `RequirementTreeNode.tsx` entry,
// Task 4.3). It was therefore removed from this gate's tracked list: this
// gate exists to catch accidental duplication of the artifact-tree pattern,
// not to flag a deliberately different, permanently-exempt UI pattern.
// Baseline lowered 3 -> 2 in the same PR per the ratchet rule above.
//
// Do NOT "fix" this by re-adding `RequirementTreeNode.tsx` here or by
// force-migrating it onto `WorkspaceTree` — read the §16.3 exception entry
// first; the mismatch is structural (lazy graph explorer vs. eager flat
// tree), not a naming coincidence.
//
// Follow-up investigation (post-Phase-4, on user request): re-checked
// `GoalsTree.tsx` against this gate's own purpose ("catch accidental
// duplication of the artifact-tree rendering pattern"). It is not a
// duplicate — it is a thin, page-local adapter that filters/sorts `Goal[]`
// into `WorkspaceTreeNode[]` and renders exactly one `<WorkspaceTree>`
// (`Goals/GoalsTree.tsx:146-155`), structurally identical to
// `NeedList.tsx`/`RequirementList.tsx`, neither of which is (correctly)
// tracked here. It contains zero tree-rendering logic of its own (no
// indent/expand-collapse/selection code — all of that lives in
// `WorkspaceTree`). Removed from the tracked list as a false positive left
// over from before Goals was rebuilt onto `WorkspaceTree`; baseline lowered
// 2 -> 1, leaving only the primitive itself. `WorkspaceTree` is the target,
// not a duplicate of itself — this gate's "0 remaining" state is now `1`,
// i.e. exactly the primitive, correctly never removable.
//
// Task 4.4 (virtualization ratchet): investigated `ImpactView.tsx`'s local
// `ArtifactTreeNode` as a candidate for the same `WorkspaceTree` migration
// AdrList/RiskList/IssueList/TestCaseList got in this task (see those
// files' `renderRow` wiring). Never added here in the first place, and for
// the same reason `RequirementTreeNode.tsx` was removed above: it is
// structurally identical (lazy per-node `tracelinksApi.listForArtifact`
// fetch on expand, path-based cycle guard, `MAX_DEPTH` cap) but with *more*
// grouping — children are grouped dynamically by `direction:link_type`
// (`groupEdges()`), an arbitrary number of named sub-groups per node, vs.
// `RequirementTreeNode`'s fixed two (Parents/Children). `WorkspaceTree`'s
// synchronous flat-`nodes[]` contract cannot represent either the lazy
// fetch or the dynamic multi-group children. See §16.3 exception entry
// (`ImpactView/ImpactView.tsx`, Task 4.4) for the full writeup. Do NOT "fix"
// this by force-migrating `ArtifactTreeNode` onto `WorkspaceTree` — same
// structural mismatch as `RequirementTreeNode`, not an oversight.
const KNOWN_TREE_IMPLEMENTATIONS = [
  join(COMPONENTS_DIR, "shared", "WorkspaceTree", "workspace-tree.tsx"),
];
const TREE_IMPLEMENTATION_BASELINE = 1;

// --- (d) Duplicate status-badge implementations ----------------------------
//
// Plan baseline: 3, target 1 after Task 1.6. Task 1.6 folded
// `TestRuns/StatusBadge.tsx` into `shared/StatusBadge` as a label/variant
// call (test-run execution states are a different semantic domain from
// artifact workflow status but render through the same tokens, so the
// honest outcome is a variant of the one component, not a second one — see
// the task-1.6-brief risk note). `WorkspaceSettings/DefaultStatusBadge.tsx`
// now also delegates its actual badge markup to `shared/StatusBadge`
// (status/label/badgeVariant translation only); it stays as its own file
// because it keeps a distinct public API (isCustomized/hasSource) plus the
// co-located `ResetToDefaultButton`, but it renders no badge markup itself
// anymore. Baseline lowered to 1 in the same PR per the ratchet rule above.
const KNOWN_STATUS_BADGE_IMPLEMENTATIONS = [join(COMPONENTS_DIR, "shared", "StatusBadge.tsx")];
const STATUS_BADGE_IMPLEMENTATION_BASELINE = 1;

// --- (d2) Duplicate level-badge implementations (issue #674) ---------------
//
// Same gate shape as (c) and (d), added because this is the leak those two
// did not cover and that therefore went unnoticed:
// `WorkspaceTree/workspace-tree.tsx` carried a second, independent level
// badge — a `LEVEL_BADGE_COLORS` L0..L4 colour ramp plus a
// `LEVEL_BADGE_TEXT_COLORS` companion — next to the shared
// `shared/LevelBadge.tsx`. Both were "correct" on their own terms (both fully
// tokenized, the ramp even had a WCAG contrast audit behind it), so no colour
// or hex gate could see the problem: the defect was *duplication with drifted
// semantics*, not a bad value.
//
// The drift mattered. `shared/LevelBadge.tsx` is deliberately neutral, because
// a level is not a state (UI concept ch. 3.3 / ch. 8.3) and colour is reserved
// for status (ch. 8.1) — the concept names the coloured `L0`/`SR` badge as the
// concrete finding behind that rule. The tree's copy still coloured by depth,
// which is why `ArchitectureLegend.tsx` explained the level badge with a
// neutral sample while the Architecture tree beside it rendered a colour ramp.
//
// Fixed list rather than a name heuristic, for the same reason as (c):
// matching e.g. "*LevelBadge*" or "level" would sweep in unrelated files.
// `shared/LevelBadge.tsx` is the target primitive, not a duplicate of itself —
// this gate's "0 remaining" state is 1, i.e. exactly the primitive.
//
// Do NOT raise this baseline to legalize a new local level badge. If a view
// needs a level rendered differently, extend `<LevelBadge>`'s props (it
// already takes `label`/`title` overrides, which is how `WorkspaceTree` passes
// its pre-formatted `"L0"` string).
const KNOWN_LEVEL_BADGE_IMPLEMENTATIONS = [join(COMPONENTS_DIR, "shared", "LevelBadge.tsx")];
const LEVEL_BADGE_IMPLEMENTATION_BASELINE = 1;

// The file-list gate above alone would NOT have caught #674, and saying so is
// the point: gates (c) and (d) are file-existence checks because those
// duplicates lived in files of their own. This one did not — it sat *inside*
// `workspace-tree.tsx`, a file that legitimately exists and is itself the
// tracked primitive for gate (c). A second content gate is therefore what
// actually closes the hole.
//
// The signal is the level colour ramp reaching component TSX at all. Only a
// component that paints its own level badge needs `--color-level-l0..l4`; the
// shared `<LevelBadge>` is neutral and references none of them. Matching the
// quoted `var(--color-level-l<digit>` form (rather than the bare token name)
// keeps prose mentions in comments like this one from counting, on top of the
// comment stripping `countNonCommentOccurrences` already does.
//
// Deliberately scoped to `.tsx` under `components/`:
// `SystemSettings/MemoryVisualizationSection.module.css` legitimately uses the
// same ramp — there a level ramp *is* the dimension being encoded, and it is
// a stylesheet, not a badge re-implementation.
const LEVEL_COLOR_RAMP_PATTERN = /['"`]var\(--color-level-l\d/g;
const LEVEL_COLOR_RAMP_BASELINE = 0;

// --- (e) Page-local toast re-implementations (UI-51) -----------------------
//
// The UI audit found four hand-rolled toasts (WorkflowEditorPage,
// PermissionDefaultsTab, audit-dashboard, DiagramGraphEditorPage) with the
// same shape — `useState<string | null>` plus a `window.setTimeout` — but
// three different auto-dismiss timings and, in three of them, a timer that was
// never cleared (a `setState` scheduled against an unmounted component). The
// primitive is now `shared/Toast/useToast`, which owns the timing and cancels
// the pending timer on re-show and on unmount.
//
// Issue #2585 migrated the last `.tsx` call site, so the count is now 0:
// `WorkflowEditor/WorkflowEditorContent.tsx` — the actual UI-38 leak, because it
// kept its own `toastTimerRef`/`clearToastTimer` bookkeeping — now renders
// `<Toast controller={useToast()}>` like every other consumer.
//
// Scope note, measured not assumed: this scanner only walks `components/**/*.tsx`.
// The other hand-written toast the audit named (`audit-dashboard`) keeps its
// state in a `.ts` hook (`Audit/use-audit-actions.ts`, `const [toast, setToast]`
// at line 82), which this gate has never seen and which is therefore not counted
// here — it is a `.ts` migration, not part of this ceiling.
//
// A "0" ceiling is the end state for this gate: there is no legitimate reason
// for a new page-local toast, so a reappearance must fail rather than fit into
// a budget.
const LOCAL_TOAST_STATE_PATTERN = /const \[toast, setToast\]/g;
const LOCAL_TOAST_BASELINE = 0;

// --- (f) Duplicated primary-button fill (UI-50) ----------------------------
//
// `global.css` defines the four canonical button classes
// (`btn-primary/-secondary/-danger/-ghost`), but component CSS modules keep
// re-declaring the primary fill under their own class names — the "5 parallel
// button style systems" verdict. `background: var(--color-primary)` inside a
// component module is the machine-checkable core of that: it is the one
// declaration `.btn-primary` exists to own.
//
// Not every occurrence is a button (a selected tab or an active chip uses the
// same fill legitimately), which is why this is a frozen ceiling rather than a
// zero-target: it stops the count from growing while the migration happens
// file by file. Lower the constant whenever a module drops one.
//
// Etappe 7 (2026-09-23) contributed ZERO to the shorthand counter, so the
// baseline stayed UNCHANGED. Every new primary fill that branch added is
// declared with the `background-color` long-hand — the documented precedent
// (`BaselinesView.module.css`, `ArchitectureEditors.module.css`,
// `ApiKeysSection.module.css`) — and `PRIMARY_FILL_PATTERN` matched the
// `background` shorthand only, so the long-hand stayed invisible to this gate.
//
// Issue #2582 closed exactly that blind spot: a gate that counts only one of
// two interchangeable spellings cannot see half of the duplication it exists to
// measure, which is why the long-hand had become the de-facto escape hatch
// ("declare it the other way and the ratchet stays quiet"). The pattern now
// matches `background:` AND `background-color:` — same rendered fill, same
// defect, so the same counter. The baseline therefore had to be re-measured
// rather than inherited: the shorthand-only 23 plus 34 long-hand declarations
// is 57, measured with this file's own scanner (comment-stripped, over
// `components/**/*.css`). Shorthand-only measurement, for the record: 23.
//
// Correction (post-batch-3 review): batch 3 raised this ceiling 29 -> 36,
// asserting the true pre-branch value was 35. That was a mismeasurement — it
// came from `git show HEAD:<file>`, i.e. the state *after* batches 1-2, not
// from `main`. Re-measured on `main` over all of its `components/**/*.css`
// with this file's own scanner, comment-stripped: 29 — matching the original
// constant and the issue's stated constraint. The seven branch-added shorthand
// fills that produced the 36 were each converted to the `background-color`
// long-hand — one in `DashboardViews/DashboardViews.module.css`, one in
// `DiagramView/DiagramCreateForm.module.css`, one in
// `PermissionMatrix/PermissionMatrixEditor.module.css`, one in
// `shared/tag-input.module.css`, one in `shared/VersionBadge.module.css`, one
// in `SystemSettings/EnforcementModePanel.module.css` and one in
// `UserProfileSettings/ProfileSection.module.css`. Same rendered fill (each was
// a solid fill with no competing `background` declaration), zero counter
// movement at the time — under #2582's both-forms pattern all seven are visible
// and counted, which is the point.
//
// #1490 (system-settings button standard): the two ad-hoc primary fills in
// `SystemSettings/BannerSection.module.css` and
// `SystemSettings/MemoryVisualizationSection.module.css` were replaced by
// `btn-primary`, so the shorthand ceiling dropped 29 -> 26. That removal is
// part of the 57 measured above.
//
// #1762/M8: deleting the stacked inspector shell's stylesheet removed three
// shorthand primary fills — its pin button (pressed state), the collapsed
// expand button (hover) and the resize handle (hover). Also folded into the
// re-measurement.
//
// #2582: measure, never infer — the 57 above is the scanner's own output on
// this branch, and this constant must be re-derived the same way whenever a
// module drops a fill (spec §8.3 "Baseline-Einträge sind kein Archiv"). Never
// raise it, and never lower it by subtraction.
const PRIMARY_FILL_PATTERN = /background(-color)?\s*:\s*var\(--color-primary\)\s*;/g;
const PRIMARY_FILL_BASELINE = 57;

describe("UI concept ratchet (Task 7.4)", () => {
  it("does not add new inline style={{ usages beyond the frozen baseline", () => {
    const files = collectNonTestTsxFiles(COMPONENTS_DIR);
    let total = 0;
    for (const file of files) {
      total += countOccurrences(readFileSync(file, "utf-8"), STYLE_BRACE_PATTERN);
    }
    expect(total).toBeLessThanOrEqual(STYLE_BRACE_BASELINE);
  });

  it("does not exceed the frozen baseline of style={{ occurrences (monotonic)", () => {
    // Guards against a stale ceiling, mirroring
    // `test_ratchet_is_monotonic` in the backend counterpart: if the real
    // count has already dropped below the baseline, lower the constant.
    const files = collectNonTestTsxFiles(COMPONENTS_DIR);
    let total = 0;
    for (const file of files) {
      total += countOccurrences(readFileSync(file, "utf-8"), STYLE_BRACE_PATTERN);
    }
    expect(total).toBe(STYLE_BRACE_BASELINE);
  });

  it("does not add new hardcoded hex color literals beyond the frozen baseline", () => {
    const files = collectNonTestTsxFiles(SRC_DIR);
    let totalOccurrences = 0;
    let filesWithHex = 0;
    for (const file of files) {
      // Comment lines are excluded — see countNonCommentOccurrences: a
      // naive full-text scan also matches decimal issue references like
      // `// #135`, which are not hex color literals.
      const count = countNonCommentOccurrences(readFileSync(file, "utf-8"), HEX_LITERAL_PATTERN);
      if (count > 0) {
        totalOccurrences += count;
        filesWithHex += 1;
      }
    }
    expect(totalOccurrences).toBeLessThanOrEqual(HEX_LITERAL_OCCURRENCE_BASELINE);
    expect(filesWithHex).toBeLessThanOrEqual(HEX_LITERAL_FILE_BASELINE);
  });

  it("does not add new hardcoded hex color literals in CSS files beyond the frozen baseline", () => {
    const stylesDir = join(SRC_DIR, "styles");
    const cssFilesInStyles = collectCssFiles(stylesDir);
    const cssFilesInComponents = collectCssFiles(COMPONENTS_DIR);
    const allCssFiles = [...cssFilesInStyles, ...cssFilesInComponents];

    let totalOccurrences = 0;
    let filesWithHex = 0;
    for (const file of allCssFiles) {
      const content = readFileSync(file, "utf-8");
      // For CSS files, strip /* */ and // comments before counting hex literals
      // (CSS comments are either /* */ block comments or modern // line comments).
      const cleanContent = content
        .replace(/\/\*[\s\S]*?\*\//g, "") // Remove /* */ block comments
        .replace(/\/\/.*$/gm, ""); // Remove // line comments
      const count = countOccurrences(cleanContent, HEX_LITERAL_PATTERN);
      if (count > 0) {
        totalOccurrences += count;
        filesWithHex += 1;
      }
    }
    expect(totalOccurrences).toBeLessThanOrEqual(HEX_LITERAL_CSS_OCCURRENCE_BASELINE);
    expect(filesWithHex).toBeLessThanOrEqual(HEX_LITERAL_CSS_FILE_BASELINE);
  });

  it("does not exceed the frozen tree-implementation baseline", () => {
    const existing = KNOWN_TREE_IMPLEMENTATIONS.filter((f) => {
      try {
        return statSync(f).isFile();
      } catch {
        return false;
      }
    });
    expect(existing.length).toBeLessThanOrEqual(TREE_IMPLEMENTATION_BASELINE);
  });

  it("does not add new page-local toast implementations (UI-51)", () => {
    const files = collectNonTestTsxFiles(COMPONENTS_DIR);
    let total = 0;
    for (const file of files) {
      total += countOccurrences(readFileSync(file, "utf-8"), LOCAL_TOAST_STATE_PATTERN);
    }
    expect(total).toBeLessThanOrEqual(LOCAL_TOAST_BASELINE);
  });

  it("does not re-declare the primary-button fill beyond the frozen baseline (UI-50)", () => {
    let total = 0;
    for (const file of collectCssFiles(COMPONENTS_DIR)) {
      const content = readFileSync(file, "utf-8").replace(/\/\*[\s\S]*?\*\//g, "");
      total += countOccurrences(content, PRIMARY_FILL_PATTERN);
    }
    expect(total).toBeLessThanOrEqual(PRIMARY_FILL_BASELINE);
  });

  it("counts the background-color long-hand exactly like the shorthand (#2582)", () => {
    // Fixture, deliberately not the tree: a tree-only measurement goes green
    // the moment every long-hand fill happens to be migrated, which would let
    // a future "simplify back to the shorthand regex" pass unnoticed. The
    // long-hand is the escape hatch #2582 closed, so the gate must prove it
    // recognises it.
    const fixture = [
      ".a { background: var(--color-primary); }",
      ".b { background-color: var(--color-primary); }",
      // Different token — not the primary fill.
      // A different, real token — not the primary fill. (It must exist in
      // tokens.css: `design-tokens.test.ts` scans even fixture strings and
      // comments for token references.)
      ".c { background: var(--color-danger); }",
      // The token is an argument, not the whole value: no `;` follows it.
      ".d { background: linear-gradient(var(--color-primary), var(--color-primary)); }",
      // A different background property that merely starts with "background".
      ".e { background-image: var(--color-primary); }",
      // Commented out — the caller strips block comments first, as the test above does.
      "/* .f { background-color: var(--color-primary); } */",
    ].join("\n");
    const cleaned = fixture.replace(/\/\*[\s\S]*?\*\//g, "");

    // `.a` (shorthand) + `.b` (long-hand), and nothing else.
    expect(countOccurrences(cleaned, PRIMARY_FILL_PATTERN)).toBe(2);
  });

  it("does not exceed the frozen status-badge-implementation baseline", () => {
    const existing = KNOWN_STATUS_BADGE_IMPLEMENTATIONS.filter((f) => {
      try {
        return statSync(f).isFile();
      } catch {
        return false;
      }
    });
    expect(existing.length).toBeLessThanOrEqual(STATUS_BADGE_IMPLEMENTATION_BASELINE);
  });

  it("does not exceed the frozen level-badge-implementation baseline (#674)", () => {
    const existing = KNOWN_LEVEL_BADGE_IMPLEMENTATIONS.filter((f) => {
      try {
        return statSync(f).isFile();
      } catch {
        return false;
      }
    });
    expect(existing.length).toBeLessThanOrEqual(LEVEL_BADGE_IMPLEMENTATION_BASELINE);
  });

  it("does not paint level badges from the --color-level-* ramp in TSX (#674)", () => {
    const files = collectNonTestTsxFiles(COMPONENTS_DIR);
    let total = 0;
    for (const file of files) {
      total += countNonCommentOccurrences(readFileSync(file, "utf-8"), LEVEL_COLOR_RAMP_PATTERN);
    }
    expect(total).toBeLessThanOrEqual(LEVEL_COLOR_RAMP_BASELINE);
  });
});

/**
 * Issue #2585: the comment scanner is the difference between a real hex leak
 * and an issue number, so it gets its own fixture cases. Both directions
 * matter — over-skipping would hide a genuine raw color, under-skipping is the
 * false positive that produced the `#317` entry in the hex baseline.
 */
describe("comment scanner excludes issue numbers but keeps real colors (#2585)", () => {
  const pattern = /#[0-9a-fA-F]{3,8}/g;

  it("ignores a trailing // comment after code", () => {
    const source = "  group: NavGroupId; // issue #317 — section grouping";
    expect(countNonCommentOccurrences(source, pattern)).toBe(0);
  });

  it("still counts a real color that sits before a trailing comment", () => {
    const source = '  "#1f2937", // slate (default stroke)';
    expect(countNonCommentOccurrences(source, pattern)).toBe(1);
  });

  it("does not cut a URL at its scheme separator", () => {
    // `://` is not a comment start; cutting there would silently drop the hex
    // value behind it from every count in this file.
    const source = 'const docs = "https://example.com/x"; const c = "#abcdef";';
    expect(countNonCommentOccurrences(source, pattern)).toBe(1);
  });

  it("still ignores a whole-line comment and a block comment", () => {
    const source = ["// #123 is an issue", "/* #456 too */", 'const c = "#123456";'].join("\n");
    expect(countNonCommentOccurrences(source, pattern)).toBe(1);
  });
});
