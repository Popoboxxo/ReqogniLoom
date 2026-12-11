/**
 * #424 (spec section 4.5 / 7.4.1) — the `pending_ai_review` read-out for the
 * coverage surface, plus the `include_unreviewed_ai` raw-view opt-in.
 *
 * `pending_ai_review` counts the distinct TestCase artifacts excluded from
 * coverage **only** because they are `ai_generated` and not yet `reviewed`
 * (the false-green pair from #424). It is `0` in the raw view
 * (`include_unreviewed_ai=true`), where unreviewed AI tests count again.
 *
 * Scope guardrail: the spec only defines this opt-in on the coverage-report
 * contract, so the toggle is exposed **only here**, next to the number it
 * changes — never as a global list/settings switch.
 *
 * Presentational since #2331: the summary is fetched once by
 * `useCoverageSummary` and shared with the ratio/target/traffic-light line, so
 * this note and the traffic light always describe the same measurement.
 *
 * States handled: no summary yet (loading or fail-open error → renders
 * nothing), empty (no unreviewed AI test case and raw view off → renders
 * nothing), success (count + toggle).
 */

import { useTranslation } from "react-i18next";

import type { RequirementCoverageSummary } from "../../api/requirements";
import styles from "./PendingAiReviewNote.module.css";

export interface PendingAiReviewNoteProps {
  summary: RequirementCoverageSummary | null;
  includeUnreviewedAi: boolean;
  onToggleIncludeUnreviewedAi: (value: boolean) => void;
}

export function PendingAiReviewNote({
  summary,
  includeUnreviewedAi,
  onToggleIncludeUnreviewedAi,
}: PendingAiReviewNoteProps): JSX.Element | null {
  const { t } = useTranslation();

  if (!summary) return null;

  const pending = summary.pending_ai_review ?? 0;
  // "empty" = nothing excluded and raw view off -> no note at all. Once the
  // raw view is on the note must stay visible, or the user could never switch
  // it back off (pending drops to 0 in that view).
  if (pending === 0 && !includeUnreviewedAi) return null;

  return (
    <div className={styles.note} data-testid="coverage-pending-ai-review">
      {pending > 0 ? (
        <span className={styles.count} data-testid="coverage-pending-ai-review-count">
          {t("traceability.pendingAiReview", { count: pending })}
        </span>
      ) : null}
      <label className={styles.toggle}>
        <input
          type="checkbox"
          data-testid="coverage-include-unreviewed-ai"
          checked={includeUnreviewedAi}
          onChange={(event) => onToggleIncludeUnreviewedAi(event.target.checked)}
        />
        {t("traceability.includeUnreviewedAi")}
      </label>
    </div>
  );
}

PendingAiReviewNote.displayName = "PendingAiReviewNote";
