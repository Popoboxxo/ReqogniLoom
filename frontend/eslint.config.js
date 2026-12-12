// ESLint 9 flat config for ReqogniLoom frontend.
// Uses typescript-eslint v7 in legacy plugin+parser mode (ESLint 9 compatible).

import js from "@eslint/js";
import tsParser from "@typescript-eslint/parser";
import tsPlugin from "@typescript-eslint/eslint-plugin";
import reactHooksPlugin from "eslint-plugin-react-hooks";
import jsxA11y from "eslint-plugin-jsx-a11y";
import globals from "globals";

import { localRulesPlugin } from "./eslint-rules/index.js";
import { LEGACY_ERROR_CAST_FILES } from "./eslint-rules/legacy-error-cast-files.js";
import { LEGACY_INLINE_STYLE_HEX_FILES } from "./eslint-rules/legacy-inline-style-hex-files.js";
import { LEGACY_STATIC_INLINE_STYLE_FILES } from "./eslint-rules/legacy-static-inline-style-files.js";

/**
 * S4.3 / R2T-003: test files that already carried `any` when the one-way
 * ceiling was baselined (262 `as any` casts across 31 files, 2026-11-17).
 *
 * These stay at 'warn' so their existing `eslint-disable` directives remain
 * "used" under `--report-unused-disable-directives`; the authoritative count
 * is watched by `src/test/explicit-any-ratchet.test.ts`. Every other test file
 * gets the rule at 'error'. Never add a path here to silence a new cast.
 */
const LEGACY_TEST_ANY_FILES = [
  "src/__tests__/fabric-contract.test.ts",
  "src/components/AdrEditors/AdrSupersedePanel.test.tsx",
  "src/components/AdrEditors/useAdrData.test.tsx",
  "src/components/ArchitectureEditors/useArchitectureData.test.tsx",
  "src/components/BaselinesView/BaselinesView.container.test.tsx",
  "src/components/BaselinesView/BaselinesView.header.test.tsx",
  "src/components/BaselinesView/BaselinesView.override-513.test.tsx",
  "src/components/DashboardViews/useDashboardData.test.tsx",
  "src/components/DiagramView/DiagramView.i18n.test.tsx",
  "src/components/DiagramView/DiagramView.smoke.test.tsx",
  "src/components/IcdView/IcdView.i18n.test.tsx",
  "src/components/IcdView/IcdView.smoke.test.tsx",
  "src/components/ImpactView/ImpactView.test.tsx",
  "src/components/InterviewEditors/InterviewEditors.test.tsx",
  "src/components/IssueEditors/useIssueData.test.tsx",
  "src/components/NeedsEditors/useNeedData.test.tsx",
  "src/components/Reviews/ReviewsView.bulkconfirm.test.tsx",
  "src/components/Reviews/ReviewsView.queue-refresh.test.tsx",
  "src/components/Reviews/ReviewsView.test.tsx",
  "src/components/RiskEditors/useRiskData.test.tsx",
  "src/components/TestRuns/TestRunsList.test.tsx",
  "src/components/TraceabilityView/TraceabilityView.smoke.test.tsx",
  "src/components/canvas/CanvasEditor.tools.test.tsx",
  "src/components/shared/ArtifactInspector/TracePanel.test.tsx",
  "src/components/shared/CreateTraceLinkDialog/create-trace-link-dialog.test.tsx",
  "src/test/AdrEditors.test.tsx",
  "src/test/ArchitectureEditors.test.tsx",
  "src/test/IssueEditors.test.tsx",
  "src/test/RequirementEditors.test.tsx",
  "src/test/RiskEditors.test.tsx",
  "src/test/TestCaseEditors.test.tsx",
];

export default [
  js.configs.recommended,
  {
    files: ["src/**/*.{ts,tsx}"],
    languageOptions: {
      parser: tsParser,
      parserOptions: {
        ecmaVersion: "latest",
        sourceType: "module",
        ecmaFeatures: { jsx: true },
      },
      globals: {
        ...globals.browser,
        ...globals.node,
      },
    },
    plugins: {
      "@typescript-eslint": tsPlugin,
      "react-hooks": reactHooksPlugin,
      "jsx-a11y": jsxA11y,
      local: localRulesPlugin,
    },
    rules: {
      ...tsPlugin.configs.recommended.rules,
      "no-undef": "off",
      "@typescript-eslint/no-undef": "off",
      "no-unused-vars": "off",
      "@typescript-eslint/no-unused-vars": [
        "error",
        { argsIgnorePattern: "^_", ignoreRestSiblings: true },
      ],
      "react-hooks/rules-of-hooks": "error",
      "react-hooks/exhaustive-deps": "warn",
      // Accessibility linting (REQ-056). Warn level so existing violations
      // do not break the build; tighten to 'error' incrementally.
      "jsx-a11y/alt-text": "warn",
      "jsx-a11y/anchor-is-valid": "warn",
      "jsx-a11y/click-events-have-key-events": "warn",
      "jsx-a11y/no-static-element-interactions": "warn",
      "jsx-a11y/role-has-required-aria-props": "warn",
      // Issue #1421: ARIA props must be allowed by the element's declared role
      // (`role="button" aria-selected` was axe-critical, WCAG 4.1.2). Enabled
      // after a repo-wide scan found zero violations. Caveat: the rule only
      // evaluates *explicit* roles — a dynamic `role={...}` (ArtifactRow) stays
      // a unit-tested contract (ArtifactRow.test.tsx), not a lint-visible one.
      "jsx-a11y/role-supports-aria-props": "warn",
      // `depth: 3` (default 2): five wrapping labels (WorkspaceSettings preset/
      // terminology cards, AttributeCatalogDialog entry rows, the checkbox row
      // in UserProfileSettings, GlossaryReferenceSection mode rows) put their
      // real text one level below a layout wrapper
      // (`<label><input/><span><span>{title}</span>…`), where browsers still
      // compute it as the accessible name from the whole label subtree. The
      // rule's default depth stopped at the wrapper and reported "no accessible
      // text" for labels that have it; depth 3 is the smallest value that sees
      // these texts. It neither weakens the nesting/htmlFor check nor accepts a
      // textless label.
      "jsx-a11y/label-has-associated-control": ["warn", { depth: 3 }],

      // --- UI concept enforcement gates (Task 7.3) -------------------------
      // Both at 'error' deliberately: unlike the jsx-a11y rules above (which
      // are 'warn' because they have many pre-existing violations spread over
      // the whole tree), these two are enforceable today — see below.

      // (1) No hardcoded color literals in JSX inline styles; use tokens.css.
      // 'error' project-wide, with a frozen per-file exemption list applied
      // in a later config block for the 21 pre-existing violators. Renamed
      // from 'no-hex-color-in-inline-style' (contrast-audit follow-up
      // #140/#161, 2026-08-28): the hex-only rule let named CSS colors
      // (`color: "white"`) and rgb()/rgba()/hsl()/hsla() literals slip
      // through undetected — both are now covered too. The old rule id is
      // kept as a plugin-level alias in eslint-rules/index.js.
      "local/no-literal-color-in-inline-style": "error",

      // (3) AUD-047: no hand-rolled error-shape casts. On its own rule id so
      // the frozen backlog below can switch off exactly this rule without
      // touching the aria-modal selector. See
      // eslint-rules/no-legacy-error-cast.js.
      "local/no-legacy-error-cast": "error",

      // (2) `aria-modal` is only valid on an element that is actually a
      // dialog. jsx-a11y has no built-in rule for this pairing
      // (`role-supports-aria-props` only checks props against an *explicit*
      // role, so `<div aria-modal>` with no role at all slips through), so it
      // is expressed as an AST selector. Verified violation-free before
      // enabling: `aria-modal` occurs in exactly one production JSX position,
      // `shared/Dialog/Dialog.tsx`, which sets `role="dialog"` alongside it —
      // Task 1.3 migrated all eleven hand-built modals onto that component.
      // A dynamic `role={...}` expression is also reported: this rule cannot
      // prove it evaluates to "dialog", and the shared Dialog is the intended
      // path for every modal anyway.
      "no-restricted-syntax": [
        "error",
        {
          selector:
            'JSXOpeningElement:has(JSXAttribute[name.name="aria-modal"]):not(:has(JSXAttribute[name.name="role"][value.value="dialog"]))',
          message:
            'aria-modal requires role="dialog" on the same element. Prefer the shared <Dialog> component (src/components/shared/Dialog) instead of hand-building a modal.',
        },
      ],
    },
  },
  // AUD-047 backlog: the pre-existing error-cast carriers stay exempt from
  // the new rule (never add a path here to silence a new cast). The list only
  // shrinks as files migrate to toUserErrorMessage.
  {
    files: LEGACY_ERROR_CAST_FILES,
    rules: {
      "local/no-legacy-error-cast": "off",
    },
  },
  // (3) No static inline style object literals in JSX (#876, Option C).
  // Scope is the governed source tree (`src/**/*.{ts,tsx}`), tests excluded:
  // the STYLE_BRACE_BASELINE ratchet also scans non-test `.tsx` only, and
  // test files carry no design-token obligation (loose inline styles in test
  // fixtures are legitimate). The color rule above only sees *values*
  // (hex/named/functional color) inside `style={{...}}`; a new non-color
  // static style such as `style={{ display: "flex" }}` passes it untouched,
  // and the ratchet only freezes the project-wide *sum*, so it cannot flag a
  // single new occurrence. This rule closes that gap.
  {
    files: ["src/**/*.{ts,tsx}"],
    ignores: ["**/*.test.tsx", "**/*.test.ts"],
    rules: {
      // 'error' project-wide, with a frozen per-file exemption list applied
      // in the next config block for the 68 pre-existing carrier files.
      "local/no-static-inline-style": "error",
    },
  },
  // Frozen exemption list for the hex-in-inline-style rule — see
  // `eslint-rules/legacy-inline-style-hex-files.js` for why these files are
  // exempt and how the list is meant to shrink. ESLint 9's flat config
  // rejects an empty `files` array (`Expected value to be a non-empty
  // array`), so this whole block is conditionally spread in only while the
  // list still has entries — checkpoint 4's fix round (2026-08-21) emptied
  // it, since `ImpactView.tsx`/`ReviewsView.tsx` (the last 2 entries) turned
  // out to have zero real hex literals. If the list is ever non-empty again
  // (a future file gaining a legacy exemption), this block reactivates
  // automatically with no further config change needed.
  ...(LEGACY_INLINE_STYLE_HEX_FILES.length > 0
    ? [
        {
          files: LEGACY_INLINE_STYLE_HEX_FILES,
          rules: {
            "local/no-literal-color-in-inline-style": "off",
          },
        },
      ]
    : []),
  // Frozen exemption list for `local/no-static-inline-style` (#876, Option C)
  // — see `eslint-rules/legacy-static-inline-style-files.js` for why these
  // files are exempt and how the list is meant to shrink. Same conditional
  // spread as the hex block above: ESLint 9's flat config rejects an empty
  // `files` array, so the block is only present while the list is non-empty.
  // This block MUST stay after the activation block above; the later `files`
  // match wins and turns the rule back `off` for the frozen carriers.
  ...(LEGACY_STATIC_INLINE_STYLE_FILES.length > 0
    ? [
        {
          files: LEGACY_STATIC_INLINE_STYLE_FILES,
          rules: {
            "local/no-static-inline-style": "off",
          },
        },
      ]
    : []),
  // --- S4.3 / R2T-003: one-way `as any` ceiling in tests --------------------
  // The gate brief cites 263; the measured count is 262 (a naive grep also
  // matched "has any" in ui-ratchet.test.ts:1018). The authoritative number
  // lives in src/test/explicit-any.baseline.json and is enforced by
  // src/test/explicit-any-ratchet.test.ts: new casts fail, and the recorded
  // ceiling may only decrease.
  {
    files: ["src/**/*.test.{ts,tsx}", "src/test/**/*.{ts,tsx}"],
    rules: {
      // Test doubles/mocks routinely need loose typing; keep signal for
      // production code (still 'error' there) without blocking CI on tests.
      "@typescript-eslint/no-explicit-any": "warn",
    },
  },
  // New/clean test files fail the build immediately. Legacy carriers keep the
  // 'warn' level above (turning it 'off' would flag their existing
  // eslint-disable directives as unused under --report-unused-disable-directives)
  // and are covered by the numeric test-side ratchet instead.
  {
    files: ["src/**/*.test.{ts,tsx}", "src/test/**/*.{ts,tsx}"],
    ignores: LEGACY_TEST_ANY_FILES,
    rules: {
      "@typescript-eslint/no-explicit-any": "error",
    },
  },
  {
    ignores: ["dist/**", "node_modules/**", "coverage/**"],
  },
];
