/**
 * IcdList — left-panel navigation for ICDs (REQ-L2-ICD-001).
 *
 * Task 5.1 remodel: rows are <ArtifactRow> (ch. 12.3 — id/title, no level
 * badge since Icd has no level concept) instead of a bare <li>, and the
 * empty list vs. empty filter result render through <EmptyState> with
 * distinct text and actions (ch. 12.7/13.3). The page title, always-visible
 * summary and "New ICD" primary action live in <PageHeader> at the IcdView
 * level (ch. 12.1/12.2) — this component only owns search/sort and the row
 * list.
 *
 * Note: the Icd list-fetch type carries no `status` field (the WorkflowEngine
 * mirror only appears on IcdDetail, fetched per-artifact) — rows render
 * without a status badge, which <ArtifactRow> supports since Task 5.1.
 */
import { useState } from "react";
import { useTranslation } from "react-i18next";
import { useArtifactList } from "../../hooks/useArtifactList";
import { ListToolbar } from "../shared/ListToolbar";
import { ArtifactRow } from "../shared/ArtifactRow";
import { EmptyState } from "../shared/EmptyState";
import type { Icd } from "../../api/icds";
import { shortId } from "./icd-view-shared";
import styles from "./IcdList.module.css";

interface IcdListProps {
  items: Icd[];
  selectedId?: string;
  onSelect: (icd: Icd) => void;
  onCreateNew: () => void;
}

type SortKey = "default" | "title" | "created";

function sortItems(list: Icd[], sortKey: SortKey): Icd[] {
  const sorted = [...list];
  switch (sortKey) {
    case "title":
      sorted.sort((a, b) => (a.name ?? "").localeCompare(b.name ?? ""));
      break;
    case "created":
      sorted.sort((a, b) => (b.created_at || "").localeCompare(a.created_at || ""));
      break;
  }
  return sorted;
}

/**
 * Module-scope predicate, stable across renders — search matches the ICD
 * name only (there is no status field on the list payload, see file header).
 */
function matchesIcd(icd: Icd, q: string): boolean {
  return !q || (icd.name ?? "").toLowerCase().includes(q);
}

export function IcdList({ items, selectedId, onSelect, onCreateNew }: IcdListProps): JSX.Element {
  const { t } = useTranslation();
  const [listSearch, setListSearch] = useState("");
  const [sortKey, setSortKey] = useState<SortKey>("default");

  // Phase 3a (F-13): shared `visible = filter → sortItems` chain — see
  // useArtifactList. No `toNode`/`getKey`: this list renders bare
  // <ArtifactRow>s, not a WorkspaceTree.
  const { visible } = useArtifactList({
    items,
    query: listSearch,
    filter: matchesIcd,
    sortItems,
    sortKey,
  });

  const hasActiveListControls = Boolean(listSearch);

  const resetFilters = (): void => {
    setListSearch("");
  };

  return (
    <div data-testid="icd-list">
      <ListToolbar
        testIdPrefix="icd-list"
        searchValue={listSearch}
        onSearchChange={setListSearch}
        searchPlaceholder={t("editor.searchPlaceholder", "Search...")}
        sortValue={sortKey}
        sortOptions={[
          { value: "default", label: t("editor.sortDefault", "Default") },
          { value: "title", label: t("editor.sortTitleAsc", "Title (A-Z)") },
          { value: "created", label: t("editor.sortUpdatedDesc", "Recently Updated") },
        ]}
        onSortChange={(v) => setSortKey(v as SortKey)}
        sortLabel={t("editor.sortLabel", "Sort by")}
        countLabel={
          hasActiveListControls
            ? t("editor.filteredCount", { shown: visible.length, total: items.length })
            : String(items.length)
        }
      />

      {items.length === 0 ? (
        <EmptyState
          variant="empty"
          // Pairs with the populated container's `icds-list` below. Both names
          // are the ICD view's public E2E contract (icd-ui.spec.ts,
          // waterkettle-fullblown.spec.ts); the EmptyState refactor (#323)
          // renamed only this half to "icd-list-empty", which left every
          // "list or empty placeholder is on the page" assertion failing on an
          // empty workspace.
          testId="icds-empty"
          title={t("icds.emptyTitle", "No ICDs yet")}
          // #27: the description does not just say what an ICD is, it tells
          // the user how to create the first one — the button already exists
          // (this EmptyState's own "+ New ICD" action, mirrored by the
          // PageHeader's `create-icd-btn` above).
          description={t(
            "icds.emptyDescription",
            'Interface Control Documents capture the contract between two architecture elements. Create your first ICD with the "New ICD" button.'
          )}
          actions={[
            {
              label: t("icds.create", "New ICD"),
              prefixWithPlus: true,
              onClick: onCreateNew,
              testId: "icd-list-empty-create",
            },
          ]}
        />
      ) : visible.length === 0 ? (
        <EmptyState variant="no-match" testId="icd-list-no-match" onResetFilters={resetFilters} />
      ) : (
        <div className={styles.rows} data-testid="icds-list">
          {visible.map((icd) => {
            const isSelected = icd.id === selectedId;
            return (
              <ArtifactRow
                key={icd.id}
                idFallback={shortId(icd.id)}
                title={icd.name?.trim() || t("icds.unnamed", "Untitled")}
                selected={isSelected}
                onClick={() => onSelect(icd)}
                testId={`icd-item-${icd.id}`}
              />
            );
          })}
        </div>
      )}
    </div>
  );
}

IcdList.displayName = "IcdList";
