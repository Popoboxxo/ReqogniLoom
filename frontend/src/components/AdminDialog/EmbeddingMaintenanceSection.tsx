/**
 * ARCH-L1-001 ReactFrontend — Embedding dimension maintenance (GitHub #2210).
 *
 * Renders the ``embedding_state`` health row and the two guarded maintenance
 * actions that used to exist only as container commands:
 *
 *   - "Align columns" discards every stored vector (pgvector cannot cast
 *     between widths), so it is reachable only after a dry-run preview and
 *     behind a confirmation dialog that states the exact loss.
 *   - "Re-embed" fills the backlog. Missing vectors only by default, which
 *     makes it idempotent and resumable; "recompute existing" forces a full
 *     rewrite. Both are previewed before they run.
 *
 * Every action shows the resulting counters. Errors surface the server message
 * (e.g. the ownership refusal of the align DDL).
 */

import { useCallback, useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import {
  adminOpsApi,
  type AlignPreview,
  type AlignResult,
  type EmbeddingColumnStatus,
  type EmbeddingState,
  type ReembedPreview,
  type ReembedResult,
  type SystemHealthComponent,
} from "../../api/admin-ops";
import { ConfirmDialog } from "../shared/ConfirmDialog";
import { toUserErrorMessage } from "../../utils/userErrorMessage";
import styles from "./SystemHealthDialog.module.css";

export interface EmbeddingMaintenanceSectionProps {
  /** The ``embedding_state`` component of the health snapshot, if present. */
  component: SystemHealthComponent | null;
  /** Called after an applied action so the parent can refresh the snapshot. */
  onChanged?: () => void;
}

type Busy = "align-preview" | "align-apply" | "reembed-preview" | "reembed-apply" | null;

const STATE_CLASS: Record<string, string> = {
  ok: styles.embeddingStateOk,
  dimension_mismatch: styles.embeddingStateBad,
  config_mismatch: styles.embeddingStateBad,
  column_missing: styles.embeddingStateBad,
  provider_unavailable: styles.embeddingStateWarn,
  no_columns: styles.embeddingStateWarn,
  unknown: styles.embeddingStateWarn,
};

function count(value: number | null | undefined): string {
  return value === null || value === undefined ? "—" : String(value);
}

function columnsOf(component: SystemHealthComponent): EmbeddingColumnStatus[] {
  return component.columns ?? [];
}

export function EmbeddingMaintenanceSection({
  component,
  onChanged,
}: EmbeddingMaintenanceSectionProps): JSX.Element | null {
  const { t } = useTranslation();

  const [busy, setBusy] = useState<Busy>(null);
  const [error, setError] = useState<string | null>(null);
  const [alignPreview, setAlignPreview] = useState<AlignPreview | null>(null);
  const [alignResult, setAlignResult] = useState<AlignResult | null>(null);
  const [reembedForce, setReembedForce] = useState(false);
  const [reembedPreview, setReembedPreview] = useState<ReembedPreview | null>(null);
  const [reembedResult, setReembedResult] = useState<ReembedResult | null>(null);
  const [confirming, setConfirming] = useState<"align" | "reembed" | null>(null);

  // The snapshot row is the input every preview was computed from. A parent
  // refresh hands over a new row, so previews taken against the previous one
  // must not keep the apply buttons enabled on stale numbers (audit M-482).
  useEffect(() => {
    setAlignPreview(null);
    setReembedPreview(null);
  }, [component]);

  const previewAlign = useCallback(async (): Promise<void> => {
    setBusy("align-preview");
    setError(null);
    setAlignResult(null);
    try {
      const preview = (await adminOpsApi.alignEmbeddings({
        dry_run: true,
      })) as AlignPreview;
      setAlignPreview(preview);
    } catch (err) {
      setError(toUserErrorMessage(err, t));
    } finally {
      setBusy(null);
    }
  }, [t]);

  const applyAlign = useCallback(async (): Promise<void> => {
    setConfirming(null);
    setBusy("align-apply");
    setError(null);
    try {
      const result = (await adminOpsApi.alignEmbeddings({
        dry_run: false,
        confirm: "ALIGN",
        change_reason: "admin UI: align embedding column dimensions",
      })) as AlignResult;
      setAlignResult(result);
      setAlignPreview(null);
      onChanged?.();
    } catch (err) {
      setError(toUserErrorMessage(err, t));
    } finally {
      setBusy(null);
    }
  }, [onChanged, t]);

  const previewReembed = useCallback(async (): Promise<void> => {
    setBusy("reembed-preview");
    setError(null);
    setReembedResult(null);
    try {
      const preview = (await adminOpsApi.reembedEmbeddings({
        dry_run: true,
        force: reembedForce,
      })) as ReembedPreview;
      setReembedPreview(preview);
    } catch (err) {
      setError(toUserErrorMessage(err, t));
    } finally {
      setBusy(null);
    }
  }, [reembedForce, t]);

  const applyReembed = useCallback(async (): Promise<void> => {
    setConfirming(null);
    setBusy("reembed-apply");
    setError(null);
    try {
      const result = (await adminOpsApi.reembedEmbeddings({
        dry_run: false,
        force: reembedForce,
        confirm: "REEMBED",
        change_reason: reembedForce
          ? "admin UI: recompute all embeddings"
          : "admin UI: backfill missing embeddings",
      })) as ReembedResult;
      setReembedResult(result);
      setReembedPreview(null);
      onChanged?.();
    } catch (err) {
      setError(toUserErrorMessage(err, t));
    } finally {
      setBusy(null);
    }
  }, [onChanged, reembedForce, t]);

  if (!component) return null;

  const state = (component.state ?? "unknown") as EmbeddingState;
  const columns = columnsOf(component);
  const provider = component.provider;
  const alignDisabled = busy !== null || !alignPreview || alignPreview.noop;
  const reembedDisabled = busy !== null || !reembedPreview || reembedPreview.rows_selected === 0;

  return (
    <section data-testid="embedding-maintenance">
      <h3 className={styles.sectionHeading}>{t("systemHealth.embeddings.title")}</h3>

      <div data-testid="embedding-state-summary" className={styles.embeddingSummary}>
        <span
          data-testid="embedding-state-badge"
          className={`${styles.embeddingStateBadge} ${STATE_CLASS[state] ?? ""}`}
        >
          {t(`systemHealth.embeddings.state.${state}`)}
        </span>
        <span data-testid="embedding-state-detail" className={styles.componentDetail}>
          {component.detail}
        </span>
      </div>

      {provider && (
        <p data-testid="embedding-provider-line" className={styles.embeddingProvider}>
          {t("systemHealth.embeddings.providerLine", {
            provider: provider.name ?? "—",
            model: provider.model ?? "—",
            providerDims: count(provider.dimensions),
            configuredDims: count(component.configured_dimensions),
          })}
        </p>
      )}

      <table data-testid="embedding-column-table" className={styles.embeddingTable}>
        <thead>
          <tr>
            <th scope="col">{t("systemHealth.embeddings.column")}</th>
            <th scope="col">{t("systemHealth.embeddings.actual")}</th>
            <th scope="col">{t("systemHealth.embeddings.expected")}</th>
            <th scope="col">{t("systemHealth.embeddings.embedded")}</th>
            <th scope="col">{t("systemHealth.embeddings.nullRows")}</th>
          </tr>
        </thead>
        <tbody>
          {columns.map((column) => (
            <tr key={column.label} data-testid={`embedding-column-${column.label}`}>
              <td>{column.label}</td>
              <td
                className={
                  column.matches_configured ? styles.embeddingMatch : styles.embeddingMismatch
                }
              >
                {column.db_type ?? t("systemHealth.embeddings.absent")}
              </td>
              <td>{`vector(${count(component.configured_dimensions)})`}</td>
              <td>{`${count(column.rows_embedded)}/${count(column.rows_total)}`}</td>
              <td>
                <span data-testid={`embedding-null-${column.label}`}>
                  {count(column.rows_null)}
                </span>
              </td>
            </tr>
          ))}
        </tbody>
      </table>

      {error && (
        <p role="alert" data-testid="embedding-action-error" className={styles.errorText}>
          {error}
        </p>
      )}

      <div className={styles.embeddingActions}>
        <button
          type="button"
          className="btn-secondary"
          data-testid="embedding-align-preview"
          onClick={() => void previewAlign()}
          disabled={busy !== null}
          aria-busy={busy === "align-preview" || undefined}
          aria-label={
            busy === "align-preview" ? t("systemHealth.embeddings.previewAlign") : undefined
          }
        >
          {busy === "align-preview" ? (
            <span aria-hidden="true">…</span>
          ) : (
            t("systemHealth.embeddings.previewAlign")
          )}
        </button>
        <button
          type="button"
          className="btn-primary"
          data-testid="embedding-align-apply"
          onClick={() => setConfirming("align")}
          disabled={alignDisabled}
          aria-busy={busy === "align-apply" || undefined}
          aria-label={busy === "align-apply" ? t("systemHealth.embeddings.applyAlign") : undefined}
        >
          {busy === "align-apply" ? (
            <span aria-hidden="true">…</span>
          ) : (
            t("systemHealth.embeddings.applyAlign")
          )}
        </button>
      </div>

      {alignPreview && (
        <div data-testid="embedding-align-preview-box" className={styles.embeddingPreview}>
          {alignPreview.noop ? (
            <p>{t("systemHealth.embeddings.alignNoop")}</p>
          ) : (
            <>
              <p>
                {t("systemHealth.embeddings.alignPlan", {
                  columns: alignPreview.pending_columns.length,
                  target: alignPreview.target_type,
                })}
              </p>
              <p
                data-testid="embedding-align-warning"
                className={
                  alignPreview.rows_to_discard > 0 ? styles.embeddingWarning : styles.embeddingMuted
                }
              >
                {alignPreview.rows_to_discard > 0
                  ? t("systemHealth.embeddings.alignDiscards", {
                      count: alignPreview.rows_to_discard,
                    })
                  : t("systemHealth.embeddings.alignNoVectors")}
              </p>
            </>
          )}
        </div>
      )}

      {alignResult && (
        <p data-testid="embedding-align-result" role="status" className={styles.embeddingResult}>
          {t("systemHealth.embeddings.alignResult", {
            columns: alignResult.resized_columns.length,
            discarded: alignResult.rows_discarded,
          })}
        </p>
      )}

      <div className={styles.embeddingActions}>
        <label className={styles.embeddingCheckbox}>
          <input
            type="checkbox"
            data-testid="embedding-reembed-force"
            checked={reembedForce}
            onChange={(event) => {
              setReembedForce(event.target.checked);
              // A preview made for the other mode must not authorise this one.
              setReembedPreview(null);
              setReembedResult(null);
            }}
            disabled={busy !== null}
          />
          {t("systemHealth.embeddings.force")}
        </label>
        <button
          type="button"
          className="btn-secondary"
          data-testid="embedding-reembed-preview"
          onClick={() => void previewReembed()}
          disabled={busy !== null}
          aria-busy={busy === "reembed-preview" || undefined}
          aria-label={
            busy === "reembed-preview" ? t("systemHealth.embeddings.previewReembed") : undefined
          }
        >
          {busy === "reembed-preview" ? (
            <span aria-hidden="true">…</span>
          ) : (
            t("systemHealth.embeddings.previewReembed")
          )}
        </button>
        <button
          type="button"
          className="btn-primary"
          data-testid="embedding-reembed-apply"
          onClick={() => setConfirming("reembed")}
          disabled={reembedDisabled}
          aria-busy={busy === "reembed-apply" || undefined}
          aria-label={
            busy === "reembed-apply" ? t("systemHealth.embeddings.applyReembed") : undefined
          }
        >
          {busy === "reembed-apply" ? (
            <span aria-hidden="true">…</span>
          ) : (
            t("systemHealth.embeddings.applyReembed")
          )}
        </button>
      </div>

      {reembedPreview && (
        <div data-testid="embedding-reembed-preview-box" className={styles.embeddingPreview}>
          <p>
            {t("systemHealth.embeddings.reembedPlan", {
              selected: reembedPreview.rows_selected,
              pending: reembedPreview.rows_pending,
              remaining: reembedPreview.rows_remaining_after,
            })}
          </p>
          <ul className={styles.embeddingModelList}>
            {reembedPreview.models.map((entry) => (
              <li key={entry.key} data-testid={`embedding-reembed-model-${entry.key}`}>
                {t("systemHealth.embeddings.reembedModels", {
                  model: entry.model,
                  selected: entry.selected,
                  pending: entry.pending,
                })}
              </li>
            ))}
          </ul>
          <p className={styles.embeddingMuted}>{t("systemHealth.embeddings.reembedMemoryNote")}</p>
        </div>
      )}

      {reembedResult && (
        <p data-testid="embedding-reembed-result" role="status" className={styles.embeddingResult}>
          {t("systemHealth.embeddings.reembedResult", {
            embedded: reembedResult.embedded,
            failed: reembedResult.failed,
            remaining: reembedResult.rows_pending_after,
          })}
        </p>
      )}

      {confirming === "align" && alignPreview && (
        <ConfirmDialog
          title={t("systemHealth.embeddings.confirmAlignTitle")}
          message={t("systemHealth.embeddings.confirmAlignMessage", {
            count: alignPreview.rows_to_discard,
            target: alignPreview.target_type,
          })}
          confirmLabel={t("systemHealth.embeddings.applyAlign")}
          cancelLabel={t("actions.cancel")}
          testId="embedding-align-confirm"
          isSubmitting={busy === "align-apply"}
          onConfirm={() => void applyAlign()}
          onCancel={() => setConfirming(null)}
        />
      )}

      {confirming === "reembed" && reembedPreview && (
        <ConfirmDialog
          title={t("systemHealth.embeddings.confirmReembedTitle")}
          message={t("systemHealth.embeddings.confirmReembedMessage", {
            selected: reembedPreview.rows_selected,
            force: reembedForce ? t("common.yes") : t("common.no"),
          })}
          confirmLabel={t("systemHealth.embeddings.applyReembed")}
          cancelLabel={t("actions.cancel")}
          testId="embedding-reembed-confirm"
          isSubmitting={busy === "reembed-apply"}
          onConfirm={() => void applyReembed()}
          onCancel={() => setConfirming(null)}
        />
      )}
    </section>
  );
}
