/**
 * ARCH-L1-001 ReactFrontend -- session summaries panel (#2736).
 *
 * Loads the active backend's short/long summaries for one work-flow session id
 * on demand. Summaries are derived knowledge, distinct from explicit facts, so
 * the panel labels each kind and keeps degradation separate from empty.
 */
import { useCallback, useState } from "react";
import { useTranslation } from "react-i18next";
import { memoryApi, type MemorySessionSummaries } from "../../api/memory";
import type { UUID } from "../../types";
import { InlineAlert } from "../shared/InlineAlert/InlineAlert";
import { formatMemoryDate } from "./memory-format";
import styles from "./MemorySessionSummariesPanel.module.css";

export interface MemorySessionSummariesPanelProps {
  workspaceId: UUID;
}

export function MemorySessionSummariesPanel({
  workspaceId,
}: MemorySessionSummariesPanelProps): JSX.Element {
  const { t } = useTranslation();
  const [sessionId, setSessionId] = useState("");
  const [result, setResult] = useState<MemorySessionSummaries | null>(null);
  const [isLoading, setIsLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const loadSummaries = useCallback(async (): Promise<void> => {
    const trimmed = sessionId.trim();
    if (!trimmed) return;
    setIsLoading(true);
    setError(null);
    setResult(null);
    try {
      setResult(await memoryApi.getWorkspaceSessionSummaries(workspaceId, trimmed));
    } catch {
      setError(
        t("memory.sessionSummaries.error", "Zusammenfassungen konnten nicht geladen werden.")
      );
    } finally {
      setIsLoading(false);
    }
  }, [sessionId, workspaceId, t]);

  return (
    <section
      className={styles.panel}
      data-testid="memory-session-summaries"
      aria-label={t("memory.sessionSummaries.heading", "Session-Zusammenfassungen")}
    >
      <h3 className={styles.heading}>
        {t("memory.sessionSummaries.heading", "Session-Zusammenfassungen")}
      </h3>
      <div className={styles.controls}>
        <input
          type="text"
          className="input"
          data-testid="memory-session-summaries-input"
          value={sessionId}
          placeholder={t("memory.sessionSummaries.placeholder", "Session-ID eingeben")}
          aria-label={t("memory.sessionSummaries.placeholder", "Session-ID eingeben")}
          onChange={(e) => setSessionId(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Enter") {
              e.preventDefault();
              void loadSummaries();
            }
          }}
        />
        <button
          type="button"
          className="btn-secondary"
          data-testid="memory-session-summaries-submit"
          disabled={isLoading || !sessionId.trim()}
          onClick={() => void loadSummaries()}
        >
          {isLoading ? "…" : t("memory.sessionSummaries.load", "Laden")}
        </button>
      </div>
      {error && (
        <InlineAlert tone="error" testId="memory-session-summaries-error" className={styles.error}>
          {error}
        </InlineAlert>
      )}
      {result?.degraded && (
        <InlineAlert
          tone="degraded"
          testId="memory-session-summaries-degraded"
          className={styles.error}
        >
          {t("memory.sessionSummaries.degraded", "Zusammenfassungen nicht verfügbar.")}
        </InlineAlert>
      )}
      {result && !result.degraded && result.summaries.length === 0 && (
        <InlineAlert tone="empty" testId="memory-session-summaries-empty" className={styles.error}>
          {t("memory.sessionSummaries.empty", "Noch keine Zusammenfassungen.")}
        </InlineAlert>
      )}
      {result && result.summaries.length > 0 && (
        <ul className={styles.list} data-testid="memory-session-summaries-list">
          {result.summaries.map((summary) => (
            <li
              key={`${summary.kind}-${summary.created_at ?? ""}`}
              className={styles.row}
              data-testid={`memory-session-summary-${summary.kind}`}
            >
              <span className={styles.kindBadge}>
                {t(`memory.sessionSummaries.kind.${summary.kind}`, summary.kind)}
              </span>
              <p className={styles.text}>{summary.text}</p>
              <span className={styles.meta}>{formatMemoryDate(summary.created_at)}</span>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}
