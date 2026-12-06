/**
 * REQ-219 (#2214) — the page-level view-mode switch.
 *
 * Renders exactly the modes it is given (the already-filtered
 * `availableModes`), so an unavailable/reserved mode never appears. Contract
 * (REQ-VM-08): a labelled `role="group"` of native buttons with
 * `aria-pressed`, keyboard operable by default, no shortcut binding that could
 * collide with the editor.
 *
 * The switch stays mounted across a mode change (only `aria-pressed` moves), so
 * switching never loses focus.
 *
 * `testIds` carries the pre-#2214 Requirements test IDs (`req-view-toggle-list`
 * / `-table`) as aliases during the migration (REQ plan §6); every button also
 * exposes its stable `data-view-mode` id for new tests.
 */

import { useTranslation } from "react-i18next";

import styles from "./ArtifactViews.module.css";
import type { ViewModeDescriptor } from "./types";

export interface ViewModeSwitchProps {
  modes: readonly ViewModeDescriptor[];
  activeId: string;
  onSelect(id: string): void;
  /** Container test id. Default `view-mode-switch`. */
  testId?: string;
  /** Optional per-mode test id override (legacy aliases). */
  testIds?: Readonly<Record<string, string>>;
}

export function ViewModeSwitch({
  modes,
  activeId,
  onSelect,
  testId = "view-mode-switch",
  testIds,
}: ViewModeSwitchProps): JSX.Element | null {
  const { t } = useTranslation();

  if (modes.length === 0) return null;

  return (
    <div
      className={styles.switch}
      role="group"
      aria-label={t("viewModes.switchLabel")}
      data-testid={testId}
    >
      {modes.map((mode) => {
        const active = mode.id === activeId;
        const label = t(mode.labelKey);
        const Icon = mode.icon;
        return (
          <button
            key={mode.id}
            type="button"
            className={`btn ${active ? "btn-primary" : "btn-ghost"}`}
            data-testid={testIds?.[mode.id] ?? `view-mode-${mode.id}`}
            data-view-mode={mode.id}
            aria-pressed={active}
            aria-label={label}
            title={
              mode.descriptionKey ? t(mode.descriptionKey) : label
            }
            onClick={() => onSelect(mode.id)}
          >
            <Icon size={16} aria-hidden="true" />
            <span>{label}</span>
          </button>
        );
      })}
    </div>
  );
}
