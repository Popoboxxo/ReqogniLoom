/**
 * RiskList — left-panel navigation for risks (REQ-003).
 *
 * Task 2.2 remodel: rows are <ArtifactRow> (ch. 12.3 — id/level on top,
 * title below, status + version badges), and the empty list vs. empty
 * filter result render through <EmptyState> with distinct text and actions
 * (ch. 12.7/13.3). The page title, always-visible summary and "New Risk"
 * primary action now live in <PageHeader> at the RiskEditors level
 * (ch. 12.1/12.2) — this component only owns search/filter/sort and the
 * row list. Mirrors AdrList (Task 2.1).
 *
 * Task 4.4 (virtualization ratchet): rows now render through the shared
 * <WorkspaceTree>'s `renderRow` slot instead of a bare `.map()`, so
 * `virtualize` costs one prop — every node is a root (`parentId: null`),
 * mirroring `NeedList`/`AdrList`.
 */
import { useCallback, useMemo, useState } from "react";
import { useTranslation } from "react-i18next";
import { useArtifactList, artifactId } from "../../hooks/useArtifactList";
import { ListToolbar } from "../shared/ListToolbar";
import { ArtifactRow } from "../shared/ArtifactRow";
import { EmptyState } from "../shared/EmptyState";
import { WorkspaceTree } from "../shared/WorkspaceTree";
import type { WorkspaceTreeNode } from "../shared/WorkspaceTree";
import type { Risk } from "../../types";
import {
  buildStatusFilterOptions,
  compareWorkflowStatus,
  getWorkflowStatusLabel,
} from "../../utils/workflowStatus";
import { isOutdatedState } from "../../utils/outdatedStates";

interface RiskListProps {
  items: Risk[];
  selectedId?: string;
  onSelect: (id: string) => void;
  onCreateNew: () => void;
  /** Issue #1257: the active workspace, so the tree can resolve the
   * configured display fields (`user > workspace > global`). */
  workspaceId?: string | null;
  /** #2222: optional "Show outdated" control rendered in the toolbar's
   * lifecycle slot (owned by the container, which holds the toggle state). */
  lifecycle?: React.ReactNode;
}

type SortKey = "default" | "title" | "status" | "updated";

function sortItems(list: Risk[], sortKey: SortKey): Risk[] {
  const sorted = [...list];
  switch (sortKey) {
    case "title":
      sorted.sort((a, b) => a.title.localeCompare(b.title));
      break;
    case "status": {
      sorted.sort(
        (a, b) => compareWorkflowStatus(a.status, b.status) || a.title.localeCompare(b.title)
      );
      break;
    }
    case "updated":
      sorted.sort((a, b) => (b.updated_at || "").localeCompare(a.updated_at || ""));
      break;
  }
  return sorted;
}

/** Map a Risk to a WorkspaceTreeNode (flat — no hierarchy). */
function riskToNode(risk: Risk): WorkspaceTreeNode {
  return { id: risk.id, name: risk.title || "Untitled", parentId: null };
}

export function RiskList({
  items,
  selectedId,
  onSelect,
  onCreateNew,
  workspaceId,
  lifecycle,
}: RiskListProps): JSX.Element {
  const { t } = useTranslation();
  const [listSearch, setListSearch] = useState("");
  const [statusFilter, setStatusFilter] = useState("");
  const [sortKey, setSortKey] = useState<SortKey>("default");

  // Phase 3a (F-13): same derivation chain as every other editor list —
  // see useArtifactList. `useCallback` keeps the predicate's identity tied
  // to its actual dependency, so the memoized chain only recomputes when
  // the filter value really changes.
  const filter = useCallback(
    (risk: Risk, q: string) => {
      if (q && !risk.title.toLowerCase().includes(q)) return false;
      if (statusFilter && risk.status !== statusFilter) return false;
      return true;
    },
    [statusFilter]
  );

  // Task 4.4: byId is the lookup used by renderRow to hydrate <ArtifactRow>
  // from the WorkspaceTreeNode id — mirrors RequirementList's reqById.
  const {
    visible,
    treeNodes,
    byId: riskById,
  } = useArtifactList({
    items,
    query: listSearch,
    filter,
    sortItems,
    sortKey,
    toNode: riskToNode,
    getKey: artifactId,
  });

  // GH-453: options are derived from the loaded items, so their values are
  // exactly what `it.status !== statusFilter` compares against — the shared
  // hardcoded list never matched Risk's vocabulary.
  const statusOptions = useMemo(
    () => buildStatusFilterOptions(items, statusFilter, t),
    [items, statusFilter, t]
  );

  const hasActiveListControls = Boolean(listSearch || statusFilter);

  const resetFilters = (): void => {
    setListSearch("");
    setStatusFilter("");
  };

  return (
    <div data-testid="risk-list">
      <ListToolbar
        testIdPrefix="risk-list"
        searchValue={listSearch}
        onSearchChange={setListSearch}
        searchPlaceholder={t("editor.searchPlaceholder", "Search...")}
        filters={[
          {
            id: "status",
            allLabel: t("editor.allStatuses", "All Statuses"),
            value: statusFilter,
            options: statusOptions,
            onChange: setStatusFilter,
          },
        ]}
        sortValue={sortKey}
        sortOptions={[
          { value: "default", label: t("editor.sortDefault", "Default") },
          { value: "title", label: t("editor.sortTitleAsc", "Title (A-Z)") },
          { value: "status", label: t("editor.sortStatus", "Status") },
          { value: "updated", label: t("editor.sortUpdatedDesc", "Recently Updated") },
        ]}
        onSortChange={(v) => setSortKey(v as SortKey)}
        sortLabel={t("editor.sortLabel", "Sort by")}
        lifecycle={lifecycle}
        countLabel={
          hasActiveListControls
            ? t("editor.filteredCount", { shown: visible.length, total: items.length })
            : String(items.length)
        }
      />

      {items.length === 0 ? (
        // ch. 13.3: "there is nothing" — offer the create action, not a
        // filter reset.
        <EmptyState
          variant="empty"
          testId="risk-list-empty"
          title={t("risks.emptyTitle", "No risks yet")}
          description={t(
            "risks.emptyDescription",
            "Risks capture what could go wrong and how it is being mitigated."
          )}
          actions={[
            {
              // #594 / issue #719: same "+ " gesture marker as the PageHeader
              // primary action that triggers the identical create flow.
              label: t("risks.newRisk", "New Risk"),
              prefixWithPlus: true,
              onClick: onCreateNew,
              testId: "risk-list-empty-create",
            },
          ]}
        />
      ) : visible.length === 0 ? (
        // ch. 13.3: "there is something, just not under this filter" — offer
        // only a filter reset, never a create action.
        <EmptyState variant="no-match" testId="risk-list-no-match" onResetFilters={resetFilters} />
      ) : (
        // Task 4.4: WorkspaceTree owns virtualization; rows are <ArtifactRow>
        // via renderRow, same as RequirementList.
        <WorkspaceTree
          data-testid="risk-list-rows"
          nodes={treeNodes}
          selectedId={selectedId}
          onSelect={onSelect}
          showSearch={false}
          // Issue #1257: resolve the configured tree-display fields for risks.
          itemType="Risk"
          workspaceId={workspaceId ?? null}
          virtualize
          // <ArtifactRow>'s two-line id/title layout is taller than
          // WorkspaceTree's default single-line row estimate (34px).
          virtualRowHeight={64}
          emptyLabel={t("editor.empty", "No items.")}
          noMatchesLabel={t("editor.noMatches", "No matches found.")}
          renderRow={(node, { isSelected }) => {
            const risk = riskById?.get(node.id);
            if (!risk) return null;
            return (
              <ArtifactRow
                id={risk.uid}
                idFallback={risk.id.slice(0, 8)}
                title={risk.title || t("risks.untitled", "Untitled")}
                status={risk.status}
                statusLabel={getWorkflowStatusLabel(risk.status, t)}
                version={risk.version}
                outdated={isOutdatedState(risk.status)}
                selected={isSelected}
                testId={`risk-row-${risk.id}`}
              />
            );
          }}
        />
      )}
    </div>
  );
}

RiskList.displayName = "RiskList";
