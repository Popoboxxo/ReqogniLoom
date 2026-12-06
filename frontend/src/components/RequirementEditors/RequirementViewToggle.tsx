/**
 * @deprecated REQ-219 (#2214) — legacy list/table switch.
 *
 * The Requirements page no longer uses this module: it renders the registry's
 * `explorer` / `grid` descriptors through `<ViewModeSwitch>` / `<ArtifactViewHost>`.
 * The pre-#2214 storage format (`reqogniLoom.requirements.viewMode`, values
 * `list` / `table`) is still **read** by the registry persistence layer
 * (`ArtifactViews/storage.ts`, alias `list → explorer`, `table → grid`) and is
 * never written again.
 *
 * This file survives only as the compatibility surface named in the migration
 * plan (§6): the E2E/unit aliases `req-view-toggle-list` / `req-view-toggle-table`
 * and the `readRequirementViewMode` / `writeRequirementViewMode` helpers that a
 * few suites still exercise. New code must use the registry.
 */

import { useTranslation } from "react-i18next";

import { safeLocalStorage } from "../../utils/safeStorage";
import styles from "./RequirementViewToggle.module.css";

export type RequirementViewMode = "list" | "table";

/** Legacy storage key — read-only for the registry, never rewritten by it. */
export const REQUIREMENT_VIEW_MODE_KEY = "reqogniLoom.requirements.viewMode";

export function readRequirementViewMode(): RequirementViewMode {
  return safeLocalStorage.getItem(REQUIREMENT_VIEW_MODE_KEY) === "table"
    ? "table"
    : "list";
}

export function writeRequirementViewMode(mode: RequirementViewMode): void {
  safeLocalStorage.setItem(REQUIREMENT_VIEW_MODE_KEY, mode);
}

export interface RequirementViewToggleProps {
  mode: RequirementViewMode;
  onChange(mode: RequirementViewMode): void;
}

/** @deprecated Use `<ViewModeSwitch>` with the registry's available modes. */
export function RequirementViewToggle({
  mode,
  onChange,
}: RequirementViewToggleProps): JSX.Element {
  const { t } = useTranslation();
  return (
    <div
      className={styles.toggle}
      role="group"
      aria-label={t("table.viewToggleLabel")}
      data-testid="req-view-toggle"
    >
      <button
        type="button"
        className={`btn ${mode === "list" ? "btn-primary" : "btn-ghost"}`}
        data-testid="req-view-toggle-list"
        aria-pressed={mode === "list"}
        onClick={() => onChange("list")}
      >
        {t("table.viewList")}
      </button>
      <button
        type="button"
        className={`btn ${mode === "table" ? "btn-primary" : "btn-ghost"}`}
        data-testid="req-view-toggle-table"
        aria-pressed={mode === "table"}
        onClick={() => onChange("table")}
      >
        {t("table.viewTable")}
      </button>
    </div>
  );
}
