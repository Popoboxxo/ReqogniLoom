/**
 * System-Admin memory/index operations console (#2735/#2751).
 *
 * Shows derivation health, queue/SLO state, artifact-index completeness and
 * explicit retry capability/status. Unsupported backend internals render as
 * explicit "not available", never invented numbers.
 */
import { useCallback, useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { memoryApi, type MemoryDerivationHealth, type MemoryRetryResponse } from "../../api/memory";
import {
  artifactVectorSettingsApi,
  type ArtifactIndexReconcileResponse,
} from "../../api/system-artifact-vector-settings";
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

function formatCount(value: number | null | undefined): string {
  if (value === null || value === undefined) return "—";
  return String(value);
}

function formatRate(value: number | null | undefined): string {
  if (value === null || value === undefined || Number.isNaN(value)) return "—";
  return `${(value * 100).toFixed(1)}%`;
}

function queueStatusLabel(health: MemoryDerivationHealth, t: (key: string) => string): string {
  if (!health.queue.supported) return t("systemSettings.memoryHealth.queueUnsupported");
  return health.queue.status || "unknown";
}

export function MemoryDerivationHealthSection(): JSX.Element {
  const { t } = useTranslation();
  const [health, setHealth] = useState<MemoryDerivationHealth | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [isLoading, setIsLoading] = useState(true);
  const [derivationRetryBusy, setDerivationRetryBusy] = useState(false);
  const [indexRetryBusy, setIndexRetryBusy] = useState(false);
  const [derivationRetryResult, setDerivationRetryResult] = useState<MemoryRetryResponse | null>(
    null
  );
  const [indexRetryResult, setIndexRetryResult] = useState<ArtifactIndexReconcileResponse | null>(
    null
  );
  const [actionError, setActionError] = useState<string | null>(null);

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

  const onRetryDerivation = useCallback(async (): Promise<void> => {
    setDerivationRetryBusy(true);
    setActionError(null);
    setDerivationRetryResult(null);
    try {
      const result = await memoryApi.retryDerivation();
      setDerivationRetryResult(result);
      reload();
    } catch (err: unknown) {
      setActionError(toUserErrorMessage(err, t, t("systemSettings.memoryHealth.retryError")));
    } finally {
      setDerivationRetryBusy(false);
    }
  }, [reload, t]);

  const onReconcileIndex = useCallback(async (): Promise<void> => {
    setIndexRetryBusy(true);
    setActionError(null);
    setIndexRetryResult(null);
    try {
      const result = await artifactVectorSettingsApi.reconcile({ async_mode: true });
      setIndexRetryResult(result);
      reload();
    } catch (err: unknown) {
      setActionError(toUserErrorMessage(err, t, t("systemSettings.memoryHealth.retryError")));
    } finally {
      setIndexRetryBusy(false);
    }
  }, [reload, t]);

  const index = health?.artifact_index;
  const derivationRetry = health?.retry?.derivation;
  const indexRetry = health?.retry?.artifact_index;
  const indexApplicable = index?.applicable !== false;
  const indexStatus = !index
    ? "unknown"
    : index.applicable === false
      ? "not_applicable"
      : index.complete === true
        ? "complete"
        : index.complete === false
          ? "incomplete"
          : "unknown";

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
      {actionError && (
        <p
          role="alert"
          data-testid="memory-derivation-health-action-error"
          className={styles.error}
        >
          {actionError}
        </p>
      )}
      {!isLoading && health && (
        <div data-testid="memory-derivation-health-content">
          {health.degraded && (
            <p role="status" data-testid="memory-derivation-health-degraded">
              {t("systemSettings.memoryHealth.degraded")}
            </p>
          )}

          <h3>{t("systemSettings.memoryHealth.derivationSection")}</h3>
          <dl>
            <dt>{t("systemSettings.memoryHealth.backend")}</dt>
            <dd data-testid="memory-derivation-health-backend">{health.backend}</dd>

            <dt>{t("systemSettings.memoryHealth.derivationStatus")}</dt>
            <dd data-testid="memory-derivation-health-derivation-status">
              {health.derivation_slo?.derivation_status ||
                health.queue?.derivation_status ||
                health.derivation_status ||
                "unknown"}
            </dd>

            <dt>{t("systemSettings.memoryHealth.consolidationsTotal")}</dt>
            <dd data-testid="memory-derivation-health-total">{health.consolidation.total}</dd>

            <dt>{t("systemSettings.memoryHealth.lastSuccess")}</dt>
            <dd data-testid="memory-derivation-health-last-success">
              {formatDate(
                health.queue.last_success_at || health.consolidation.last_consolidation_at
              )}
            </dd>

            <dt>{t("systemSettings.memoryHealth.queueStatus")}</dt>
            <dd data-testid="memory-derivation-health-queue-status">
              {queueStatusLabel(health, t)}
            </dd>

            <dt>{t("systemSettings.memoryHealth.queueTotals")}</dt>
            <dd data-testid="memory-derivation-health-queue-totals">
              {health.queue.supported
                ? `${t("systemSettings.memoryHealth.pending")}: ${formatCount(health.queue.pending)}, ${t("systemSettings.memoryHealth.inProgress")}: ${formatCount(health.queue.in_progress)}, ${t("systemSettings.memoryHealth.completed")}: ${formatCount(health.queue.completed)}, ${t("systemSettings.memoryHealth.errored")}: ${formatCount(health.queue.errored)}`
                : t("systemSettings.memoryHealth.queueUnsupported")}
            </dd>

            <dt>{t("systemSettings.memoryHealth.lastError")}</dt>
            <dd data-testid="memory-derivation-health-last-error">
              {health.queue.last_error ?? "—"}
            </dd>

            <dt>{t("systemSettings.memoryHealth.lastErrorAt")}</dt>
            <dd data-testid="memory-derivation-health-last-error-at">
              {formatDate(health.queue.last_error_at)}
            </dd>

            <dt>{t("systemSettings.memoryHealth.errorRate")}</dt>
            <dd data-testid="memory-derivation-health-error-rate">
              {health.queue.supported ? formatRate(health.queue.error_rate) : "—"}
            </dd>

            <dt>{t("systemSettings.memoryHealth.thresholds")}</dt>
            <dd data-testid="memory-derivation-health-thresholds">
              {health.queue.supported
                ? JSON.stringify(health.queue.thresholds ?? health.derivation_slo?.thresholds ?? {})
                : t("systemSettings.memoryHealth.queueUnsupported")}
            </dd>

            <dt>{t("systemSettings.memoryHealth.breaches")}</dt>
            <dd data-testid="memory-derivation-health-breaches">
              {health.queue.supported
                ? JSON.stringify(health.queue.breaches ?? health.derivation_slo?.breaches ?? {})
                : t("systemSettings.memoryHealth.queueUnsupported")}
            </dd>
          </dl>

          <div className={styles.actions}>
            <button
              type="button"
              className="btn-secondary"
              data-testid="memory-derivation-retry"
              disabled={derivationRetryBusy || derivationRetry?.supported === false}
              onClick={() => void onRetryDerivation()}
            >
              {derivationRetryBusy
                ? t("systemSettings.memoryHealth.retrying")
                : t("systemSettings.memoryHealth.retryDerivation")}
            </button>
            {derivationRetry?.supported === false && (
              <span data-testid="memory-derivation-retry-reason" className={styles.hint}>
                {derivationRetry.reason || t("systemSettings.memoryHealth.retryUnsupported")}
              </span>
            )}
          </div>
          {derivationRetryResult && (
            <p role="status" data-testid="memory-derivation-retry-result" className={styles.hint}>
              {t("systemSettings.memoryHealth.retryResult", {
                status: derivationRetryResult.status,
                accepted: derivationRetryResult.accepted ? "yes" : "no",
              })}
            </p>
          )}

          <h3>{t("systemSettings.memoryHealth.indexSection")}</h3>
          <dl>
            <dt>{t("systemSettings.memoryHealth.indexStatus")}</dt>
            <dd data-testid="memory-index-status">{indexStatus}</dd>

            <dt>{t("systemSettings.memoryHealth.indexBackend")}</dt>
            <dd data-testid="memory-index-backend">{index?.backend ?? "—"}</dd>

            <dt>{t("systemSettings.memoryHealth.indexCompleteness")}</dt>
            <dd data-testid="memory-index-completeness">
              {indexApplicable
                ? `${formatCount(index?.indexed_count)}/${formatCount(index?.total_count)}`
                : t("systemSettings.memoryHealth.notApplicable")}
            </dd>

            <dt>{t("systemSettings.memoryHealth.indexMissing")}</dt>
            <dd data-testid="memory-index-missing">{formatCount(index?.missing_count)}</dd>

            <dt>{t("systemSettings.memoryHealth.indexDrift")}</dt>
            <dd data-testid="memory-index-drift">{formatCount(index?.drift_count)}</dd>

            <dt>{t("systemSettings.memoryHealth.indexSparseReady")}</dt>
            <dd data-testid="memory-index-sparse">
              {index?.sparse_ready === null || index?.sparse_ready === undefined
                ? "—"
                : index.sparse_ready
                  ? t("systemSettings.memoryHealth.yes")
                  : t("systemSettings.memoryHealth.no")}
            </dd>

            <dt>{t("systemSettings.memoryHealth.lastReconcile")}</dt>
            <dd data-testid="memory-index-last-reconcile">
              {formatDate(index?.last_reconcile_at)}
            </dd>

            <dt>{t("systemSettings.memoryHealth.indexReason")}</dt>
            <dd data-testid="memory-index-reason">
              {index?.partial_reason || (index?.reasons?.length ? index.reasons.join(", ") : "—")}
            </dd>
          </dl>

          <div className={styles.actions}>
            <button
              type="button"
              className="btn-secondary"
              data-testid="memory-index-reconcile"
              disabled={indexRetryBusy || indexRetry?.supported === false}
              onClick={() => void onReconcileIndex()}
            >
              {indexRetryBusy
                ? t("systemSettings.memoryHealth.retrying")
                : t("systemSettings.memoryHealth.reconcileIndex")}
            </button>
            {indexRetry?.supported === false && (
              <span data-testid="memory-index-reconcile-reason" className={styles.hint}>
                {indexRetry.reason || t("systemSettings.memoryHealth.retryUnsupported")}
              </span>
            )}
          </div>
          {indexRetryResult && (
            <p role="status" data-testid="memory-index-reconcile-result" className={styles.hint}>
              {t("systemSettings.memoryHealth.retryResult", {
                status: indexRetryResult.status,
                accepted: indexRetryResult.accepted ? "yes" : "no",
              })}
            </p>
          )}
        </div>
      )}
    </section>
  );
}
