/**
 * ARCH-L1-001 ReactFrontend — ReviewDetailPane (COMP-RF-REV-001).
 *
 * HONEST SCOPE
 * ============
 * This is the right-hand half of the ReviewsView split view: the Details/History
 * tabs, the diff toggle, the change-reason field, the approval gate hint and the
 * Approve/Reject pair plus the signature dialog they can open.
 *
 * It is a PRESENTER. It owns no state: `tab`, `showDiff`, `changeReason`,
 * `isActing`, `pendingTransition` and `selectedId` all stay in the host
 * (`ReviewsView`), because the host's selection/queue effects read them
 * (`handleSelect` resets the tab, the diff and the reason; the queue-switch
 * effect clears them wholesale). Lifting them here would split one reset
 * contract across two modules for no gain.
 *
 * What DID move here:
 *   - `DIFF_KIND` — the artifact-type → ArtifactDiff-kind map. The diff toggle is
 *     the only consumer, so the map followed the JSX.
 *   - `getActionLabels` / `getDisabledReason` — both operate exclusively on the
 *     values the buttons render (target state, resolved transition, loading
 *     flag). Nothing else in the host reads them.
 *
 * DELIBERATELY NOT MOVED (deviation list):
 *   - The `!selected` gate stays in the host: #2218 requires that the detail
 *     pane does not exist at all without a selection, which is a SplitView
 *     layout decision, not a pane decision.
 *   - `findTransition` stays in the host: the shared Approval/Reject dispatcher
 *     (`handleAction`) and the bulk resolver both use it.
 *   - The transition POST itself (`runTransition`) stays in the host: it writes
 *     `isActing`/`actionError`/`pendingTransition`/`changeReason` together.
 *
 * The markup is a byte-identical move of the previous inline JSX; the host CSS
 * module is imported here on purpose so every class name resolves to the same
 * generated token as before.
 */

import type { TFunction } from "i18next";
import { useTranslation } from "react-i18next";
import { type AllowedTransition } from "../../api/requirements";
import { type ReviewListItem, type WorkflowArtifactType } from "../../api/workflow-transitions";
import { ArtifactDiff, type DiffEntityType } from "../ArtifactDiff/ArtifactDiff";
import { getWorkflowStatusLabel } from "../../utils/workflowStatus";
import { ReviewHistoryPanel } from "./ReviewHistoryPanel";
import { ReviewMemorySummary } from "./ReviewMemorySummary";
import { SignatureDialog } from "./SignatureDialog";
import type { ReviewsData } from "./useReviewsData";
import styles from "./ReviewsView.module.css";

export type ReviewTab = "details" | "history";

// REQ-167: map the workflow artifact type to the ArtifactDiff entity kind so
// the shared diff renderer labels/routes correctly for every entity type.
//
// Total map keyed by every `WorkflowArtifactType`: a type without a diff
// contract has an explicit `null` entry, so adding a new workflow artifact
// type to the union is a compile error here instead of a silent omission.
// Both render sites below check truthiness, so a `null` entry simply hides
// the "View Diff" button and the diff panel (same behaviour as the previous
// `Partial<…>` map).
//
// Plan S6.14: `change-request` is deliberately `null`. `ChangeRequestViewSet`
// exposes `transitions/` and `workflow-history/` but no `diff/` or `versions/`
// endpoint (it is not an `ArtifactVersion`-backed entity), so offering the
// diff toggle for a CR would only produce a broken request.
// #2448: `test-plan` is deliberately `null` as well. `TestPlanViewSet`
// exposes `transitions/` and `workflow-history/` but no `diff/` or `versions/`
// endpoint, for the same reason.
export const DIFF_KIND: Record<WorkflowArtifactType, DiffEntityType | null> = {
  requirement: "requirement",
  need: "stakeholderNeed",
  adr: "adr",
  "test-case": "testCase",
  risk: "risk",
  issue: "issue",
  architecture: "architecture",
  icd: "icd",
  glossary: "glossary",
  diagram: "diagram",
  // Issue #372: ArtifactKind (shared/ArtifactInspector/types.ts) already
  // defines "goal"/"mainGoal" diff kinds; wire them here so ArtifactDiff
  // labels/routes correctly. GH-1200 closed the backend gap this comment used
  // to flag: GoalViewSet/MainGoalViewSet now expose a `diff` action alongside
  // `versions` (ArtifactDiffService.diff_for_goal/.diff_for_main_goal), so
  // "View Diff" fetches a real field-level diff for these two types too.
  goal: "goal",
  "main-goal": "mainGoal",
  "change-request": null,
  "test-plan": null,
};

/** Why an Approve/Reject button is disabled, or undefined when it is not. */
function getDisabledReason(
  targetState: string,
  allowed: AllowedTransition | undefined,
  hasSelection: boolean,
  transitionsLoading: boolean,
  transitions: ReviewsData["transitions"],
  t: TFunction
): string | undefined {
  if (!hasSelection) return undefined;
  if (transitionsLoading) {
    return t("reviews.disabledLoading", "Loading available actions...");
  }
  if (allowed) return undefined;
  if (transitions && transitions.current_state === targetState) {
    return t("reviews.disabledAlreadyInState", {
      state: getWorkflowStatusLabel(targetState, t),
      defaultValue: `Already ${getWorkflowStatusLabel(targetState, t)}.`,
    });
  }
  return t(
    "reviews.transitionUnavailable",
    "This transition is not available (role or workflow configuration)."
  );
}

/** Detail-pane button labels: generic copy for the default pair, concrete state name otherwise. */
function getActionLabels(
  approveTarget: string,
  rejectTarget: string,
  t: TFunction
): { approveLabel: string; rejectLabel: string } {
  return {
    approveLabel:
      approveTarget === "approved"
        ? t("reviews.approve", "Approve")
        : getWorkflowStatusLabel(approveTarget, t),
    rejectLabel:
      rejectTarget === "draft"
        ? t("reviews.reject", "Reject")
        : getWorkflowStatusLabel(rejectTarget, t),
  };
}

export interface ReviewDetailPaneProps {
  /** The item open in the detail pane (the host only renders this pane for one). */
  item: ReviewListItem;
  artifactType: WorkflowArtifactType;
  tab: ReviewTab;
  onTabChange: (tab: ReviewTab) => void;
  /** #1089: AI-proposal origin hint, or null for a non-proposal item. */
  proposalOrigin: string | null;
  transitions: ReviewsData["transitions"];
  transitionsLoading: boolean;
  /** REQ-168: resolved approve/reject targets for the visible queue. */
  approveTarget: string;
  rejectTarget: string;
  /**
   * The host's `findTransition` result for each target. Passed in rather than
   * re-resolved here so the lookup keeps exactly one definition in the feature.
   */
  approveAllowed: AllowedTransition | undefined;
  rejectAllowed: AllowedTransition | undefined;
  changeReason: string;
  onChangeReason: (value: string) => void;
  actionError: string | null;
  isActing: boolean;
  showDiff: boolean;
  onToggleDiff: () => void;
  onCloseDiff: () => void;
  diffFetcher: ReviewsData["diff"];
  versionsFetcher: ReviewsData["versions"];
  history: ReviewsData["history"];
  historyLoading: boolean;
  historyError: string | null;
  onAction: (targetState: string) => void;
  pendingTransition: AllowedTransition | null;
  onCloseSignature: () => void;
  onSubmitSignature: (credential: string, reason: string) => Promise<void>;
}

export function ReviewDetailPane({
  item,
  artifactType,
  tab,
  onTabChange,
  proposalOrigin,
  transitions,
  transitionsLoading,
  approveTarget,
  rejectTarget,
  approveAllowed,
  rejectAllowed,
  changeReason,
  onChangeReason,
  actionError,
  isActing,
  showDiff,
  onToggleDiff,
  onCloseDiff,
  diffFetcher,
  versionsFetcher,
  history,
  historyLoading,
  historyError,
  onAction,
  pendingTransition,
  onCloseSignature,
  onSubmitSignature,
}: ReviewDetailPaneProps): JSX.Element {
  const { t } = useTranslation();

  const { approveLabel, rejectLabel } = getActionLabels(approveTarget, rejectTarget, t);
  // UI-34: a disabled button used to give no reason. `getDisabledReason`
  // surfaces the one distinguishable case (already in the target state) and
  // otherwise names the two remaining possibilities together.
  const approveDisabledReason = getDisabledReason(
    approveTarget,
    approveAllowed,
    true,
    transitionsLoading,
    transitions,
    t
  );
  const rejectDisabledReason = getDisabledReason(
    rejectTarget,
    rejectAllowed,
    true,
    transitionsLoading,
    transitions,
    t
  );

  return (
    <div data-testid="review-detail">
      <div className={styles.detailTabRow}>
        <button
          type="button"
          data-testid="review-detail-tab-details"
          className={tab === "details" ? "btn-primary" : "btn-secondary"}
          onClick={() => onTabChange("details")}
        >
          {t("reviews.tabDetails", "Details")}
        </button>
        <button
          type="button"
          data-testid="review-detail-tab-history"
          className={tab === "history" ? "btn-primary" : "btn-secondary"}
          onClick={() => onTabChange("history")}
        >
          {t("reviews.tabHistory", "History")}
        </button>
      </div>

      {tab === "history" ? (
        <ReviewHistoryPanel entries={history} isLoading={historyLoading} error={historyError} />
      ) : (
        <>
          <h2 className={styles.detailTitle}>{item.title}</h2>
          {proposalOrigin && (
            <p className={styles.proposalOrigin} data-testid="review-proposal-origin">
              {proposalOrigin}
            </p>
          )}
          <p className={styles.detailDescription}>{item.description}</p>

          {DIFF_KIND[artifactType] ? (
            <button
              type="button"
              data-testid="review-view-diff-btn"
              className={showDiff ? "btn-primary" : "btn-secondary"}
              onClick={onToggleDiff}
            >
              {showDiff ? t("editor.hideDiff") : t("editor.viewDiff")}
            </button>
          ) : null}

          {showDiff && DIFF_KIND[artifactType] ? (
            <ArtifactDiff
              entityId={item.id}
              entityType={DIFF_KIND[artifactType] as DiffEntityType}
              // GH-1200: Goal/MainGoal expose their revisions in the
              // `sequence_number` namespace (1..N); `version` is the
              // never-incremented optimistic-lock counter, so passing it made
              // ArtifactDiff seed to === from and fetch nothing. Prefer the
              // sequence number when the backend supplies it.
              currentVersion={item.sequence_number ?? item.version ?? 1}
              diffFetcher={diffFetcher}
              versionsFetcher={versionsFetcher}
              onClose={onCloseDiff}
            />
          ) : null}

          <div className={styles.changeReasonSlot}>
            <label htmlFor="review-change-reason" className={styles.changeReasonLabel}>
              {t("reviews.changeReasonLabel", "Reason")}
            </label>
            <textarea
              id="review-change-reason"
              data-testid="review-change-reason-input"
              value={changeReason}
              onChange={(e) => onChangeReason(e.target.value)}
              placeholder={t(
                "reviews.changeReasonPlaceholder",
                "Why are you approving/rejecting this requirement?"
              )}
              rows={3}
              className={styles.changeReasonInput}
              disabled={isActing}
            />
          </div>

          {actionError && (
            <p role="alert" data-testid="review-action-error" className={styles.errorText}>
              {actionError}
            </p>
          )}

          {/* GitHub #1192: Rule 5 can refuse an approval while the preset's
              mandatory fields are empty — the transition is still listed as
              allowed, so the button gives no hint until the POST 400s. Explain
              the gate up front; the artifact form marks the concrete fields.
              The hint's `id` lets the Approve button reference it below, so the
              explanation reaches assistive tech too, not only sighted users. */}
          {approveAllowed ? (
            <p id="review-gate-hint" data-testid="review-gate-hint" className={styles.mutedText}>
              {t("reviews.gateHint")}
            </p>
          ) : null}

          <ReviewMemorySummary />

          <div className={styles.detailActions}>
            <button
              type="button"
              data-testid="review-approve-btn"
              className="btn-primary"
              disabled={isActing || transitionsLoading || !approveAllowed}
              aria-describedby={approveAllowed ? "review-gate-hint" : undefined}
              onClick={() => onAction(approveTarget)}
              title={!isActing ? approveDisabledReason : undefined}
              aria-label={
                !isActing && approveDisabledReason
                  ? `${approveLabel}: ${approveDisabledReason}`
                  : undefined
              }
            >
              {isActing ? t("reviews.approving", "Approving...") : approveLabel}
            </button>
            <button
              type="button"
              data-testid="review-reject-btn"
              className="btn-danger"
              disabled={isActing || transitionsLoading || !rejectAllowed}
              onClick={() => onAction(rejectTarget)}
              title={!isActing ? rejectDisabledReason : undefined}
              aria-label={
                !isActing && rejectDisabledReason
                  ? `${rejectLabel}: ${rejectDisabledReason}`
                  : undefined
              }
            >
              {isActing ? t("reviews.rejecting", "Rejecting...") : rejectLabel}
            </button>
          </div>
        </>
      )}

      {pendingTransition && (
        <SignatureDialog
          isOpen
          targetState={pendingTransition.target_state}
          requiresChangeReason={pendingTransition.requires_change_reason}
          initialChangeReason={changeReason}
          onClose={onCloseSignature}
          onSubmit={onSubmitSignature}
        />
      )}
    </div>
  );
}
