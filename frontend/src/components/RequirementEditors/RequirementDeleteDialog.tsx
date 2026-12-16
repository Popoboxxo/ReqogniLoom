/**
 * Requirement delete confirmation dialog (extracted from RequirementList).
 *
 * Presentational only: the confirm/retry lifecycle and the change-reason state
 * stay in `useRequirementDelete` and the parent list. This component renders
 * the shared <ConfirmDialog> with the requirement name, the verbatim E2E
 * `data-testid`s (issue #670) and the extended preset's mandatory
 * change-reason field (#811, #1393).
 *
 * #811 contract: the dialog never decides on success itself — `onConfirm`
 * delegates to the hook, which closes only after a confirmed 2xx. A rejected
 * delete keeps the dialog open so the user can supply the reason and retry.
 */

import { useTranslation } from "react-i18next";

import { ConfirmDialog } from "../shared/ConfirmDialog";
import { FormField } from "../shared/FormField";
import styles from "./RequirementList.module.css";

export interface RequirementDeleteDialogProps {
  /** Title of the requirement being deleted; named in the confirm message. */
  requirementTitle: string;
  /** Current change-reason input (owned by `useRequirementDelete`). */
  changeReason: string;
  /** A delete request is in flight; disables the field and both buttons. */
  isDeleting: boolean;
  /** A confirm was attempted without a reason; shows the required error. */
  deleteAttempted: boolean;
  /** Extended preset: a non-empty `change_reason` is mandatory (#811). */
  isChangeReasonRequired: boolean;
  /** Confirm/retry — delegates to the hook's `handleConfirmDelete`. */
  onConfirm: () => void;
  /** Cancel — delegates to the hook's `closeDeleteDialog`. */
  onCancel: () => void;
  /** Change-reason input — delegates to the hook's `onReasonChange`. */
  onReasonChange: (value: string) => void;
}

export function RequirementDeleteDialog({
  requirementTitle,
  changeReason,
  isDeleting,
  deleteAttempted,
  isChangeReasonRequired,
  onConfirm,
  onCancel,
  onReasonChange,
}: RequirementDeleteDialogProps): JSX.Element {
  const { t } = useTranslation();
  // Issue #811: the extended preset rejects a delete without a change_reason
  // server-side; the field is only offered there. The refusal still comes
  // from the hook (no <form>, so nothing is browser-validated).
  const reasonMissing = deleteAttempted && !changeReason.trim();

  return (
    <ConfirmDialog
      title={t("req.deleteTitle")}
      message={t("actions.deleteConfirmPromptNamed", { name: requirementTitle })}
      confirmLabel={isDeleting ? t("actions.deleting") : t("actions.delete")}
      onConfirm={onConfirm}
      onCancel={onCancel}
      isSubmitting={isDeleting}
      testId="req-delete-dialog"
      confirmTestId="req-confirm-delete-btn"
      cancelTestId="req-cancel-delete-btn"
    >
      {isChangeReasonRequired && (
        <div className={styles.deleteReasonField}>
          {/* #1393: the marker is the shared `<RequiredMark>` DOM node (not
              a hand-written `*` span) and the control carries `required` +
              `aria-required`, consistent with `ArtifactFormActions`. The
              shared `FieldErrorText` renders the message under the control
              with the same `…-error` id the textarea describes. */}
          <FormField
            htmlFor="req-delete-change-reason"
            label={t("req.changeReason")}
            required
            error={reasonMissing ? t("req.changeReasonRequired") : null}
            labelClassName={styles.deleteReasonLabel}
          >
            <textarea
              id="req-delete-change-reason"
              data-testid="req-delete-change-reason"
              value={changeReason}
              onChange={(e) => {
                onReasonChange(e.target.value);
              }}
              placeholder={t("req.changeReasonPlaceholder")}
              disabled={isDeleting}
              required
              aria-required="true"
              aria-invalid={reasonMissing}
              aria-describedby={reasonMissing ? "req-delete-change-reason-error" : undefined}
              rows={2}
              className={styles.deleteReasonInput}
            />
          </FormField>
        </div>
      )}
    </ConfirmDialog>
  );
}

RequirementDeleteDialog.displayName = "RequirementDeleteDialog";
