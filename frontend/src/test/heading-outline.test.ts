/**
 * Heading-outline regression guard (issue #2583).
 *
 * The six affected routes (`/`, `/traceability`, `/import`, `/settings`,
 * `/system-settings`, `/attributes`) each render exactly one `<h1>` (the page
 * header). Their section and card titles used to sit at `<h3>`, which skips a
 * level — WCAG 1.3.1 / the outline an assistive technology builds both want a
 * contiguous `h1 -> h2 -> h3` chain.
 *
 * Why this is a source scan and not a render: the components in the table below
 * are *not* all cheap to mount (several fetch, several are private to a page
 * module), and the property under test is a pure function of the markup — which
 * heading level a section title is written at. Rendering would add a mock
 * surface per file without testing anything the markup does not already state.
 * The one place a render adds information — that a shared shell actually emits
 * the level it claims — is covered by DOM assertions in the component suites
 * themselves (`WorkspaceSettings/SettingsCard.test.tsx`,
 * `SystemSettings/WorkspaceAdminSection.test.tsx`,
 * `WorkspaceSettings/BackupRestoreSection.test.tsx`).
 *
 * The invariant, per file:
 *   1. The shallowest heading is `<h2>`. A section component is never the page's
 *      `<h1>` and must never start at `<h3>` (that is the defect).
 *   2. No level is skipped: if a file uses `<h4>`, it must also use `<h3>` (and
 *      the `<h2>` from rule 1). This is what catches a title promoted to `<h2>`
 *      while its children stay at `<h4>` — the failure mode a naive
 *      "h3 -> h2" find/replace introduces.
 *
 * Comments are stripped before scanning (this file's own explanations must not
 * count as markup), and both heading spellings are recognised — `<h2>` and
 * `<h2 className=…>`.
 */
import { readFileSync } from "node:fs";
import { join, resolve } from "node:path";
import { describe, expect, it } from "vitest";

const SRC_DIR = resolve(__dirname, "..");

/** `/* … *\/` and `//` comments, including the trailing form and JSX wrappers. */
function stripComments(source: string): string {
  return source.replace(/\/\*[\s\S]*?\*\//g, "").replace(/(^|[^:])\/\/.*$/gm, "$1");
}

/** Every heading level present in the (comment-free) markup. */
function headingLevels(source: string): number[] {
  return [...stripComments(source).matchAll(/<h([1-6])[\s>]/g)].map((match) => Number(match[1]));
}

/**
 * One entry per component whose section title level changed for #2583. The
 * route is carried for a readable failure message only — the file is the unit
 * of assertion.
 */
const SECTION_COMPONENTS: ReadonlyArray<{ route: string; file: string }> = [
  // /settings — the card shell and every card mounted at the top of a tab panel.
  { route: "/settings", file: "components/WorkspaceSettings/SettingsCard.tsx" },
  { route: "/settings", file: "components/WorkspaceSettings/LlmSettingsSection.tsx" },
  { route: "/settings", file: "components/WorkspaceSettings/PermissionsSection.tsx" },
  { route: "/settings", file: "components/WorkspaceSettings/BackupRestoreSection.tsx" },
  { route: "/settings", file: "components/WorkspaceSettings/CardFieldsSection.tsx" },
  { route: "/settings", file: "components/WorkspaceSettings/PromptVariablesSection.tsx" },
  { route: "/settings", file: "components/WorkspaceSettings/McpConnectionSection.tsx" },
  { route: "/settings", file: "components/WorkspaceSettings/WorkflowPermissionsSection.tsx" },
  { route: "/settings", file: "components/WorkspaceSettings/TierLadderSection.tsx" },
  { route: "/settings", file: "components/WorkspaceSettings/ContextGraphSettingsSection.tsx" },
  { route: "/settings", file: "components/WorkspaceSettings/GlossaryReferenceSection.tsx" },
  { route: "/settings", file: "components/WorkspaceSettings/MemorySettingsSection.tsx" },
  { route: "/settings", file: "components/WorkspaceSettings/AiPromptsSection.tsx" },
  { route: "/settings", file: "components/WorkspaceSettings/WorkspaceBannerSection.tsx" },
  // /system-settings
  { route: "/system-settings", file: "components/SystemSettings/WorkspaceAdminSection.tsx" },
  { route: "/system-settings", file: "components/SystemSettings/BannerSection.tsx" },
  { route: "/system-settings", file: "components/SystemSettings/EnforcementModePanel.tsx" },
  { route: "/system-settings", file: "components/SystemSettings/PermissionDefaultsTab.tsx" },
  { route: "/system-settings", file: "components/SystemSettings/ThemeManagementSection.tsx" },
  { route: "/system-settings", file: "components/SystemSettings/MemorySystemSettingsSection.tsx" },
  { route: "/system-settings", file: "components/SystemSettings/MemoryManagementSection.tsx" },
  {
    route: "/system-settings",
    file: "components/SystemSettings/MemoryVisualizationSection.tsx",
  },
  { route: "/system-settings", file: "components/SystemSettings/MismatchReviewTable.tsx" },
  // /attributes
  { route: "/attributes", file: "components/AttributeEditor/AttributeList.tsx" },
  { route: "/attributes", file: "components/AttributeEditor/LayoutFlowEditor.tsx" },
  // /traceability, /import, /
  { route: "/traceability", file: "components/TraceabilityView/TraceabilityView.tsx" },
  { route: "/import", file: "components/CsvImport/CsvImport.tsx" },
  { route: "/", file: "components/DashboardViews/WorkspaceCard.tsx" },
];

describe("heading outline of the #2583 routes", () => {
  it.each(SECTION_COMPONENTS)("$file starts its sections at level 2 ($route)", ({ file }) => {
    const levels = headingLevels(readFileSync(join(SRC_DIR, file), "utf-8"));

    expect(levels.length, `${file} renders no heading at all`).toBeGreaterThan(0);
    // Rule 1: no section component owns the page's h1, and none may start at h3.
    expect(Math.min(...levels), `${file} renders a heading shallower than h2`).toBe(2);
  });

  it.each(SECTION_COMPONENTS)("$file skips no heading level ($route)", ({ file }) => {
    const levels = new Set(headingLevels(readFileSync(join(SRC_DIR, file), "utf-8")));

    for (const level of levels) {
      // <h2> is anchored by the route's own <h1>, which lives in the page shell
      // (PageHeader), not in the section component — so only levels 3+ have an
      // in-file parent to require.
      if (level < 3) continue;
      // Rule 2: an h4 requires an h3 above it — the exact breakage a bare
      // "h3 -> h2" promotion of a title would leave behind.
      expect(
        levels.has(level - 1),
        `${file} uses <h${level}> but no <h${level - 1}> — the outline skips a level`
      ).toBe(true);
    }
  });
});
