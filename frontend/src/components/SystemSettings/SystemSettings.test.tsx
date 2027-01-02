/**
 * Issue #1968 — the tenant-global prompt editors live in System Settings,
 * behind the page's admin gate. Workspace Settings must not offer Global.
 */
import { beforeEach, describe, expect, it, vi } from "vitest";
import { render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import SystemSettings from "./SystemSettings";

const { state } = vi.hoisted(() => ({
  state: { roles: ["admin"] as string[], isTenantAdmin: false },
}));

vi.mock("../../context/AuthContext", () => ({
  useAuth: () => ({ roles: state.roles, isTenantAdmin: state.isTenantAdmin }),
}));

vi.mock("../../context/WorkspaceContext", () => ({
  useOptionalWorkspace: () => null,
}));

vi.mock("react-i18next", () => ({
  useTranslation: () => ({
    t: (key: string, fallback?: string) => fallback ?? key,
  }),
}));

// The tab shell is what is under test — every section it hosts is irrelevant
// here, so stub them all rather than pulling in their API/context graphs.
vi.mock("../WorkflowEditor/WorkflowEditorPage", () => ({
  WorkflowEditorPage: () => null,
}));
vi.mock("../AttributeEditor", () => ({ AttributeEditorPage: () => null }));
vi.mock("./WorkspaceAdminSection", () => ({ WorkspaceAdminSection: () => null }));
vi.mock("./BannerSection", () => ({ BannerSection: () => null }));
vi.mock("./ThemeManagementSection", () => ({ ThemeManagementSection: () => null }));
vi.mock("./PermissionDefaultsTab", () => ({ PermissionDefaultsTab: () => null }));
vi.mock("./MemoryManagementSection", () => ({ MemoryManagementSection: () => null }));
vi.mock("./MemoryDerivationHealthSection", () => ({
  MemoryDerivationHealthSection: () => null,
}));
vi.mock("./MemorySystemSettingsSection", () => ({
  MemorySystemSettingsSection: () => null,
}));
vi.mock("./ArtifactVectorSettingsSection", () => ({
  ArtifactVectorSettingsSection: () => null,
}));
vi.mock("./MemoryVisualizationSection", () => ({
  MemoryVisualizationSection: () => null,
}));
vi.mock("./TreeDisplaySection", () => ({ TreeDisplaySection: () => null }));
vi.mock("./CreateFormSection", () => ({ CreateFormSection: () => null }));
vi.mock("../shared/PreferenceLevelSection/PreferenceLevelSection", () => ({
  PreferenceLevelSection: () => null,
}));
vi.mock("../shared/PageHeader", () => ({
  PageHeader: ({ title }: { title: string }) => <div>{title}</div>,
}));
vi.mock("../shared/ConfirmDialog", () => ({ ConfirmDialog: () => null }));
vi.mock("../WorkspaceSettings/AiPromptsSection", () => ({
  AiPromptsSection: ({ scope, canEdit }: { scope?: string; canEdit?: boolean }) => (
    <div data-testid="stub-global-ai-prompts" data-scope={scope} data-can-edit={String(canEdit)} />
  ),
}));
vi.mock("../WorkspaceSettings/PromptVariablesSection", () => ({
  PromptVariablesSection: ({ scope, canEdit }: { scope?: string; canEdit?: boolean }) => (
    <div
      data-testid="stub-global-prompt-variables"
      data-scope={scope}
      data-can-edit={String(canEdit)}
    />
  ),
}));
vi.mock("../WorkspaceSettings/LlmSettingsSection", () => ({
  LlmSettingsSection: ({ readOnly }: { readOnly?: boolean }) => (
    <div data-testid="stub-system-llm" data-readonly={String(Boolean(readOnly))} />
  ),
}));
vi.mock("../WorkspaceSettings/ReactionRules/ReactionRulesSettings", () => ({
  ReactionRulesSettings: ({
    scope,
    workspaceId,
  }: {
    scope: string;
    workspaceId?: string | null;
  }) => (
    <div
      data-testid="stub-tenant-reaction-rules"
      data-scope={scope}
      data-workspace-id={workspaceId === null ? "null" : (workspaceId ?? "")}
    />
  ),
}));

function renderSystemSettings(tab?: string): void {
  render(
    <MemoryRouter initialEntries={[`/system${tab ? `?tab=${tab}` : ""}`]}>
      <SystemSettings />
    </MemoryRouter>
  );
}

describe("SystemSettings — global prompts tab (#1968)", () => {
  beforeEach(() => {
    state.roles = ["admin"];
    state.isTenantAdmin = false;
  });

  it("owns the global scope for both prompt editors", () => {
    renderSystemSettings("prompts");

    expect(screen.getByTestId("system-settings-tab-prompts")).toBeInTheDocument();
    expect(screen.getByTestId("system-prompts")).toBeInTheDocument();

    const prompts = screen.getByTestId("stub-global-ai-prompts");
    const variables = screen.getByTestId("stub-global-prompt-variables");
    expect(prompts).toHaveAttribute("data-scope", "global");
    expect(variables).toHaveAttribute("data-scope", "global");
    // The page is admin-gated, so the editors are explicitly writable here.
    expect(prompts).toHaveAttribute("data-can-edit", "true");
    expect(variables).toHaveAttribute("data-can-edit", "true");
  });

  it("hides the whole system surface — including the global tab — from non-admins", () => {
    state.roles = ["viewer"];
    renderSystemSettings("prompts");

    expect(screen.getByText("systemSettings.adminOnly")).toBeInTheDocument();
    expect(screen.queryByTestId("system-settings-tab-prompts")).not.toBeInTheDocument();
    expect(screen.queryByTestId("system-prompts")).not.toBeInTheDocument();
  });

  // Issue #2234: the tenant-scoped LLM provider row lives here, editable —
  // the workspace settings tab only shows the inherited value read-only.
  it("owns the tenant-scoped LLM provider configuration", () => {
    renderSystemSettings("llm");

    expect(screen.getByTestId("system-settings-tab-llm")).toBeInTheDocument();
    expect(screen.getByTestId("system-llm")).toBeInTheDocument();
    expect(screen.getByTestId("stub-system-llm")).toHaveAttribute("data-readonly", "false");
  });

  it("shows the tenant-wide reaction rules tab only to tenant admins", () => {
    state.isTenantAdmin = false;
    const { unmount } = render(
      <MemoryRouter initialEntries={["/system?tab=rules"]}>
        <SystemSettings />
      </MemoryRouter>
    );
    expect(screen.queryByTestId("system-settings-tab-rules")).not.toBeInTheDocument();
    // A disabled deep link falls back to the first tab, never to the rules panel.
    expect(screen.getByTestId("system-settings-tab-administration")).toHaveAttribute(
      "aria-selected",
      "true"
    );
    expect(screen.queryByTestId("system-rules")).not.toBeInTheDocument();
    unmount();

    state.isTenantAdmin = true;
    render(
      <MemoryRouter initialEntries={["/system?tab=rules"]}>
        <SystemSettings />
      </MemoryRouter>
    );
    expect(screen.getByTestId("system-settings-tab-rules")).toBeInTheDocument();
    const panel = screen.getByTestId("stub-tenant-reaction-rules");
    expect(panel).toHaveAttribute("data-scope", "tenant");
    expect(panel).toHaveAttribute("data-workspace-id", "null");
  });
});
