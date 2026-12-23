/**
 * Tests for WorkspaceSettings tab structure (REQ-015).
 *
 * Verifies the settings surface is organised into tabs and that switching a tab
 * swaps the visible panel while preserving the existing controls' data-testids.
 * Child sections and contexts are stubbed so the test isolates the tab shell.
 */

import { describe, it, expect, beforeEach, vi } from "vitest";
import { render, screen, fireEvent } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import WorkspaceSettings from "./WorkspaceSettings";

vi.mock("react-i18next", () => {
  const t = (_key: string, fallback?: unknown): string =>
    typeof fallback === "string" ? fallback : _key;
  return { useTranslation: () => ({ t }) };
});

const { mockSearchParams } = vi.hoisted(() => ({
  mockSearchParams: { current: new URLSearchParams() },
}));

vi.mock("react-router-dom", () => ({
  useNavigate: () => vi.fn(),
  useSearchParams: () => [mockSearchParams.current],
}));

const activeWorkspace = {
  id: "ws-1",
  name: "Demo Workspace",
  preset: "standard",
  terminology_profile: "dev_mode",
  language: "de",
  theme: "dark",
  decomposition_link_type: "parent-child",
  is_active: true,
};

vi.mock("../../context/WorkspaceContext", () => ({
  useWorkspace: () => ({
    activeWorkspace,
    reloadWorkspaces: vi.fn(),
    isFeatureVisible: () => true,
  }),
  useOptionalWorkspace: () => ({
    activeWorkspace,
    reloadWorkspaces: vi.fn(),
    isFeatureVisible: () => true,
  }),
}));

vi.mock("../../context/AuthContext", () => ({
  useAuth: () => ({ roles: ["admin"] }),
}));

// Task 23: WorkspaceSettings now reads its link-type dropdowns from the
// catalog. `activeWorkspace.decomposition_link_type` above is deliberately
// still the retired "parent-child" (pre-Task-16 fixture data) — this is the
// real-world scenario the "unavailable" disabled-option fallback exists for
// (Finding 3): "parent-child" is not in the mocked catalog below.
const MOCK_CREATABLE_LINK_TYPES = [
  {
    key: "decomposes",
    definition: {
      label: {
        de: { downstream: "zerlegt sich in", upstream: "ist Teil von", neutral: "Zerlegung" },
        en: { downstream: "decomposes into", upstream: "is part of", neutral: "Decomposition" },
      },
      allowed_pairs: [{ source_type: "Requirement", target_type: "Requirement" }],
      coverage_relevant: false,
      suspect_rule: "parent_change_flags_children",
      impact_weight: 1,
      manual_creatable: true,
      system_owned: false,
      active: true,
      built_in: true,
    },
  },
  {
    key: "derives-from",
    definition: {
      label: {
        de: {
          downstream: "leitet sich ab von",
          upstream: "ist Grundlage für",
          neutral: "Ableitung",
        },
        en: { downstream: "derives from", upstream: "is basis for", neutral: "Derivation" },
      },
      allowed_pairs: [{ source_type: "Requirement", target_type: "Requirement" }],
      coverage_relevant: false,
      suspect_rule: "target_change_flags_source",
      impact_weight: 1,
      manual_creatable: true,
      system_owned: false,
      active: true,
      built_in: true,
    },
  },
];

vi.mock("../../context/LinkTypeContext", () => ({
  useLinkTypes: () => ({
    linkTypes: MOCK_CREATABLE_LINK_TYPES,
    isLoading: false,
    error: null,
    reload: vi.fn(),
    creatableLinkTypes: MOCK_CREATABLE_LINK_TYPES,
    definitionFor: (key: string) =>
      MOCK_CREATABLE_LINK_TYPES.find((row) => row.key === key)?.definition,
    isAllowedPair: () => true,
    labelFor: (key: string, lang: "de" | "en") =>
      MOCK_CREATABLE_LINK_TYPES.find((row) => row.key === key)?.definition.label[lang]?.neutral ??
      key,
  }),
}));

const setPreferenceMock = vi.hoisted(() => vi.fn());

vi.mock("../../context/ThemeContext", () => ({
  useTheme: () => ({
    paletteKey: "default",
    mode: "dark",
    palettes: [
      {
        key: "default",
        label: "Default",
        is_system: true,
        dark_tokens: {},
        light_tokens: {},
      },
      {
        key: "nordic",
        label: "Nordic",
        is_system: true,
        dark_tokens: {},
        light_tokens: {},
      },
    ],
    setPreference: setPreferenceMock,
  }),
}));

vi.mock("../../api/workspaces", () => ({
  workspacesApi: {
    update: vi.fn().mockResolvedValue({}),
    setPreset: vi.fn().mockResolvedValue({}),
    clone: vi.fn().mockResolvedValue({ id: "ws-2" }),
    closeWorkspace: vi.fn().mockResolvedValue({}),
    reactivateWorkspace: vi.fn().mockResolvedValue({}),
    deleteWorkspace: vi.fn().mockResolvedValue({}),
  },
}));

vi.mock("../../i18n/index", () => ({ i18n: { changeLanguage: vi.fn() } }));

// Stub child sections so their own effects/api calls do not run here.
vi.mock("./WorkflowPermissionsSection", () => ({
  WorkflowPermissionsSection: () => <div data-testid="stub-workflow-permissions" />,
}));
vi.mock("./PermissionsSection", () => ({
  PermissionsSection: () => <div data-testid="stub-permissions" />,
}));
vi.mock("./CaptureSection", () => ({
  CaptureSection: () => <div data-testid="capture-section-stub" />,
}));

vi.mock("./LlmSettingsSection", () => ({
  LlmSettingsSection: ({ readOnly }: { readOnly?: boolean }) => (
    <div data-testid="stub-llm" data-readonly={String(Boolean(readOnly))} />
  ),
}));
vi.mock("./AiPromptsSection", () => ({
  AiPromptsSection: () => <div data-testid="stub-prompts" />,
}));
// Stub McpConnectionSection — it renders a router <Link>, which the stubbed
// react-router-dom above does not provide. Covered by its own test file.
vi.mock("./McpConnectionSection", () => ({
  McpConnectionSection: () => <div data-testid="stub-mcp-connection" />,
}));
// Plan C / T-C2-5: the generic preference section reads through TanStack Query,
// and this shell test mounts no QueryClientProvider. Its own contract is covered
// by PreferenceLevelSection.test.tsx, so stub it here like the sections above.
vi.mock("../shared/PreferenceLevelSection/PreferenceLevelSection", () => ({
  PreferenceLevelSection: () => <div data-testid="stub-preference-section" />,
}));
// P2 Task 2.10: the tier-ladder editor fetches the workspace ladder on mount;
// this shell test mounts no API mock for it and its own contract is covered by
// TierLadderSection.test.tsx. The stub exposes its dirty channel so the
// unsaved-guard contract can be driven from here.
vi.mock("./ReactionRules/ReactionRulesSettings", () => ({
  ReactionRulesSettings: ({
    scope,
    workspaceId,
  }: {
    scope: string;
    workspaceId?: string | null;
  }) => (
    <div
      data-testid="stub-reaction-rules"
      data-scope={scope}
      data-workspace-id={workspaceId ?? ""}
    />
  ),
}));

vi.mock("./TierLadderSection", () => ({
  TierLadderSection: ({ onDirtyChange }: { onDirtyChange?: (dirty: boolean) => void }) => (
    <div data-testid="stub-tier-ladder">
      <button
        type="button"
        className="btn-secondary"
        data-testid="stub-tier-ladder-mark-dirty"
        onClick={() => onDirtyChange?.(true)}
      >
        dirty
      </button>
    </div>
  ),
}));

describe("WorkspaceSettings tabs (REQ-015)", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mockSearchParams.current = new URLSearchParams();
  });

  it("renders the workspace-scoped tabs and shows the General tab by default", () => {
    render(<WorkspaceSettings />);
    for (const id of [
      "general",
      // M-03: language + theme split out of "general" into their own tab.
      "appearance",
      "traceability",
      "llm",
      "workflows-permissions",
      "rules",
    ]) {
      expect(screen.getByTestId(`settings-tab-${id}`)).toBeInTheDocument();
    }
    // The Administration tab relocated to System Settings (REQ-184) — gone here.
    expect(screen.queryByTestId("settings-tab-admin")).not.toBeInTheDocument();
    // General panel is active initially.
    expect(screen.getByTestId("settings-tab-general")).toHaveAttribute("aria-selected", "true");
    expect(screen.getByTestId("workspace-name-input")).toBeInTheDocument();
    // A control from another tab is not mounted.
    expect(screen.queryByTestId("decomposition-link-type-select")).not.toBeInTheDocument();
  });

  // Regression test for the WCAG 4.1.2/3.3.2 fix: the name field must be
  // queryable via its accessible name (aria-labelledby -> the "Workspace
  // Name" heading), not just visually adjacent to it.
  it("a11y: the workspace-name field is queryable by its accessible name", () => {
    render(<WorkspaceSettings />);
    expect(screen.getByLabelText("Workspace Name")).toBe(
      screen.getByTestId("workspace-name-input")
    );
  });

  // Issue #986: the settings surface must not leave a button to the browser
  // default. Every button on the page carries a control class (a global
  // `.btn-*` for actions, the page module's `.tab`/`.paletteOption` for the
  // tab and palette controls). This is the enforceable half of the control
  // standard the issue asks for.
  it("leaves no button on the settings page without a control class (#986)", async () => {
    render(<WorkspaceSettings />);
    const assertEveryButtonIsClassed = (): void => {
      const buttons = screen.getAllByRole("button");
      expect(buttons.length).toBeGreaterThan(0);
      for (const button of buttons) {
        expect(button.className, `"${button.textContent ?? ""}" has no class`).not.toBe("");
      }
    };
    assertEveryButtonIsClassed();
    await userEvent.click(screen.getByTestId("settings-tab-appearance"));
    assertEveryButtonIsClassed();
  });

  it("#609: opens directly on the LLM tab when deep-linked via ?tab=llm", () => {
    mockSearchParams.current = new URLSearchParams("tab=llm");
    render(<WorkspaceSettings />);

    expect(screen.getByTestId("settings-tab-llm")).toHaveAttribute("aria-selected", "true");
    expect(screen.queryByTestId("workspace-name-input")).not.toBeInTheDocument();
  });

  it("#609: falls back to the General tab for an unknown ?tab= value", () => {
    mockSearchParams.current = new URLSearchParams("tab=not-a-real-tab");
    render(<WorkspaceSettings />);

    expect(screen.getByTestId("settings-tab-general")).toHaveAttribute("aria-selected", "true");
  });

  // M-03: language and theme moved off "Allgemein" onto their own
  // "Darstellung" tab, so these three now have to open it first.
  it("groups language and theme on the Appearance tab, not on General", async () => {
    render(<WorkspaceSettings />);
    // Not on the default (General) panel any more.
    expect(screen.queryByTestId("theme-palette-picker")).not.toBeInTheDocument();
    expect(screen.queryByTestId("language-option-de")).not.toBeInTheDocument();

    await userEvent.click(screen.getByTestId("settings-tab-appearance"));

    expect(screen.getByTestId("settings-tab-appearance")).toHaveAttribute("aria-selected", "true");
    expect(screen.getByTestId("language-option-de")).toBeInTheDocument();
    expect(screen.getByTestId("theme-palette-picker")).toBeInTheDocument();
    expect(screen.getByTestId("theme-mode-picker")).toBeInTheDocument();
    expect(screen.queryByTestId("theme-option-dark")).not.toBeInTheDocument(); // old flat-list testid gone
    // Workspace-configuration controls stay behind on General.
    expect(screen.queryByTestId("workspace-name-input")).not.toBeInTheDocument();
  });

  it("lets the user pick an independent palette without touching the mode", async () => {
    render(<WorkspaceSettings />);
    await userEvent.click(screen.getByTestId("settings-tab-appearance"));
    await userEvent.click(screen.getByTestId("theme-palette-option-nordic"));
    expect(setPreferenceMock).toHaveBeenCalledWith("nordic", "dark");
  });

  it("lets the user flip the mode without touching the palette", async () => {
    render(<WorkspaceSettings />);
    await userEvent.click(screen.getByTestId("settings-tab-appearance"));
    await userEvent.click(screen.getByTestId("theme-mode-light"));
    expect(setPreferenceMock).toHaveBeenCalledWith("default", "light");
  });

  it("renders the workspace-scoped reaction rules tab", async () => {
    render(<WorkspaceSettings />);
    await userEvent.click(screen.getByTestId("settings-tab-rules"));

    expect(screen.getByTestId("settings-tab-rules")).toHaveAttribute("aria-selected", "true");
    const panel = screen.getByTestId("stub-reaction-rules");
    expect(panel).toHaveAttribute("data-scope", "workspace");
    expect(panel).toHaveAttribute("data-workspace-id", "ws-1");
    expect(screen.queryByTestId("workspace-name-input")).not.toBeInTheDocument();
  });

  it("shows the rebuilt Workflows & Permissions tab (SCR-202)", async () => {
    render(<WorkspaceSettings />);
    await userEvent.click(screen.getByTestId("settings-tab-workflows-permissions"));

    expect(screen.getByTestId("settings-tab-workflows-permissions")).toHaveAttribute(
      "aria-selected",
      "true"
    );
    expect(screen.getByTestId("stub-workflow-permissions")).toBeInTheDocument();
    expect(screen.getByTestId("stub-permissions")).toBeInTheDocument();
  });

  it("switches to the Traceability tab and swaps the visible controls", async () => {
    render(<WorkspaceSettings />);
    await userEvent.click(screen.getByTestId("settings-tab-traceability"));

    expect(screen.getByTestId("settings-tab-traceability")).toHaveAttribute(
      "aria-selected",
      "true"
    );
    // Issue #2234: the dead decomposition-link-type option is gone from the UI.
    expect(screen.queryByTestId("decomposition-link-type-select")).not.toBeInTheDocument();
    expect(screen.getByTestId("default-link-type-select")).toBeInTheDocument();
    expect(screen.queryByTestId("workspace-name-input")).not.toBeInTheDocument();
  });

  // Task 23 / Finding 3: the default link-type select is catalog-driven, and a
  // stored value absent from the catalog renders as an extra disabled option
  // instead of silently falling back to option[0] on next save.
  it("renders the catalog-driven default link-type options", async () => {
    render(<WorkspaceSettings />);
    await userEvent.click(screen.getByTestId("settings-tab-traceability"));

    const defaultSelect = screen.getByTestId("default-link-type-select") as HTMLSelectElement;
    const defaultOptions = Array.from(defaultSelect.querySelectorAll("option")).map((o) => o.value);
    expect(defaultOptions).toEqual(["decomposes", "derives-from"]);
  });

  it("renders the LLM and prompt sections together on the LLM tab", async () => {
    render(<WorkspaceSettings />);
    await userEvent.click(screen.getByTestId("settings-tab-llm"));

    expect(screen.getByTestId("stub-llm")).toBeInTheDocument();
    expect(screen.getByTestId("stub-prompts")).toBeInTheDocument();
  });

  // Issue #2234: the LLM provider row is tenant-scoped, so the workspace view
  // must render it read-only (inherited) instead of offering the editor.
  it("renders the tenant-scoped LLM configuration read-only in the workspace tab", async () => {
    render(<WorkspaceSettings />);
    await userEvent.click(screen.getByTestId("settings-tab-llm"));

    expect(screen.getByTestId("stub-llm")).toHaveAttribute("data-readonly", "true");
  });

  // M-03: "KI-Gedächtnis" used to sit at the bottom of the General tab.
  it("groups the AI memory settings with the LLM configuration", async () => {
    render(<WorkspaceSettings />);
    expect(screen.queryByTestId("memory-settings-section")).not.toBeInTheDocument();

    await userEvent.click(screen.getByTestId("settings-tab-llm"));

    expect(screen.getByTestId("memory-settings-section")).toBeInTheDocument();
  });

  // #1732: the rename action is no longer disabled by an empty/whitespace
  // name — it stays reachable and explains the refusal at the input.
  it("explains an emptied name on click instead of disabling Save", () => {
    render(<WorkspaceSettings />);
    const input = screen.getByTestId("workspace-name-input");
    fireEvent.change(input, { target: { value: "" } });
    const save = screen.getByTestId("workspace-name-save");
    expect(save).toBeEnabled();

    fireEvent.click(save);
    expect(screen.getByTestId("workspace-name-error")).toHaveAttribute("role", "alert");
    expect(input).toHaveAttribute("aria-invalid", "true");
  });

  it("explains a whitespace-only name on click instead of disabling Save", () => {
    render(<WorkspaceSettings />);
    const input = screen.getByTestId("workspace-name-input");
    fireEvent.change(input, { target: { value: "   " } });
    const save = screen.getByTestId("workspace-name-save");
    expect(save).toBeEnabled();

    fireEvent.click(save);
    expect(screen.getByTestId("workspace-name-error")).toBeInTheDocument();
    expect(input).toHaveAttribute("aria-invalid", "true");
  });

  it("renders preset features with a consistent icon-prefixed format", () => {
    render(<WorkspaceSettings />);
    const summary = screen.getByTestId("preset-features-extended");
    expect(summary).not.toHaveTextContent("change_reason:");
    // #1092: the feature markers are monochrome icons, not text glyphs. The
    // enabled baselines marker exposes its state through the accessible name.
    expect(summary.querySelector('[role="img"]')).toHaveAttribute("aria-label", "Yes");
  });

  // -------------------------------------------------------------------------
  // Issue #2234 — unsaved-changes guard
  // -------------------------------------------------------------------------
  it("confirms before a tab switch discards a section's staged edits", async () => {
    render(<WorkspaceSettings />);
    await userEvent.click(screen.getByTestId("stub-tier-ladder-mark-dirty"));

    await userEvent.click(screen.getByTestId("settings-tab-appearance"));

    // Still on General, with the confirmation open.
    expect(screen.getByTestId("settings-tab-general")).toHaveAttribute("aria-selected", "true");
    expect(screen.getByTestId("settings-unsaved-tab-confirm")).toBeInTheDocument();

    await userEvent.click(screen.getByTestId("settings-unsaved-tab-confirm-confirm"));
    expect(screen.getByTestId("settings-tab-appearance")).toHaveAttribute("aria-selected", "true");
  });

  it("registers a beforeunload prompt only while the form is dirty", () => {
    render(<WorkspaceSettings />);

    const cleanEvent = new Event("beforeunload", { cancelable: true });
    window.dispatchEvent(cleanEvent);
    expect(cleanEvent.defaultPrevented).toBe(false);

    fireEvent.change(screen.getByTestId("workspace-name-input"), {
      target: { value: "Renamed workspace" },
    });
    const dirtyEvent = new Event("beforeunload", { cancelable: true });
    window.dispatchEvent(dirtyEvent);
    expect(dirtyEvent.defaultPrevented).toBe(true);
  });

  it("intercepts an in-app navigation while dirty and offers to discard", () => {
    render(<WorkspaceSettings />);
    fireEvent.change(screen.getByTestId("workspace-name-input"), {
      target: { value: "Renamed workspace" },
    });

    const anchor = document.createElement("a");
    anchor.href = "/elsewhere";
    document.body.appendChild(anchor);
    try {
      fireEvent.click(anchor);
    } finally {
      anchor.remove();
    }

    expect(screen.getByTestId("settings-unsaved-leave-confirm")).toBeInTheDocument();
  });
});
