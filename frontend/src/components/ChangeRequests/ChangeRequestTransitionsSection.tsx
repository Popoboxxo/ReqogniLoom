/**
 * ChangeRequestTransitionsSection — the CCB workflow action block (S6.11).
 *
 * Extracted from `ChangeRequestDetailView` (repowise health finding: one
 * 831-line component with CCN 104). Presentational: every piece of state and
 * every request stays in the container, this component only renders the
 * allowed transitions, the reason form and the error/status copy.
 *
 * leaf_id: COMP-AS-021 (ChangeRequest read surface)
 * req_id:  REQ-157 (Change Request / CCB), AC-14
 */
import type { RefObject } from "react";
import { useTranslation } from "react-i18next";

import type {
  WorkflowAllowedTransition,
  WorkflowTransitionsResponse,
} from "../../api/workflow-transitions";
import { resolveBadgeVariant } from "../../utils/statusBadge";
import { getWorkflowStatusLabel } from "../../utils/workflowStatus";
import { Badge } from "../shared/Badge";
import { resolveImpactErrorCopy } from "./error-copy";
import styles from "./ChangeRequests.module.css";

export interface ChangeRequestTransitionsSectionProps {
  transitions: WorkflowTransitionsResponse | null;
  loading: boolean;
  busy: boolean;
  pending: WorkflowAllowedTransition | null;
  reason: string;
  reasonMissing: boolean;
  error: unknown;
  message: string | null;
  /** Why an empty/allowed list is not actionable, when it is not. */
  unavailableReason: string | null;
  headingRef: RefObject<HTMLHeadingElement | null>;
  reasonRef: RefObject<HTMLTextAreaElement | null>;
  onSelect: (transition: WorkflowAllowedTransition) => void;
  onConfirm: () => void;
  onCancel: () => void;
  onReasonChange: (value: string) => void;
}

export function ChangeRequestTransitionsSection({
  transitions,
  loading,
  busy,
  pending,
  reason,
  reasonMissing,
  error,
  message,
  unavailableReason,
  headingRef,
  reasonRef,
  onSelect,
  onConfirm,
  onCancel,
  onReasonChange,
}: ChangeRequestTransitionsSectionProps): JSX.Element {
  const { t } = useTranslation();
  const errorCopy = error ? resolveImpactErrorCopy(error) : null;

  return (
    <section
      className={styles.section}
      aria-labelledby="change-request-transitions-heading"
      data-testid="change-request-transitions"
    >
      <div className={styles.sectionHeadRow}>
        <h2
          id="change-request-transitions-heading"
          ref={headingRef}
          tabIndex={-1}
          className={styles.sectionHeading}
        >
          {t("changeRequests.transitions.heading")}
        </h2>
        {transitions?.current_state ? (
          <Badge variant={resolveBadgeVariant(transitions.current_state)}>
            {transitions.current_state}
          </Badge>
        ) : null}
      </div>

      {loading ? (
        <p className={styles.muted} data-testid="change-request-transitions-loading">
          {t("changeRequests.transitions.loading")}
        </p>
      ) : null}

      {!loading && transitions === null ? (
        <p className={styles.gateNote} data-testid="change-request-transitions-unavailable">
          {t("changeRequests.transitions.unavailable")}
        </p>
      ) : null}

      {!loading && transitions !== null && transitions.allowed_transitions.length === 0 ? (
        <p className={styles.gateNote} data-testid="change-request-transitions-none">
          {unavailableReason ?? t("changeRequests.transitions.noActions")}
        </p>
      ) : null}

      {transitions && transitions.allowed_transitions.length > 0 ? (
        <div className={styles.actionRow} data-testid="change-request-transition-actions">
          {transitions.allowed_transitions.map((transition) => (
            <button
              key={transition.target_state}
              type="button"
              className={transition.target_state === "approved" ? "btn-primary" : "btn-secondary"}
              data-testid={`change-request-transition-${transition.target_state}`}
              aria-busy={busy || undefined}
              disabled={busy}
              onClick={() => onSelect(transition)}
            >
              {getWorkflowStatusLabel(transition.target_state, t)}
            </button>
          ))}
        </div>
      ) : null}

      {unavailableReason && transitions && transitions.allowed_transitions.length > 0 ? (
        <p className={styles.gateNote} data-testid="change-request-transitions-role-reason">
          {unavailableReason}
        </p>
      ) : null}

      {pending ? (
        <div className={styles.addendumEditor} data-testid="change-request-transition-reason">
          <label className={styles.formLabel} htmlFor="change-request-transition-reason-input">
            {t("changeRequests.transitions.reasonLabel")}
          </label>
          <p className={styles.hint}>{t("changeRequests.transitions.reasonHint")}</p>
          <textarea
            id="change-request-transition-reason-input"
            ref={reasonRef}
            className="field-textarea"
            rows={2}
            value={reason}
            aria-invalid={reasonMissing}
            data-testid="change-request-transition-reason-input"
            onChange={(event) => onReasonChange(event.target.value)}
            required
          />
          {reasonMissing ? (
            <p
              className={styles.stateError}
              role="alert"
              data-testid="change-request-transition-reason-error"
            >
              {t("changeRequests.transitions.reasonRequired")}
            </p>
          ) : null}
          <div className={styles.actionRow}>
            <button
              type="button"
              className="btn-primary"
              data-testid="change-request-transition-confirm"
              aria-busy={busy || undefined}
              disabled={busy}
              onClick={onConfirm}
            >
              {t("changeRequests.transitions.confirm")}
            </button>
            <button
              type="button"
              className="btn-secondary"
              data-testid="change-request-transition-cancel"
              disabled={busy}
              onClick={onCancel}
            >
              {t("changeRequests.transitions.cancel")}
            </button>
          </div>
        </div>
      ) : null}

      {errorCopy ? (
        <p className={styles.stateError} role="alert" data-testid="change-request-transition-error">
          {t(`changeRequests.errors.${errorCopy.key}`)}
          {errorCopy.serverMessage ? (
            <span className={styles.hint}> {errorCopy.serverMessage}</span>
          ) : null}
        </p>
      ) : null}

      {message ? (
        <p
          className={styles.statusRegion}
          role="status"
          aria-live="polite"
          data-testid="change-request-transition-status"
        >
          {message}
        </p>
      ) : null}
    </section>
  );
}
