/**
 * ARCH-L1-001 ReactFrontend — Dashboard Data Hook.
 *
 * leaf_id: COMP-RF-002 (DashboardViews)
 * req_id:  REQ-L3-RF002-001 (Workspace-Kartenliste mit Metriken),
 *          REQ-L2-RF-002 (Dashboard),
 *          REQ-L2-RF-012 (Workspace-Konfigurations-UI),
 *          REQ-119 (TanStack-Query-Migration der use*Data-Hooks)
 *
 * Issue #2131: this hook used to fan out one
 * `GET /api/v1/requirements/?workspace_id=…` per workspace via `useQueries` —
 * 77 requests on a 77-workspace tenant. It now issues exactly ONE aggregate
 * request (`GET /api/v1/workspaces/overview/`) and attaches each workspace's
 * KPIs from that single response. The workspace list itself still comes from
 * `WorkspaceContext` (sourced from `GET /api/v1/workspaces/`) so cards keep
 * their preset/name/terminology data; the overview only supplies the numbers.
 *
 * If no workspaces are available the hook returns an empty list and zeroed
 * totals — never `NaN`.
 */

import { useQuery } from "@tanstack/react-query";
import { useTranslation } from "react-i18next";
import type {
  Workspace,
  WorkspaceOverviewRow,
  WorkspaceOverviewTotals,
  WorkspaceWithMetrics,
} from "../../types";
import { workspacesApi } from "../../api/workspaces";
import { useAuth } from "../../context/AuthContext";
import { useWorkspace } from "../../context/WorkspaceContext";

/** Zeroed totals for the empty/loaded-but-no-data state (test-exported). */
export const EMPTY_OVERVIEW_TOTALS: WorkspaceOverviewTotals = {
  workspaces: 0,
  open_requirements: 0,
  open_issues: 0,
  change_requests_awaiting_approval: 0,
  active_workspaces_30d: 0,
};

/**
 * Shared TanStack Query key for the tenant-wide overview.
 *
 * The overview is tenant-wide data, so the tenant id is part of the key: a
 * cache entry loaded for one tenant must never be served to another (e.g.
 * after an account switch inside the same SPA session, where the QueryClient
 * survives the logout).
 */
export const workspaceOverviewKeys = {
  all: ["workspace-overview"] as const,
  byTenant: (tenantId: string | null) => [...workspaceOverviewKeys.all, tenantId] as const,
};

export interface DashboardData {
  workspaces: WorkspaceWithMetrics[];
  totals: WorkspaceOverviewTotals;
  isLoading: boolean;
  error: string | null;
}

const EMPTY_ROW: WorkspaceOverviewRow = {
  workspace_id: "",
  name: "",
  open_requirements: 0,
  open_issues: 0,
  change_requests_awaiting_approval: 0,
  last_activity_at: null,
};

function withMetrics(
  workspace: Workspace,
  row: WorkspaceOverviewRow | undefined
): WorkspaceWithMetrics {
  const metrics = row ?? EMPTY_ROW;
  return {
    ...workspace,
    open_requirements: metrics.open_requirements,
    open_issues: metrics.open_issues,
    change_requests_awaiting_approval: metrics.change_requests_awaiting_approval,
    last_activity_at: metrics.last_activity_at,
  };
}

export function useDashboardData(): DashboardData {
  const { t } = useTranslation();
  const { tenantId } = useAuth();
  const { workspaces, activeWorkspace, isLoadingWorkspace } = useWorkspace();

  const overview = useQuery({
    queryKey: workspaceOverviewKeys.byTenant(tenantId),
    queryFn: () => workspacesApi.overview(),
    enabled: !isLoadingWorkspace,
  });

  // Use real workspaces when available, otherwise fall back to the
  // single activeWorkspace (legacy / offline mode).
  const source: Workspace[] =
    workspaces.length > 0 ? workspaces : activeWorkspace ? [activeWorkspace] : [];

  const rowsById = new Map((overview.data?.workspaces ?? []).map((row) => [row.workspace_id, row]));
  const enriched: WorkspaceWithMetrics[] = source.map((workspace) =>
    withMetrics(workspace, rowsById.get(workspace.id))
  );

  if (isLoadingWorkspace || overview.isLoading) {
    return {
      workspaces: [],
      totals: EMPTY_OVERVIEW_TOTALS,
      isLoading: true,
      error: null,
    };
  }

  if (overview.isError) {
    return {
      // The workspace list does not depend on the overview: keep it (with
      // zeroed metrics where no row is cached) so one failed KPI request does
      // not erase the whole workspace selector.
      workspaces: enriched,
      totals: overview.data?.totals ?? EMPTY_OVERVIEW_TOTALS,
      isLoading: false,
      error: t("dashboard.overviewError"),
    };
  }

  return {
    workspaces: enriched,
    totals: overview.data?.totals ?? EMPTY_OVERVIEW_TOTALS,
    isLoading: false,
    error: null,
  };
}
