/**
 * ARCH-L1-001 ReactFrontend — MemoryAskPanel ("Frag das Gedächtnis",
 * RFC #1002 #1155 Aspekt 1).
 *
 * Consumer of `POST /workspaces/{ws}/memory/ask/`: one free-text question in,
 * one natural-language answer out. Mounted twice:
 *   - `MemoryPage` — workspace scope, or the artifact scope once an artifact is
 *     selected there (that is what the endpoint's optional `artifact_id` is for);
 *   - `ArtifactMemoryPanel` — one artifact's scope.
 *
 * F9 shapes the whole result area. `degraded` and an empty answer are rendered
 * as two mutually exclusive states, never folded into one "no result" message:
 * "the engine could not answer" is a problem the user can act on (backend down,
 * unknown scope — `detail` names the cause), "the memory has nothing to say"
 * is not. A transport failure of the request itself is a third, separate state
 * (`error`), because it never produced an answer object at all.
 */

import { useCallback, useState } from "react";
import { useTranslation } from "react-i18next";
import { extractApiErrorMessage } from "../../api/client";
import {
  memoryApi,
  MEMORY_REASONING_LEVELS,
  type MemoryEvidenceAnswer,
  type MemoryReasoningLevel,
} from "../../api/memory";
import type { UUID } from "../../types";
import { InlineAlert } from "../shared/InlineAlert/InlineAlert";
import { formatMemoryDate } from "./memory-format";
import styles from "./MemoryAskPanel.module.css";

/** i18n key per reasoning level, so the dropdown labels stay translatable. */
const REASONING_LABEL_KEYS: Record<MemoryReasoningLevel, string> = {
  minimal: "memory.ask.reasoning.minimal",
  low: "memory.ask.reasoning.low",
  medium: "memory.ask.reasoning.medium",
  high: "memory.ask.reasoning.high",
  max: "memory.ask.reasoning.max",
};

export interface MemoryAskPanelProps {
  /** Workspace the question is routed through (the endpoint's path segment). */
  workspaceId: UUID;
  /**
   * When set, the question targets this artifact's memory instead of the
   * workspace's. The backend resolves the owning workspace itself, but the
   * path segment stays required, so an artifact mount always names both.
   */
  artifactId?: UUID;
  /** `data-testid` prefix; every mount stays individually addressable for E2E. */
  testIdPrefix?: string;
}

export function MemoryAskPanel({
  workspaceId,
  artifactId,
  testIdPrefix = "memory-ask",
}: MemoryAskPanelProps): JSX.Element {
  const { t } = useTranslation();

  const [query, setQuery] = useState("");
  // "" is the explicit "let the backend decide" choice, i.e. the field is
  // omitted from the request rather than sent as an empty level.
  const [reasoningLevel, setReasoningLevel] = useState<MemoryReasoningLevel | "">("");
  const [answer, setAnswer] = useState<MemoryEvidenceAnswer | null>(null);
  const [isAsking, setIsAsking] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [validationError, setValidationError] = useState<string | null>(null);

  const canSubmit = !isAsking && query.trim().length > 0;

  const handleAsk = useCallback(async (): Promise<void> => {
    const trimmed = query.trim();
    if (!trimmed) {
      // Reachable through the Ctrl+Enter shortcut while the button is disabled:
      // the key press reports why instead of doing nothing.
      setValidationError(t("memory.ask.queryRequired"));
      return;
    }
    setValidationError(null);
    setError(null);
    // A previous answer must never read as the answer to the new question.
    setAnswer(null);
    setIsAsking(true);
    try {
      const result = await memoryApi.evidenceAsk(workspaceId, {
        query: trimmed,
        artifactId,
        reasoningLevel: reasoningLevel || undefined,
      });
      setAnswer(result);
    } catch (err: unknown) {
      setError(extractApiErrorMessage(err) ?? t("memory.ask.error"));
    } finally {
      setIsAsking(false);
    }
  }, [query, reasoningLevel, workspaceId, artifactId, t]);

  return (
    <section
      className={styles.panel}
      data-testid={`${testIdPrefix}-panel`}
      aria-label={t("memory.ask.heading")}
    >
      <h3 className={styles.heading}>{t("memory.ask.heading")}</h3>
      <p className={styles.hint}>{t("memory.ask.hint")}</p>

      <label className={styles.field}>
        {t("memory.ask.queryLabel")}
        <textarea
          data-testid={`${testIdPrefix}-input`}
          className={styles.textarea}
          rows={2}
          value={query}
          placeholder={t("memory.ask.queryPlaceholder")}
          onChange={(e) => setQuery(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) {
              e.preventDefault();
              void handleAsk();
            }
          }}
        />
      </label>

      <div className={styles.controls}>
        <label className={styles.field}>
          {t("memory.ask.reasoningLabel")}
          <select
            data-testid={`${testIdPrefix}-reasoning`}
            className={styles.select}
            value={reasoningLevel}
            onChange={(e) => setReasoningLevel(e.target.value as MemoryReasoningLevel | "")}
          >
            <option value="">{t("memory.ask.reasoningDefault")}</option>
            {MEMORY_REASONING_LEVELS.map((level) => (
              <option key={level} value={level}>
                {t(REASONING_LABEL_KEYS[level])}
              </option>
            ))}
          </select>
        </label>
        <button
          type="button"
          className="btn-primary"
          data-testid={`${testIdPrefix}-submit`}
          disabled={!canSubmit}
          onClick={() => void handleAsk()}
        >
          {isAsking ? "…" : t("memory.ask.submit")}
        </button>
      </div>
      <p className={styles.shortcutHint}>{t("memory.ask.keyboardHint")}</p>

      {validationError && (
        <InlineAlert tone="error" testId={`${testIdPrefix}-validation`} className={styles.error}>
          {validationError}
        </InlineAlert>
      )}
      {error && (
        <InlineAlert tone="error" testId={`${testIdPrefix}-error`} className={styles.error}>
          {error}
        </InlineAlert>
      )}
      {isAsking && (
        <InlineAlert tone="loading" testId={`${testIdPrefix}-loading`} className={styles.loading}>
          {t("loading")}
        </InlineAlert>
      )}

      {answer && (
        <div className={styles.result} data-testid={`${testIdPrefix}-result`}>
          {answer.degraded ? (
            <InlineAlert
              tone="degraded"
              testId={`${testIdPrefix}-degraded`}
              className={styles.degraded}
            >
              {t("memory.ask.degraded")}
            </InlineAlert>
          ) : answer.answer ? (
            <p className={styles.answerText} data-testid={`${testIdPrefix}-answer`}>
              {answer.answer}
            </p>
          ) : (
            <InlineAlert tone="empty" testId={`${testIdPrefix}-empty`} className={styles.empty}>
              {t("memory.ask.empty")}
            </InlineAlert>
          )}

          {answer.detail && (
            <p data-testid={`${testIdPrefix}-detail`} className={styles.detail}>
              {t("memory.ask.detail", { detail: answer.detail })}
            </p>
          )}

          {typeof answer.confidence === "number" && (
            <p data-testid={`${testIdPrefix}-confidence`} className={styles.detail}>
              {t("memory.ask.confidence", {
                value: Math.round(answer.confidence * 100),
                defaultValue: "Konfidenz: {{value}}%",
              })}
            </p>
          )}

          {answer.no_evidence && (
            <InlineAlert
              tone="empty"
              testId={`${testIdPrefix}-no-evidence`}
              className={styles.empty}
            >
              {t("memory.ask.noEvidence", {
                defaultValue: "Keine belastbaren Evidenzen gefunden (Memory/Suche/Trace).",
              })}
            </InlineAlert>
          )}

          {!answer.no_evidence && answer.no_reliable_evidence && (
            <InlineAlert
              tone="degraded"
              testId={`${testIdPrefix}-no-reliable-evidence`}
              className={styles.degraded}
            >
              {t("memory.ask.noReliableEvidence", {
                defaultValue:
                  "Keine belastbare Evidenz: vorhandene Hinweise liegen unter dem Vertrauensschwellenwert.",
              })}
            </InlineAlert>
          )}

          {(answer.artifact_hits?.length ?? 0) > 0 && (
            <div data-testid={`${testIdPrefix}-evidence-artifacts`} className={styles.detail}>
              <strong>{t("memory.ask.evidenceArtifacts", { defaultValue: "Artefakte" })}:</strong>{" "}
              {answer
                .artifact_hits!.map((h) => `${h.artifact_type}:${h.title || h.id}`)
                .join(" · ")}
            </div>
          )}

          {(answer.memory_entries?.length ?? 0) > 0 && (
            <div data-testid={`${testIdPrefix}-evidence-memory`} className={styles.detail}>
              <strong>{t("memory.ask.evidenceMemory", { defaultValue: "Memory" })}:</strong>{" "}
              {answer
                .memory_entries!.slice(0, 3)
                .map((e) => e.content)
                .join(" | ")}
            </div>
          )}

          {(answer.context?.length ?? 0) > 0 && (
            <div data-testid={`${testIdPrefix}-evidence-context`} className={styles.detail}>
              <strong>{t("memory.ask.evidenceContext", { defaultValue: "Kontext" })}:</strong>{" "}
              {answer
                .context!.map(
                  (c) =>
                    `${c.artifact_id}: upstream=${c.upstream?.length ?? 0}, downstream=${c.downstream?.length ?? 0}, semantic=${c.semantic?.length ?? 0}, risks=${c.open_risks?.length ?? 0}, issues=${c.open_issues?.length ?? 0}${c.stale ? " (stale)" : ""}`
                )
                .join(" ; ")}
            </div>
          )}

          {(answer.link_paths?.length ?? 0) > 0 && (
            <div data-testid={`${testIdPrefix}-evidence-links`} className={styles.detail}>
              <strong>{t("memory.ask.evidenceLinks", { defaultValue: "Trace-Pfade" })}:</strong>{" "}
              {answer
                .link_paths!.slice(0, 5)
                .map((l) => `${l.source_id} -[${l.link_type}]-> ${l.target_id}`)
                .join(" ; ")}
            </div>
          )}

          <p className={styles.meta}>
            <span data-testid={`${testIdPrefix}-backend`}>
              {t("memory.ask.backend", { backend: answer.backend })}
            </span>
            <span data-testid={`${testIdPrefix}-generated-at`}>
              {t("memory.ask.generatedAt", {
                date: formatMemoryDate(answer.generated_at),
              })}
            </span>
            {answer.derivation_status && (
              <span data-testid={`${testIdPrefix}-derivation`}>
                {t("memory.ask.derivation", { status: answer.derivation_status })}
              </span>
            )}
          </p>
        </div>
      )}
    </section>
  );
}
