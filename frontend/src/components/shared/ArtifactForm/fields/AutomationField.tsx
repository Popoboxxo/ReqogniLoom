/**
 * <AutomationField> (SPEC-reaction-rules 6.4) — read-only renderer of a
 * server-derived attribute (`editable === "automation"`).
 *
 * The value belongs to the reaction-rule engine, so the form must never draw
 * an editable control for it: the backend rejects a client-supplied value on
 * create AND update ("is derived automatically and cannot be set by a
 * client"). It reuses the display path (`DisplayField` -> `FieldShell` +
 * `RevealValue`), so the configured display properties (mask/reveal/copyable/
 * display_format) keep working exactly as they do for every other read-only
 * attribute, and the stable `artifact-field-<name>` testid is preserved.
 *
 * A computed attribute can be kept as a MANUAL override (the artifact's
 * `manual_overrides` lists its name). The badge says so; the reset button is
 * rendered only when the caller can actually transport a reset
 * (`onResetOverride`) and the form is not read-only. No adapter wires that
 * handler yet, because the backend exposes no REST/MCP route for
 * `reset_override` today.
 */

import { useTranslation } from "react-i18next";

import type { AttributeSpec } from "../../../../api/attribute-definitions";
import styles from "../ArtifactForm.module.css";
import { DisplayField } from "./DisplayField";

export interface AutomationFieldProps {
  attribute: AttributeSpec;
  value: unknown;
  errors?: string[];
  testId: string;
  /** The attribute's name is listed in the artifact's `manual_overrides`. */
  manualOverride: boolean;
  /** Present only when the caller has a transport for the override reset. */
  onResetOverride?: () => void;
}

export function AutomationField({
  attribute,
  value,
  errors,
  testId,
  manualOverride,
  onResetOverride,
}: AutomationFieldProps): JSX.Element {
  const { t } = useTranslation();
  return (
    <div className={styles.field}>
      <DisplayField attribute={attribute} value={value} errors={errors} testId={testId} />
      {manualOverride ? (
        <div className={styles.automationOverride}>
          <span className={styles.manualBadge} data-testid={`${testId}-manual-badge`}>
            {t("artifactForm.manualOverrideBadge")}
          </span>
          {onResetOverride ? (
            <button
              type="button"
              className="btn-ghost"
              data-testid={`${testId}-reset-override`}
              onClick={onResetOverride}
            >
              {t("artifactForm.resetOverride")}
            </button>
          ) : null}
        </div>
      ) : null}
    </div>
  );
}

AutomationField.displayName = "AutomationField";
