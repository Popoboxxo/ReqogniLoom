/**
 * useReviewSelection — the bulk-selection slice of the ReviewsView queue.
 *
 * HONEST SCOPE
 * ============
 * Extracted from `ReviewsView` (P7) because it is the one part of the queue that
 * carries SECURITY/CONSISTENCY rules rather than presentation:
 *
 *   - FE-02 (#audit 2026-12-04): a selected id that is no longer in the loaded
 *     queue must not stay actionable. The transition API resolves the workspace
 *     from the item, so a stale cross-workspace selection would fire real writes
 *     into another workspace.
 *   - #1196: the queue-switch reset. `selectedIds` and the batch reason/result
 *     describe the queue that is on screen; switching artifact type, search term,
 *     workspace or list mode must clear them together, or a "N confirmed" toast
 *     and a typed batch reason survive into a queue they never applied to.
 *
 * What stays in the host (deviation list):
 *   - `page` / `setPage`. The reset effect clears the page too, but `page` is
 *     also read by the pagination slice (`paged`), which the host computes. The
 *     hook therefore receives `resetPage` instead of owning the state; the host
 *     passes a `useCallback`-stable callback so the effect keeps the original
 *     dependency semantics.
 *   - `changeReason`. It belongs to the item open in the detail pane and is
 *     reset by `handleSelect`, deliberately NOT shared with the batch reason
 *     (#1196) — sharing it would wipe a typed batch reason the moment a reviewer
 *     clicks a row to inspect it mid-selection.
 *
 * This hook owns state and effects only; it renders nothing.
 */

import { useCallback, useEffect, useState } from "react";
import type {
  ReviewListItem,
  WorkflowArtifactType,
} from "../../api/workflow-transitions";
import type { ReviewBulkResult } from "./review-bulk";

export interface UseReviewSelectionOptions {
  /** The loaded queue — the only ids that may stay selected (FE-02). */
  items: readonly ReviewListItem[];
  search: string;
  artifactType: WorkflowArtifactType;
  /** `ReviewsListMode` in the host; typed loosely here so the hook stays generic. */
  listMode: string;
  workspaceId: string | undefined;
  /** Part of the same queue-switch contract (#1196): reset the page as well. */
  resetPage: () => void;
}

export interface ReviewSelection {
  selectedIds: readonly string[];
  clearSelection: () => void;
  toggleSelectedId: (id: string, checked: boolean) => void;
  bulkReason: string;
  setBulkReason: (value: string) => void;
  bulkResult: ReviewBulkResult | null;
  setBulkResult: (result: ReviewBulkResult | null) => void;
  bulkError: string | null;
  setBulkError: (message: string | null) => void;
}

export function useReviewSelection({
  items,
  search,
  artifactType,
  listMode,
  workspaceId,
  resetPage,
}: UseReviewSelectionOptions): ReviewSelection {
  const [selectedIds, setSelectedIds] = useState<readonly string[]>([]);
  const [bulkResult, setBulkResult] = useState<ReviewBulkResult | null>(null);
  // #1193: the first failure reason of the last bulk confirm, surfaced inline
  // instead of being swallowed behind a bare "N failed" count.
  const [bulkError, setBulkError] = useState<string | null>(null);
  // #1196: the ONE reason typed for a review-queue bulk run.
  const [bulkReason, setBulkReason] = useState("");

  useEffect(() => {
    resetPage();
    setSelectedIds([]);
    // #1196: the batch reason describes the selection that is being cleared
    // here, so it must not survive into the next queue.
    setBulkReason("");
    // Security review minor: without this the "N proposals confirmed" toast
    // survived a switch to a different artifact type or back to review mode,
    // where it describes a run against a queue that is no longer on screen.
    setBulkResult(null);
    setBulkError(null);
  }, [search, artifactType, listMode, workspaceId, resetPage]);

  // FE-02: a selected id that is no longer in the loaded queue (workspace
  // switch, item decided elsewhere, filter change) must not stay actionable —
  // otherwise the bulk bar advertises and posts transitions for foreign rows.
  useEffect(() => {
    setSelectedIds((prev) => {
      if (prev.length === 0) return prev;
      const available = new Set(items.map((item) => item.id));
      const next = prev.filter((id) => available.has(id));
      return next.length === prev.length ? prev : next;
    });
  }, [items]);

  const clearSelection = useCallback((): void => {
    setSelectedIds([]);
  }, []);

  // #1196: add/remove one row id from the bulk selection. Shared by both
  // queues so a selection behaves identically in either mode.
  const toggleSelectedId = useCallback((id: string, checked: boolean): void => {
    setSelectedIds((prev) =>
      checked ? [...prev, id] : prev.filter((existing) => existing !== id),
    );
  }, []);

  return {
    selectedIds,
    clearSelection,
    toggleSelectedId,
    bulkReason,
    setBulkReason,
    bulkResult,
    setBulkResult,
    bulkError,
    setBulkError,
  };
}
