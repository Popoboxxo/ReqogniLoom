/**
 * TestCaseList — left-panel navigation for test cases (REQ-003).
 *
 * Task 2.4 remodel: rows are <ArtifactRow> (ch. 12.3 — id/level on top,
 * title below, status + version badges), and the empty list vs. empty
 * filter result render through <EmptyState> with distinct text and actions
 * (ch. 12.7/13.3). The page title, always-visible summary and "New Test
 * Case" primary action now live in <PageHeader> at the TestCaseEditors
 * level (ch. 12.1/12.2) — this component only owns search/filter/sort and
 * the row list. Mirrors AdrList/RiskList/IssueList (Tasks 2.1/2.2/2.3).
 *
 * Task 4.4 (virtualization ratchet): rows now render through the shared
 * <WorkspaceTree>'s `renderRow` slot instead of a bare `.map()`, so
 * `virtualize` costs one prop — every node is a root (`parentId: null`),
 * mirroring `NeedList`/`AdrList`/`RiskList`/`IssueList`.
 */
import { useCallback, useMemo, useState } from "react";
import { useTranslation } from "react-i18next";
import { useArtifactList, artifactId } from "../../hooks/useArtifactList";
import { ListToolbar } from "../shared/ListToolbar";
import { ArtifactRow } from "../shared/ArtifactRow";
import { Badge } from "../shared/Badge";
import { EmptyState } from "../shared/EmptyState";
import { WorkspaceTree } from "../shared/WorkspaceTree";
import type { WorkspaceTreeNode } from "../shared/WorkspaceTree";
import type { TestCase } from "../../api/testcases";
import {
  buildStatusFilterOptions,
  compareWorkflowStatus,
  getWorkflowStatusLabel,
} from "../../utils/workflowStatus";
import { isOutdatedState } from "../../utils/outdatedStates";
import styles from "./TestCaseEditors.module.css";

interface TestCaseListProps {
  items: TestCase[];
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

function sortItems(list: TestCase[], sortKey: SortKey): TestCase[] {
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

/** Map a TestCase to a WorkspaceTreeNode (flat — no hierarchy). */
function testCaseToNode(tc: TestCase): WorkspaceTreeNode {
  return { id: tc.id, name: tc.title || "Untitled", parentId: null };
}

export function TestCaseList({
  items,
  selectedId,
  onSelect,
  onCreateNew,
  workspaceId,
  lifecycle,
}: TestCaseListProps): JSX.Element {
  const { t } = useTranslation();
  const [listSearch, setListSearch] = useState("");
  const [statusFilter, setStatusFilter] = useState("");
  const [sortKey, setSortKey] = useState<SortKey>("default");

  // Phase 3a (F-13): same derivation chain as every other editor list —
  // see useArtifactList. `useCallback` keeps the predicate's identity tied
  // to its actual dependency, so the memoized chain only recomputes when
  // the filter value really changes.
  const filter = useCallback(
    (testCase: TestCase, q: string) => {
      if (q && !testCase.title.toLowerCase().includes(q)) return false;
      if (statusFilter && testCase.status !== statusFilter) return false;
      return true;
    },
    [statusFilter]
  );

  // Task 4.4: byId is the lookup used by renderRow to hydrate <ArtifactRow>
  // from the WorkspaceTreeNode id — mirrors RequirementList's reqById.
  const {
    visible,
    treeNodes,
    byId: testCaseById,
  } = useArtifactList({
    items,
    query: listSearch,
    filter,
    sortItems,
    sortKey,
    toNode: testCaseToNode,
    getKey: artifactId,
  });

  // GH-453: derived from the loaded items, so the option values are exactly
  // the values `it.status !== statusFilter` compares against — for whichever
  // vocabulary this workspace's TestCase workflow uses.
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
    <div data-testid="tc-list">
      <ListToolbar
        testIdPrefix="tc-list"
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
          testId="tc-list-empty"
          title={t("testcases.emptyTitle", "No test cases yet")}
          description={t(
            "testcases.emptyDescription",
            "Test cases verify requirements are met and record how the system was checked."
          )}
          actions={[
            {
              label: t("testcases.newTestCase", "New Test Case"),
              prefixWithPlus: true,
              onClick: onCreateNew,
              testId: "tc-list-empty-create",
            },
          ]}
        />
      ) : visible.length === 0 ? (
        // ch. 13.3: "there is something, just not under this filter" — offer
        // only a filter reset, never a create action.
        <EmptyState variant="no-match" testId="tc-list-no-match" onResetFilters={resetFilters} />
      ) : (
        // Task 4.4: WorkspaceTree owns virtualization; rows are <ArtifactRow>
        // via renderRow, same as RequirementList.
        <WorkspaceTree
          data-testid="tc-list-rows"
          nodes={treeNodes}
          selectedId={selectedId}
          onSelect={onSelect}
          showSearch={false}
          // Issue #1257: resolve the configured tree-display fields for test cases.
          itemType="TestCase"
          workspaceId={workspaceId ?? null}
          virtualize
          // <ArtifactRow>'s two-line id/title layout is taller than
          // WorkspaceTree's default single-line row estimate (34px). #424/#402
          // add an optional provenance/off-nominal badge line below the row.
          virtualRowHeight={84}
          emptyLabel={t("editor.empty", "No items.")}
          noMatchesLabel={t("editor.noMatches", "No matches found.")}
          renderRow={(node, { isSelected }) => {
            const tc = testCaseById?.get(node.id);
            if (!tc) return null;
            // #424/#402: provenance + scenario markers. `origin === "unknown"`
            // (legacy rows) is deliberately unbadged — it is neither manually
            // nor AI-asserted. An "unreviewed" badge is only meaningful for
            // AI-generated content (the false-green pair, spec section 3).
            const isAi = tc.origin === "ai_generated";
            const isUnreviewed = isAi && tc.reviewed === false;
            const isOffNominal = tc.scenario_kind === "off_nominal";
            return (
              <div className={styles.rowWrapper}>
                <ArtifactRow
                  id={tc.uid}
                  idFallback={tc.id.slice(0, 8)}
                  title={tc.title || t("testcases.untitled", "Untitled")}
                  status={tc.status}
                  statusLabel={getWorkflowStatusLabel(tc.status, t)}
                  version={tc.version}
                  outdated={isOutdatedState(tc.status)}
                  selected={isSelected}
                  testId={`tc-row-${tc.id}`}
                />
                {(isAi || isUnreviewed || isOffNominal) && (
                  <div className={styles.rowBadges} data-testid={`tc-row-badges-${tc.id}`}>
                    {isAi && (
                      <Badge
                        variant="info"
                        title={t("testcases.originAiTooltip")}
                        testId={`tc-row-ai-badge-${tc.id}`}
                      >
                        {t("testcases.originAi")}
                      </Badge>
                    )}
                    {isUnreviewed && (
                      <Badge variant="warning" testId={`tc-row-unreviewed-badge-${tc.id}`}>
                        {t("testcases.unreviewed")}
                      </Badge>
                    )}
                    {isOffNominal && (
                      <Badge variant="neutral" testId={`tc-row-offnominal-badge-${tc.id}`}>
                        {t("testcases.scenarioKind.offNominal")}
                      </Badge>
                    )}
                  </div>
                )}
              </div>
            );
          }}
        />
      )}
    </div>
  );
}

TestCaseList.displayName = "TestCaseList";
