/**
 * ARCH-L1-001 ReactFrontend — CanvasEditor status bar (COMP-RF-005 Canvas).
 *
 * leaf_id: COMP-RF-005 (CanvasEditor)
 * req_id:  REQ-L2-DS-006, REQ-050 (Container/Presenter decomposition)
 *
 * Extracted verbatim from CanvasEditor's render; the DOM (`data-testid`,
 * classes, `role` switching on save errors) is unchanged.
 */

import { useTranslation } from "react-i18next";
import type { CanvasTool } from "../../types";
import styles from "../../styles/components/CanvasEditor.module.css";
import type { CanvasSaveStatus } from "./use-canvas-autosave";

export interface CanvasStatusBarProps {
  activeTool: CanvasTool;
  isDirty: boolean;
  saveStatus: CanvasSaveStatus;
}

export function CanvasStatusBar({
  activeTool,
  isDirty,
  saveStatus,
}: CanvasStatusBarProps): JSX.Element {
  const { t } = useTranslation();

  return (
    <div className={styles.statusBar} data-testid="canvas-status-bar">
      <span>
        {t("canvas.status.tool", "Tool")}: {activeTool}
      </span>
      <span className={styles.statusHint}>{t("canvas.status.hint")}</span>
      <span
        className={
          saveStatus === "saved"
            ? styles.statusSaved
            : saveStatus === "error"
              ? styles.statusError
              : isDirty
                ? styles.statusUnsaved
                : ""
        }
        data-testid="canvas-save-status"
        role={saveStatus === "error" ? "alert" : "status"}
      >
        {saveStatus === "saving"
          ? t("canvas.status.saving", "Saving...")
          : saveStatus === "saved"
            ? t("canvas.status.saved", "Saved")
            : saveStatus === "error"
              ? t("canvas.status.error", "Save failed")
              : isDirty
                ? t("canvas.status.unsaved", "Unsaved changes")
                : t("canvas.status.idle", "Ready")}
      </span>
    </div>
  );
}
