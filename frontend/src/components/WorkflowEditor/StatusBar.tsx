/**
 * REQ-176 — StatusBar: bottom strip summarising the current workflow.
 *
 * Issue #2111: the summary hard-coded "· Nur-Lesen" / "· Read-only", so it
 * contradicted the header's "Bearbeitung" as soon as edit mode was switched on.
 * The mode is now interpolated from the editor state (one translated string, so
 * translators keep control of the word order), and because the bar is a
 * `role="status"` live region the change is announced to screen readers.
 */

import { useTranslation } from "react-i18next";
import type { WorkflowGraph } from "../../api/workflows";
import styles from "./WorkflowEditor.module.css";

interface StatusBarProps {
  graph: WorkflowGraph | null;
  editMode: boolean;
}

export function StatusBar({ graph, editMode }: StatusBarProps): JSX.Element {
  const { t } = useTranslation();
  const text = graph
    ? t("workflow.statusBar.summary", {
        entityType: t(`workflow.entityTypes.${graph.entityType}`),
        stateCount: graph.states.length,
        transitionCount: graph.transitions.length,
        mode: t(
          editMode
            ? "workflow.statusBar.modeEditing"
            : "workflow.statusBar.modeReadOnly"
        ),
      })
    : t("workflow.statusBar.emptyPrompt");

  return (
    <div className={styles.statusBar} role="status" data-testid="workflow-status-bar">
      {text}
    </div>
  );
}
