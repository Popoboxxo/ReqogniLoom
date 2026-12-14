/**
 * ChangeRequestAddendumSection — the free-text addendum editor (S6.2).
 *
 * Extracted from `ChangeRequestDetailView` (repowise health finding: one
 * 831-line component with CCN 104). The addendum is explicitly *not* gate
 * relevant; the container keeps the drafts, the save request and the focus
 * management, this component renders them.
 *
 * leaf_id: COMP-AS-021 (ChangeRequest read surface)
 * req_id:  REQ-157 (Change Request / CCB), AC-14
 */
import type { RefObject } from "react";
import { useTranslation } from "react-i18next";

import type { ChangeRequest } from "../../api/change-requests";
import { MarkdownText } from "./MarkdownText";
import styles from "./ChangeRequests.module.css";

export interface ChangeRequestAddendumSectionProps {
  detail: ChangeRequest;
  canEdit: boolean;
  open: boolean;
  assessmentDraft: string;
  reasonDraft: string;
  saving: boolean;
  error: string | null;
  headingRef: RefObject<HTMLHeadingElement | null>;
  reasonRef: RefObject<HTMLTextAreaElement | null>;
  onToggle: () => void;
  onAssessmentChange: (value: string) => void;
  onReasonChange: (value: string) => void;
  onSave: () => void;
  onCancel: () => void;
}

export function ChangeRequestAddendumSection({
  detail,
  canEdit,
  open,
  assessmentDraft,
  reasonDraft,
  saving,
  error,
  headingRef,
  reasonRef,
  onToggle,
  onAssessmentChange,
  onReasonChange,
  onSave,
  onCancel,
}: ChangeRequestAddendumSectionProps): JSX.Element {
  const { t } = useTranslation();

  return (
    <section
      className={styles.section}
      aria-labelledby="change-request-addendum-heading"
      data-testid="change-request-addendum"
    >
      <div className={styles.sectionHeadRow}>
        <h2
          id="change-request-addendum-heading"
          ref={headingRef}
          tabIndex={-1}
          className={styles.sectionHeading}
        >
          {t("changeRequests.summary.addendumHeading")}{" "}
          <span className={styles.badgeNote}>
            {t("changeRequests.summary.addendumNotGateRelevant")}
          </span>
        </h2>
        {canEdit ? (
          <button
            type="button"
            className="btn-secondary"
            data-testid="change-request-addendum-toggle"
            aria-expanded={open}
            aria-controls="change-request-addendum-region"
            onClick={onToggle}
          >
            {t("changeRequests.summary.edit")}
          </button>
        ) : (
          <p className={styles.gateNote} data-testid="change-request-addendum-readonly">
            {t("changeRequests.summary.readOnly")}
          </p>
        )}
      </div>

      {detail.impact_assessment ? (
        <MarkdownText testId="change-request-addendum-text">
          {detail.impact_assessment}
        </MarkdownText>
      ) : (
        <p className={styles.muted}>{t("changeRequests.summary.addendumEmpty")}</p>
      )}

      {open ? (
        <div
          id="change-request-addendum-region"
          className={styles.addendumEditor}
          data-testid="change-request-addendum-editor"
        >
          {detail.impact_override_reason ? (
            <p className={styles.hint}>
              {t("changeRequests.provenance.label")}: {detail.impact_override_reason}
            </p>
          ) : null}
          <label className={styles.formLabel} htmlFor="change-request-addendum-input">
            {t("changeRequests.summary.addendumHeading")}
          </label>
          <textarea
            id="change-request-addendum-input"
            className="field-textarea"
            rows={5}
            value={assessmentDraft}
            data-testid="change-request-addendum-input"
            onChange={(event) => onAssessmentChange(event.target.value)}
          />
          <label className={styles.formLabel} htmlFor="change-request-addendum-reason">
            {t("changeRequests.summary.reasonLabel")}
          </label>
          <p className={styles.hint}>{t("changeRequests.summary.reasonHint")}</p>
          <textarea
            id="change-request-addendum-reason"
            ref={reasonRef}
            className="field-textarea"
            rows={2}
            value={reasonDraft}
            aria-invalid={error !== null}
            data-testid="change-request-addendum-reason"
            onChange={(event) => onReasonChange(event.target.value)}
            required
          />
          {error ? (
            <p
              className={styles.stateError}
              role="alert"
              data-testid="change-request-addendum-error"
            >
              {error}
            </p>
          ) : null}
          <div className={styles.actionRow}>
            <button
              type="button"
              className="btn-primary"
              data-testid="change-request-addendum-save"
              aria-busy={saving}
              disabled={saving}
              onClick={onSave}
            >
              {t("changeRequests.summary.save")}
            </button>
            <button
              type="button"
              className="btn-secondary"
              data-testid="change-request-addendum-cancel"
              onClick={onCancel}
            >
              {t("changeRequests.summary.cancel")}
            </button>
          </div>
        </div>
      ) : null}
    </section>
  );
}
