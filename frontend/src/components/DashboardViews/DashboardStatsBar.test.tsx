/**
 * DashboardStatsBar — tenant-wide KPI strip (Issue #2131).
 *
 * req_id: REQ-L2-RF-002 (Dashboard), REQ-L3-RF002-001 (workspace metrics)
 *
 * The strip sits above the workspace grid and renders the tenant totals the
 * new ``GET /api/v1/workspaces/overview/`` returns. It must render the real
 * numbers in both locales and never produce ``NaN`` for a zeroed/empty tenant.
 */

import { describe, it, expect } from "vitest";
import { render, screen } from "@testing-library/react";
import { I18nextProvider, initReactI18next } from "react-i18next";
import i18next from "i18next";
import de from "../../i18n/locales/de.json";
import en from "../../i18n/locales/en.json";
import { DashboardStatsBar } from "./DashboardStatsBar";
import type { WorkspaceOverviewTotals } from "../../types";

const TOTALS: WorkspaceOverviewTotals = {
  workspaces: 7,
  open_requirements: 42,
  open_issues: 13,
  change_requests_awaiting_approval: 5,
  active_workspaces_30d: 4,
};

const ZERO_TOTALS: WorkspaceOverviewTotals = {
  workspaces: 0,
  open_requirements: 0,
  open_issues: 0,
  change_requests_awaiting_approval: 0,
  active_workspaces_30d: 0,
};

function makeI18n(lng: "de" | "en") {
  const i18n = i18next.createInstance();
  void i18n.use(initReactI18next).init({
    resources: { en: { translation: en }, de: { translation: de } },
    lng,
    fallbackLng: "en",
    interpolation: { escapeValue: false },
  });
  return i18n;
}

function renderBar(totals: WorkspaceOverviewTotals, lng: "de" | "en") {
  return render(
    <I18nextProvider i18n={makeI18n(lng)}>
      <DashboardStatsBar totals={totals} />
    </I18nextProvider>
  );
}

describe("DashboardStatsBar (Issue #2131)", () => {
  it("renders every tenant total with a data-testid", () => {
    renderBar(TOTALS, "en");

    expect(screen.getByTestId("dashboard-stats-bar")).toBeInTheDocument();
    expect(screen.getByTestId("dashboard-stat-open-requirements")).toHaveTextContent(
      "42"
    );
    expect(screen.getByTestId("dashboard-stat-open-issues")).toHaveTextContent("13");
    expect(screen.getByTestId("dashboard-stat-cr-awaiting")).toHaveTextContent("5");
    expect(screen.getByTestId("dashboard-stat-active-workspaces")).toHaveTextContent(
      "4"
    );
  });

  it("renders localised labels in German", () => {
    renderBar(TOTALS, "de");

    expect(screen.getByTestId("dashboard-stat-open-requirements")).toHaveTextContent(
      /Offene Anforderungen/i
    );
    expect(screen.getByTestId("dashboard-stat-open-issues")).toHaveTextContent(
      /Offene Issues/i
    );
    expect(screen.getByTestId("dashboard-stat-cr-awaiting")).toHaveTextContent(
      /Freigabe/i
    );
    expect(screen.getByTestId("dashboard-stat-active-workspaces")).toHaveTextContent(
      /Aktiv/i
    );
  });

  it("renders localised labels in English", () => {
    renderBar(TOTALS, "en");

    expect(screen.getByTestId("dashboard-stat-open-requirements")).toHaveTextContent(
      /Open requirements/i
    );
    expect(screen.getByTestId("dashboard-stat-cr-awaiting")).toHaveTextContent(
      /approval/i
    );
    expect(screen.getByTestId("dashboard-stat-active-workspaces")).toHaveTextContent(
      /Active/i
    );
  });

  it("renders 0 (never NaN) for an empty tenant", () => {
    renderBar(ZERO_TOTALS, "en");

    const bar = screen.getByTestId("dashboard-stats-bar");
    expect(bar).not.toHaveTextContent("NaN");
    expect(screen.getByTestId("dashboard-stat-open-requirements")).toHaveTextContent(
      "0"
    );
  });
});
