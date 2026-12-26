import { useTranslation } from "react-i18next";

import styles from "./IncludeDeletedToggle.module.css";

export interface IncludeDeletedToggleProps {
  checked: boolean;
  onChange: (checked: boolean) => void;
  testIdPrefix: string;
}

export function IncludeDeletedToggle({
  checked,
  onChange,
  testIdPrefix,
}: IncludeDeletedToggleProps): JSX.Element {
  const { t } = useTranslation();
  return (
    <label data-testid={`${testIdPrefix}-include-deleted-label`} className={styles.toggle}>
      <input
        type="checkbox"
        data-testid={`${testIdPrefix}-include-deleted`}
        checked={checked}
        onChange={(event) => onChange(event.target.checked)}
      />
      {/* M-1661: label the include-deleted control with its own wording, not
          the lifecycle status term "outdated". */}
      {t("editor.showDeleted", "Show deleted")}
    </label>
  );
}

IncludeDeletedToggle.displayName = "IncludeDeletedToggle";
