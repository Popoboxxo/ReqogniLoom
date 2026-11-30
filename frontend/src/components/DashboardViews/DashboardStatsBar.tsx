/**
 * DashboardStatsBar — tenant-wide KPI strip above the workspace grid
 * (Issue #2131).
 *
 * leaf_id: COMP-RF-002 (DashboardViews)
 * req_id:  REQ-L2-RF-002 (Dashboard mit Projektübersicht)
 *
 * Renders the four tenant totals carried by the single
 * `GET /api/v1/workspaces/overview/` response. Pure presentation: the numbers
 * are always render-safe integers (never `NaN`) — a zeroed tenant renders
 * zeros, not an empty/flickering strip.
 */

import { useTranslation } from "react-i18next";
import type { WorkspaceOverviewTotals } from "../../types";
import styles from "./DashboardViews.module.css";

interface DashboardStatsBarProps {
  totals: WorkspaceOverviewTotals;
}

interface StatTile {
  key: string;
  value: number;
  label: string;
}

export function DashboardStatsBar({ totals }: DashboardStatsBarProps): JSX.Element {
  const { t } = useTranslation();

  const tiles: StatTile[] = [
    {
      key: "open-requirements",
      value: totals.open_requirements,
      label: t("dashboard.stats.openRequirements"),
    },
    {
      key: "open-issues",
      value: totals.open_issues,
      label: t("dashboard.stats.openIssues"),
    },
    {
      key: "cr-awaiting",
      value: totals.change_requests_awaiting_approval,
      label: t("dashboard.stats.crAwaiting"),
    },
    {
      key: "active-workspaces",
      value: totals.active_workspaces_30d,
      label: t("dashboard.stats.activeWorkspaces"),
    },
  ];

  return (
    <section
      data-testid="dashboard-stats-bar"
      aria-label={t("dashboard.stats.ariaLabel")}
      className={styles.statsBar}
    >
      {tiles.map((tile) => (
        <div
          key={tile.key}
          data-testid={`dashboard-stat-${tile.key}`}
          className={styles.statTile}
        >
          <strong className={styles.statTileValue}>{tile.value}</strong>
          <span className={styles.statTileLabel}>{tile.label}</span>
        </div>
      ))}
    </section>
  );
}
