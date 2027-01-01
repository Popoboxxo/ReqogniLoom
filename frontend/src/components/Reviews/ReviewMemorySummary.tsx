import { useContext, useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { memoryApi } from "../../api/memory";
import { WorkspaceContext } from "../../context/WorkspaceContext";

/** Workspace memory session summary shown in the review detail pane (#2749). */
export function ReviewMemorySummary(): JSX.Element | null {
  const { t } = useTranslation();
  const workspaceId = useContext(WorkspaceContext)?.activeWorkspace?.id;
  const [text, setText] = useState("");

  useEffect(() => {
    if (!workspaceId) {
      setText("");
      return;
    }
    let cancelled = false;
    memoryApi
      .workspaceSessionSummaries(workspaceId)
      .then((result) => {
        if (cancelled) return;
        setText(
          (result.summaries || [])
            .map((s) => s.text)
            .filter(Boolean)
            .join("\n")
        );
      })
      .catch(() => {
        if (!cancelled) setText("");
      });
    return () => {
      cancelled = true;
    };
  }, [workspaceId]);

  if (!workspaceId) return null;
  return (
    <details data-testid="review-memory-summary">
      <summary>{t("reviews.memorySummary")}</summary>
      <p data-testid="review-memory-summary-text">{text || t("reviews.memorySummaryEmpty")}</p>
    </details>
  );
}
