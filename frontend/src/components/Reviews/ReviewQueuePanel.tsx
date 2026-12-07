/**
 * ARCH-L1-001 ReactFrontend — ReviewQueuePanel (COMP-RF-REV-001).
 *
 * HONEST SCOPE
 * ============
 * The LEFT half of the ReviewsView split view: the artifact-type filter, the
 * pending-count badges, the proposal/review bulk bar, the search toolbar and the
 * paginated queue itself.
 *
 * It is a PRESENTER. Every value it shows is owned by the host: `search`, `page`,
 * `selectedIds`, `bulkReason`, `bulkResult`, `bulkError` and `selectedId` all stay
 * in `ReviewsView`, because the host's queue-switch effect resets them together
 * and `handleSelect` (which lives with the detail pane's state) clears the
 * reason. A hook that owned half of them would split one reset contract.
 *
 * What DID move here (all three had no other consumer):
 *   - `toTitleCase` — only rendered the `<option>` labels below.
 *   - `bulkReportText` — only rendered the bulk result line below.
 *   - `REVIEWS_PAGE_SIZE` — re-exported, because the host still slices `paged`
 *     with it. Moving the constant without the slice would have split the
 *     page-size contract across two files; exporting it keeps ONE definition.
 *
 * DELIBERATELY NOT MOVED (deviation list):
 *   - `modeControls` arrives as a `ReactNode` prop. It is rendered by this panel
 *     AND by the suggestions branch of the host (`listPanel`), so it cannot be
 *     owned here without duplicating it.
 *   - `ARTIFACT_TYPE_OPTIONS` arrives as a prop: it is derived from
 *     `REVIEW_ACTION_CONFIG`, which the host still needs for
 *     `getActionTargets` and `resolveReviewBulkTransition`. Re-declaring the
 *     type list here would let the two drift.
 *   - The pagination slice (`paged`) is computed in the host, next to the
 *     `page` state it clamps.
 *
 * The markup is a byte-identical move of the previous inline JSX; the host CSS
 * module is imported on purpose so every class name resolves to the same token.
 */

import type { ReactNode } from "react";
import type { TFunction } from "i18next";
import { useTranslation } from "react-i18next";
import {
  type ReviewListItem,
  type WorkflowArtifactType,
} from "../../api/workflow-transitions";
import { ListToolbar } from "../shared/ListToolbar";
import {
  type ReviewBulkAction,
  type ReviewBulkResult,
} from "./review-bulk";
import type { ReviewQueueMode } from "./useReviewsData";
import styles from "./ReviewsView.module.css";

// UI-34 (Systemaudit 2026-08-27 AP-5): the queue rendered every loaded item
// in one unbounded `<ul>` with no pagination controls at all. This paginates
// what `useReviewsData` already loaded (mirrors the client-side pagination
// pattern other list views use); it does not change how many items are
// fetched per page from the backend — see the caveat on `PAGE_SIZE` in the
// component below.
export const REVIEWS_PAGE_SIZE = 20;

// REQ-168: render a workflow target state / entity type as a human label
// ("mitigated" -> "Mitigated", "test-case" -> "Test Case").
function toTitleCase(value: string): string {
  return value
    .split(/[-_\s]+/)
    .filter(Boolean)
    .map((word) => word.charAt(0).toUpperCase() + word.slice(1))
    .join(" ");
}

/**
 * The bulk-run sentence. The proposals wording is kept byte-identical; the
 * review queue names the decision that produced the report (#1196).
 */
function bulkReportText(
  result: {
    ok: number;
    failed: number;
    action?: ReviewBulkAction;
    mode: ReviewQueueMode;
  },
  t: TFunction,
): string {
  const { mode } = result;
  const done =
    mode === "proposals"
      ? t("workflow.proposal.bulkConfirmDone", { count: result.ok })
      : result.action === "reject"
        ? t("reviews.bulkRejectDone", { count: result.ok })
        : t("reviews.bulkApproveDone", { count: result.ok });
  if (result.failed === 0) return done;
  const failed =
    mode === "proposals"
      ? t("workflow.proposal.bulkConfirmFailed", { count: result.failed })
      : t("reviews.bulkFailed", { count: result.failed });
  return `${done}${mode === "proposals" ? " — " : ", "}${failed}`;
}

export interface ReviewQueuePanelProps {
  queueMode: ReviewQueueMode;
  /** REQ-168: the artifact type currently filtered on. */
  artifactType: WorkflowArtifactType;
  onArtifactTypeChange: (type: WorkflowArtifactType) => void;
  /** `Object.keys(REVIEW_ACTION_CONFIG)` — passed in so the list cannot drift. */
  artifactTypeOptions: readonly WorkflowArtifactType[];
  /** #1193: aggregate pending count for the workspace, or null while loading. */
  totalPendingCount: number | null;
  totalPendingCountLoading: boolean;
  /** ADR-019 / WP6: the shared mode switch, rendered above the queue. */
  modeControls: ReactNode;
  selectedIds: readonly string[];
  onToggleSelected: (id: string, checked: boolean) => void;
  isActing: boolean;
  onRunProposalBulk: () => void;
  onRunReviewBulk: (action: ReviewBulkAction) => void;
  /** #1196: the ONE reason typed for a review-queue bulk run. */
  bulkReason: string;
  onBulkReasonChange: (value: string) => void;
  bulkResult: ReviewBulkResult | null;
  bulkError: string | null;
  search: string;
  onSearchChange: (value: string) => void;
  /** Size of the filtered queue (not the loaded queue) — drives the count label. */
  filteredCount: number;
  /** Size of the loaded queue — the denominator of the count label. */
  itemCount: number;
  otherTypesPendingCount: number;
  isLoading: boolean;
  error: string | null;
  /** The current page's slice, computed (and clamped) by the host. */
  paged: ReviewListItem[];
  selectedId: string | null;
  onSelect: (id: string) => void;
  /** Already clamped to the valid range by the host. */
  page: number;
  totalPages: number;
  onPrevPage: () => void;
  onNextPage: () => void;
}

export function ReviewQueuePanel({
  queueMode,
  artifactType,
  onArtifactTypeChange,
  artifactTypeOptions,
  totalPendingCount,
  totalPendingCountLoading,
  modeControls,
  selectedIds,
  onToggleSelected,
  isActing,
  onRunProposalBulk,
  onRunReviewBulk,
  bulkReason,
  onBulkReasonChange,
  bulkResult,
  bulkError,
  search,
  onSearchChange,
  filteredCount,
  itemCount,
  otherTypesPendingCount,
  isLoading,
  error,
  paged,
  selectedId,
  onSelect,
  page,
  totalPages,
  onPrevPage,
  onNextPage,
}: ReviewQueuePanelProps): JSX.Element {
  const { t } = useTranslation();

  return (
    <div data-testid="reviews-list">
      <div className={styles.typeRow}>
        <label
          htmlFor="reviews-type-select"
          className={styles.typeLabel}
        >
          {t("reviews.typeLabel", "Type")}
        </label>
        <select
          id="reviews-type-select"
          data-testid="reviews-type-select"
          value={artifactType}
          onChange={(e) =>
            onArtifactTypeChange(e.target.value as WorkflowArtifactType)
          }
          className={styles.typeSelect}
        >
          {artifactTypeOptions.map((type) => (
            <option key={type} value={type}>
              {t(`reviews.type.${type}`, toTitleCase(type))}
            </option>
          ))}
        </select>
        {/* #1193: the per-type filter made the page look empty while 68
            approvals were pending elsewhere. The aggregate count answers "is
            anything waiting at all?" independent of the selected type. */}
        {!totalPendingCountLoading &&
          totalPendingCount !== null &&
          totalPendingCount > 0 && (
            <span
              className={styles.totalBadge}
              data-testid="reviews-total-pending"
            >
              {t("reviews.totalPending", { count: totalPendingCount })}
            </span>
          )}
      </div>

      {modeControls}

      {queueMode === "proposals" && selectedIds.length > 0 && (
        <button
          type="button"
          className="btn-primary"
          data-testid="reviews-bulk-confirm-btn"
          disabled={isActing}
          onClick={onRunProposalBulk}
        >
          {t("workflow.proposal.bulkConfirm")} ({selectedIds.length})
        </button>
      )}

      {/* #1196: bulk approve/reject in the regular review queue. The
          proposals block above keeps its historical single-button DOM; this
          one is the review-mode counterpart and shares nothing with it except
          the `selectedIds` state and the `bulkConfirm` loop.

          One reason for the whole batch on purpose: there is no batch
          transition endpoint, so the same string is sent as every per-item
          `change_reason` (see `confirmReviewItem`). Style-wise it reuses the
          toolbar row/field classes of the type filter above — the CSS module
          is shared, no new classes were introduced for it. */}
      {queueMode !== "proposals" && selectedIds.length > 0 && (
        <div className={styles.typeRow}>
          <label htmlFor="reviews-bulk-reason" className={styles.typeLabel}>
            {t("reviews.changeReasonLabel")}
          </label>
          <input
            id="reviews-bulk-reason"
            type="text"
            data-testid="reviews-bulk-reason-input"
            className={styles.typeSelect}
            value={bulkReason}
            onChange={(e) => onBulkReasonChange(e.target.value)}
            placeholder={t("reviews.changeReasonPlaceholder")}
            disabled={isActing}
          />
          <button
            type="button"
            data-testid="reviews-bulk-confirm-btn"
            className="btn-primary"
            disabled={isActing}
            onClick={() => onRunReviewBulk("approve")}
          >
            {t("reviews.approve")} ({selectedIds.length})
          </button>
          <button
            type="button"
            data-testid="reviews-bulk-reject-btn"
            className="btn-danger"
            disabled={isActing}
            onClick={() => onRunReviewBulk("reject")}
          >
            {t("reviews.reject")} ({selectedIds.length})
          </button>
        </div>
      )}
      {bulkResult && (
        <p role="status" data-testid="reviews-bulk-confirm-result">
          {bulkReportText(bulkResult, t)}
        </p>
      )}
      {/* #1193: the cause behind the "N failed" count — previously the
          rejection was swallowed entirely. */}
      {bulkError && (
        <p
          role="alert"
          data-testid="reviews-bulk-confirm-error"
          className={styles.errorText}
        >
          {t("reviews.bulkConfirmError")}: {bulkError}
        </p>
      )}

      <ListToolbar
        searchValue={search}
        onSearchChange={onSearchChange}
        searchPlaceholder={t("reviews.searchPlaceholder", "Search reviews...")}
        countLabel={`${filteredCount} / ${itemCount}`}
        testIdPrefix="reviews"
      />

      {/* #1193: "In other types there are N open approvals" — the default
          requirement filter can legitimately be empty while the workspace has
          dozens of pending items under other types. This hint turns a silent
          empty queue into a discoverable one. */}
      {!isLoading && !error && otherTypesPendingCount > 0 && (
        <p
          data-testid="reviews-other-types-hint"
          className={styles.mutedText}
        >
          {t("reviews.otherTypesHint", { count: otherTypesPendingCount })}
        </p>
      )}

      {isLoading && (
        <p role="status" className={styles.mutedText}>
          {t("loading")}
        </p>
      )}

      {error && (
        <p role="alert" data-testid="reviews-list-error" className={styles.errorText}>
          {error}
        </p>
      )}

      {!isLoading && !error && filteredCount === 0 && (
        <p data-testid="reviews-empty" className={styles.mutedText}>
          {t("reviews.empty", "No requirements pending review.")}
        </p>
      )}

      <ul className={styles.reviewList}>
        {paged.map((r) => (
          <li key={r.id} className={styles.reviewRow}>
            {/* #1196: the review queue now carries the same per-row selection
                the proposals queue has, over the same `selectedIds` state, so
                a reviewer can bulk approve/reject without switching modes.
                Each mode keeps its own element: the proposals one is pinned by
                the #1193 suites (test id `review-select-<id>`, plus its own
                click guard), this one is the review-mode affordance.

                Both stay siblings of the row button rather than children of it,
                so a tick can never reach the row's detail-pane click; that is
                why no separate propagation guard is repeated here. */}
            {queueMode === "proposals" && (
              <input
                type="checkbox"
                data-testid={`review-select-${r.id}`}
                checked={selectedIds.includes(r.id)}
                onChange={(e) => onToggleSelected(r.id, e.target.checked)}
                onClick={(e) => e.stopPropagation()}
              />
            )}
            {queueMode !== "proposals" && (
              <input
                type="checkbox"
                // The row title is this checkbox's accessible name; without it
                // a screen reader announces N identical unlabelled checkboxes.
                aria-label={r.title}
                data-testid="review-item-checkbox"
                checked={selectedIds.includes(r.id)}
                onChange={(e) => onToggleSelected(r.id, e.target.checked)}
              />
            )}
            <button
              type="button"
              data-testid={`review-list-item-${r.id}`}
              onClick={() => onSelect(r.id)}
              className={`btn-ghost ${styles.reviewItem} ${
                r.id === selectedId
                  ? styles.reviewItemSelected
                  : styles.reviewItemUnselected
              }`}
            >
              <div className={styles.reviewItemTitle}>{r.title}</div>
              {r.uid && (
                <div className={styles.reviewItemUid}>
                  {r.uid}
                </div>
              )}
              {/* #1089: every row in this queue is by definition in the
                  "proposed" state, so the badge is what tells the reviewer
                  *before* opening the item that the content came from the AI
                  rather than from a colleague. */}
              {queueMode === "proposals" && (
                <span
                  className={styles.proposalBadge}
                  data-testid={`review-proposal-badge-${r.id}`}
                >
                  {t("workflow.proposal.hintUnknown")}
                </span>
              )}
            </button>
          </li>
        ))}
      </ul>

      {filteredCount > REVIEWS_PAGE_SIZE && (
        <div
          data-testid="reviews-pagination"
          className={styles.paginationRow}
        >
          <button
            type="button"
            data-testid="reviews-pagination-prev"
            className="btn-secondary"
            disabled={page <= 1}
            onClick={onPrevPage}
          >
            {t("actions.previous", "Previous")}
          </button>
          <span className={styles.paginationIndicator}>
            {t("reviews.pageIndicator", {
              page,
              totalPages,
              defaultValue: `Page ${page} / ${totalPages}`,
            })}
          </span>
          <button
            type="button"
            data-testid="reviews-pagination-next"
            className="btn-secondary"
            disabled={page >= totalPages}
            onClick={onNextPage}
          >
            {t("actions.next", "Next")}
          </button>
        </div>
      )}
    </div>
  );
}
