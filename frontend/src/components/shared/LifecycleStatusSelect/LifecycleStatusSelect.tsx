/**
 * #2223: the lifecycle axis as its own control.
 *
 * `Status` (the workflow state) and `Lifecycle` (the soft-delete flag) are two
 * independent axes in the data model. Two controls for one axis — or one label
 * that silently means the other — is what made the same word filter different
 * things on different pages. This select addresses only `lifecycle_status`.
 */
import { useTranslation } from "react-i18next";

import {
  LIFECYCLE_STATUS_VALUES,
  type LifecycleStatus,
} from "../../../utils/lifecycleStatus";
import styles from "./LifecycleStatusSelect.module.css";

export interface LifecycleStatusSelectProps {
  value: LifecycleStatus;
  onChange: (value: LifecycleStatus) => void;
  testIdPrefix: string;
}

export function LifecycleStatusSelect({
  value,
  onChange,
  testIdPrefix,
}: LifecycleStatusSelectProps): JSX.Element {
  const { t } = useTranslation();
  return (
    <label className={styles.label} data-testid={`${testIdPrefix}-lifecycle-label`}>
      <span className={styles.caption}>{t("editor.lifecycleLabel")}</span>
      <select
        className={styles.select}
        data-testid={`${testIdPrefix}-lifecycle`}
        value={value}
        onChange={(event) => onChange(event.target.value as LifecycleStatus)}
      >
        {LIFECYCLE_STATUS_VALUES.map((option) => (
          <option key={option} value={option}>
            {t(`editor.lifecycle.${option}`)}
          </option>
        ))}
      </select>
    </label>
  );
}

LifecycleStatusSelect.displayName = "LifecycleStatusSelect";
