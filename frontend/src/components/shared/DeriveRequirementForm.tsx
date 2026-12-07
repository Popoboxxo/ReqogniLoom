/**
 * DeriveRequirementForm — shared "Ableiten" (manual derive) trigger + inline
 * form, used identically across Needs, Architecture, and Requirements so the
 * manual-derive UI is visually consistent everywhere (UI standards: "aus
 * einem Guss"). This is the MANUAL path: the user names the requirement and
 * picks the architecture element, nothing is generated.
 *
 * The AI-assisted derive is a different action and lives in the route's single
 * `<AiActionSection>` (issue #1092) — it is backed by a real LLM endpoint that
 * only exists for StakeholderNeed, so Needs is the only route that offers it.
 * Keeping the two apart is deliberate: #927 already decided the wording
 * ("Ableiten" vs "KI-Ableitung"), and #1092 that the AI one is grouped with
 * every other AI action under the shared AI icon.
 */

import React from "react";
import { useTranslation } from "react-i18next";
import type { ArchitectureElement } from "../../types";
import styles from "./DeriveRequirementForm.module.css";

export interface DeriveRequirementFormProps {
  isOpen: boolean;
  onOpen: () => void;
  onCancel: () => void;
  onSubmit: (e: React.FormEvent<HTMLFormElement>) => void;
  title: string;
  onTitleChange: (value: string) => void;
  architectureElements: ArchitectureElement[];
  architectureElementId: string;
  onArchitectureElementChange: (value: string) => void;
  /** Requirements' /derive/ endpoint requires an architecture element; Needs treat it as optional. */
  architectureRequired?: boolean;
  /** Architecture elements' own derive has no field at all — the current element is the implicit target. */
  showArchitectureField?: boolean;
  isSubmitting: boolean;
  error: string | null;
  /** Prefix for data-testid attributes, kept per call site to avoid breaking existing test selectors. */
  testIdPrefix: string;
}

export function DeriveRequirementForm({
  isOpen,
  onOpen,
  onCancel,
  onSubmit,
  title,
  onTitleChange,
  architectureElements,
  architectureElementId,
  onArchitectureElementChange,
  architectureRequired = false,
  showArchitectureField = true,
  isSubmitting,
  error,
  testIdPrefix,
}: DeriveRequirementFormProps): JSX.Element {
  const { t } = useTranslation();
  const titleInputId = React.useId();
  const archSelectId = React.useId();

  if (!isOpen) {
    return (
      <button
        type="button"
        data-testid={`${testIdPrefix}-derive-btn`}
        className="btn-secondary"
        onClick={onOpen}
        // Issue #927: the manual derive and the AI derivation are three
        // distinct actions now; the manual one stays "Ableiten" and carries its
        // own hint so it is distinguishable from "KI-Ableitung" for screen
        // readers and on hover.
        aria-label={t("actions.deriveManual", "Ableiten")}
        title={t(
          "actions.deriveManualHint",
          "Neue Anforderung manuell anlegen und einem Systemelement zuordnen"
        )}
      >
        {t("actions.deriveManual", "Ableiten")}
      </button>
    );
  }

  return (
    <form data-testid={`${testIdPrefix}-derive-form`} onSubmit={onSubmit} className={styles.form}>
      <label htmlFor={titleInputId} className={styles.label}>
        {t("traceability.deriveTitle")} *
      </label>
      <input
        id={titleInputId}
        type="text"
        data-testid={`${testIdPrefix}-derive-title-input`}
        value={title}
        onChange={(e) => onTitleChange(e.target.value)}
        autoFocus
        disabled={isSubmitting}
        className={styles.input}
      />

      {showArchitectureField && (
        <>
          <label htmlFor={archSelectId} className={styles.label}>
            {architectureRequired
              ? t("traceability.deriveArchitectureElement")
              : t("needs.deriveArchOptional")}
            {architectureRequired ? " *" : ""}
          </label>
          <select
            id={archSelectId}
            data-testid={`${testIdPrefix}-derive-arch-select`}
            value={architectureElementId}
            onChange={(e) => onArchitectureElementChange(e.target.value)}
            disabled={isSubmitting}
            className={styles.input}
          >
            <option value="">
              {architectureRequired ? t("editor.selectOption") : t("needs.priorityNone")}
            </option>
            {architectureElements.map((el) => (
              <option key={el.id} value={el.id}>
                {el.title}
              </option>
            ))}
          </select>
        </>
      )}

      {error && (
        <p role="alert" className={styles.error}>
          {error}
        </p>
      )}

      {/* `flexWrap` is what keeps this row inside the form when the column is
          narrow. Without it the row is `nowrap` + `justify-content: flex-end`,
          so once the buttons no longer fit they overflow past the *start*
          edge, land outside the form's box and are covered by whatever sits
          to the left of it (on the requirement route: the SplitView divider),
          making the submit button unclickable. Same reasoning as the actions
          group in PageHeader.tsx (issue #314). */}
      <div className={styles.actions}>
        <button type="button" className="btn-ghost" onClick={onCancel} disabled={isSubmitting}>
          {t("actions.cancel")}
        </button>
        <button
          type="submit"
          data-testid={`${testIdPrefix}-derive-submit-btn`}
          className="btn-primary"
          disabled={isSubmitting}
        >
          {isSubmitting
            ? t("actions.derivingManual", "Leitet ab…")
            : t("actions.deriveManual", "Ableiten")}
        </button>
      </div>
    </form>
  );
}
