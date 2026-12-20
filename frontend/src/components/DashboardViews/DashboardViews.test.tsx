/**
 * DashboardViews — overview-error regression (M-1430).
 *
 * req_id: REQ-L3-RF002-001 (Workspace-Kartenliste mit Metriken),
 *          REQ-L2-RF-002 (Dashboard)
 *
 * The KPI overview request and the workspace list come from different
 * sources: the list is owned by `WorkspaceContext`, the numbers by
 * `GET /api/v1/workspaces/overview/`. A failed overview must therefore
 * degrade the numbers, not hide the workspace selector: the alert and the
 * still-usable card grid render together.
 */

import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { I18nextProvider, initReactI18next } from "react-i18next";
import i18next from "i18next";
import en from "../../i18n/locales/en.json";
import DashboardViews from "./DashboardViews";
import type { WorkspaceState } from "../../context/WorkspaceContext";
import type { WorkspaceWithMetrics } from "../../types";

vi.mock("./useDashboardData");
vi.mock("../../context/WorkspaceContext");

import * as dashboardData from "./useDashboardData";
import * as workspaceContext from "../../context/WorkspaceContext";

const WORKSPACE: WorkspaceWithMetrics = {
  id: "ws-1",
  name: "Workspace One",
  preset: "standard",
  terminology_profile: "se_mode",
  language: "en",
  theme: "default",
  is_active: true,
  closed_at: null,
  closed_by: null,
  created_at: "2026-01-01T00:00:00Z",
  updated_at: "2026-01-01T00:00:00Z",
  open_requirements: 0,
  open_issues: 0,
  change_requests_awaiting_approval: 0,
  last_activity_at: null,
};

const ZERO_TOTALS = {
  workspaces: 1,
  open_requirements: 0,
  open_issues: 0,
  change_requests_awaiting_approval: 0,
  active_workspaces_30d: 0,
};

function workspaceState(): WorkspaceState {
  return {
    activeWorkspace: null,
    workspaces: [WORKSPACE],
    isLoadingWorkspace: false,
    setActiveWorkspace: () => undefined,
    isFeatureVisible: () => true,
    terminologyLabel: (key: string) => key,
    reloadWorkspaces: async () => undefined,
    userOverrides: null,
    hideAllOptional: false,
    setFeatureVisible: async () => undefined,
    setHideAllOptional: async () => undefined,
    resetFeatureOverride: async () => undefined,
    isFeatureOverridden: () => false,
    markLanguageOverrideActive: () => undefined,
    clearLanguageOverride: () => undefined,
  };
}

function makeI18n() {
  const instance = i18next.createInstance();
  void instance.use(initReactI18next).init({
    resources: { en: { translation: en } },
    lng: "en",
    fallbackLng: "en",
    interpolation: { escapeValue: false },
  });
  return instance;
}

function renderDashboard(): ReturnType<typeof render> {
  return render(
    <I18nextProvider i18n={makeI18n()}>
      <MemoryRouter>
        <DashboardViews />
      </MemoryRouter>
    </I18nextProvider>
  );
}

describe("DashboardViews overview error (M-1430)", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(workspaceContext.useWorkspace).mockReturnValue(workspaceState());
  });

  it("renders the workspace list alongside the alert when the overview fails", () => {
    vi.mocked(dashboardData.useDashboardData).mockReturnValue({
      workspaces: [WORKSPACE],
      totals: ZERO_TOTALS,
      isLoading: false,
      error: "Workspace overview could not be loaded.",
    });

    renderDashboard();

    expect(screen.getByRole("alert")).toHaveTextContent("Workspace overview could not be loaded.");
    expect(screen.getByTestId("workspace-card")).toBeInTheDocument();
    expect(screen.getByText("Workspace One")).toBeInTheDocument();
  });

  it("renders no alert when the overview loaded", () => {
    vi.mocked(dashboardData.useDashboardData).mockReturnValue({
      workspaces: [WORKSPACE],
      totals: ZERO_TOTALS,
      isLoading: false,
      error: null,
    });

    renderDashboard();

    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    expect(screen.getByTestId("workspace-card")).toBeInTheDocument();
  });
});
