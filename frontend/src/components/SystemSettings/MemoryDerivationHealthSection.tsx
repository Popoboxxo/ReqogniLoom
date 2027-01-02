/**
 * System-Admin memory derivation health (#2735).
 *
 * Shows consolidation counters, last activity and explicit queue/SLO state from
 * GET /system/memory/health/. Unsupported backend internals render as explicit
 * "not available", never invented numbers.
 */
import { useCallback, useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { memoryApi, type MemoryDerivationHealth } from "../../api/memory";
import styles from "./MemoryManagementSection.module.css";
import { toUserErrorMessage } from "../../utils/userErrorMessage";

function formatDate(iso: string | null | undefined): string {
  if (!iso) return "—";
  try {
    return new Date(iso).toLocaleString();
  } catch {
    return iso;
  }
}

export function MemoryDerivationHealthSection(): JSX.Element {
  const { t } = useTranslation();
  const [health, setHealth] = useState<MemoryDerivationHealth | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [isLoading, setIsLoading] = useState(true);

  const reload = useCallback((): void => {
    setIsLoading(true);
    memoryApi
      .getDerivationHealth()
      .then((result) => {
        setHealth(result);
        setLoadError(null);
      })
      .catch((err: unknown) => {
        setHealth(null);
        setLoadError(toUserErrorMessage(err, t, t("systemSettings.memoryHealth.loadError")));
      })
      .finally(() => setIsLoading(false));
  }, [t]);

  useEffect(() => {
    reload();
  }, [reload]);

  return (
    <section className={styles.section} data-testid="memory-derivation-health-section">
      <h2>{t("systemSettings.memoryHealth.heading")}</h2>
      <p className={styles.hint}>{t("systemSettings.memoryHealth.hint")}</p>
      <button
        type="button"
        className="btn-secondary"
        data-testid="memory-derivation-health-refresh"
        disabled={isLoading}
        onClick={reload}
      >
        {t("systemSettings.memoryHealth.refresh")}
      </button>
      {loadError && (
        <p role="alert" data-testid="memory-derivation-health-error" className={styles.error}>
          {loadError}
        </p>
      )}
      {!isLoading && health && (
        <dl data-testid="memory-derivation-health-content">
          {health.degraded && (
            <p role="status" data-testid="memory-derivation-health-degraded">
              {t("systemSettings.memoryHealth.degraded")}
            </p>
          )}
          <dt>{t("systemSettings.memoryHealth.backend")}</dt>
          <dd data-testid="memory-derivation-health-backend">{health.backend}</dd>
          <dt>{t("systemSettings.memoryHealth.consolidationsTotal")}</dt>
          <dd data-testid="memory-derivation-health-total">{health.consolidation.total}</dd>
          <dt>{t("systemSettings.memoryHealth.lastSuccess")}</dt>
          <dd data-testid="memory-derivation-health-last-success">
            {formatDate(health.consolidation.last_consolidation_at)}
          </dd>
          <dt>{t("systemSettings.memoryHealth.queueStatus")}</dt>
          <dd data-testid="memory-derivation-health-queue-status">
            {health.queue.supported
              ? health.queue.status
              : t(
                  "systemSettings.memoryHealth.queueUnsupported",
                  "Nicht unterstützt (Backend liefert keine Queue-Interna)"
                )}
          </dd>
          <dt>{t("systemSettings.memoryHealth.lastError")}</dt>
          <dd data-testid="memory-derivation-health-last-error">
            {health.queue.last_error ?? "—"}
          </dd>
        </dl>
      )}
    </section>
  );
}
