/**
 * Inline "reaction rules were not executed" notice for import result panels
 * (SPEC-reaction-rules AC-17).
 *
 * Imports (CSV, ReqIF, snapshot) deliberately do NOT execute reaction rules:
 * a bulk import would otherwise fire an unbounded cascade of rule writes. The
 * result panel therefore says so and offers a manual recompute via
 * `POST /api/v1/reaction-rules/recompute/`.
 *
 * The recompute button is rendered only for workspace admins: the endpoint
 * requires admin/editor authority, and a non-admin would only collect a 403.
 * Everyone else still sees the notice text. The job feedback (id/status) and
 * a failed dispatch are surfaced inline, never as a toast.
 */

import { useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";

import { extractApiErrorMessage } from "../../../api/client";
import { reactionRulesApi, type ReactionJob } from "../../../api/reaction-rules";
import { useHasRole } from "../../../hooks/useHasRole";
import styles from "./ReactionRecomputeNotice.module.css";

export interface ReactionRecomputeNoticeProps {
  /**
   * Workspace the recompute runs in. The import result's own target workspace
   * when the response names one, the active workspace otherwise. No id means
   * no dispatchable action, so the button is hidden.
   */
  workspaceId?: string | null;
  /** Artifact item type the recompute targets (e.g. "Requirement"). */
  itemType: string;
  /**
   * Distinguishes the CSV / ReqIF / snapshot notices in `data-testid`s,
   * e.g. `csv` -> `csv-reaction-notice`, `csv-reaction-recompute`.
   */
  testIdPrefix: string;
}

export function ReactionRecomputeNotice({
  workspaceId,
  itemType,
  testIdPrefix,
}: ReactionRecomputeNoticeProps): JSX.Element {
  const { t } = useTranslation();
  const hasRole = useHasRole();
  const [job, setJob] = useState<ReactionJob | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [running, setRunning] = useState(false);

  // A dispatch belongs to exactly one workspace/item-type pair. Changing either
  // prop invalidates everything shown so far, so the notice must not keep the
  // old job id, the old error, or a spinner for a request that is no longer ours.
  const contextKey = `${workspaceId ?? ""}\u0000${itemType}`;
  const knownContextKey = useRef(contextKey);
  // Monotonic generation, bumped on every context switch: a response that was
  // dispatched under an older context is dropped instead of being written into
  // the new context's state (and a stale `finally` must not clear a new spinner).
  const requestGeneration = useRef(0);

  useEffect(() => {
    if (knownContextKey.current === contextKey) return;
    knownContextKey.current = contextKey;
    requestGeneration.current += 1;
    setJob(null);
    setError(null);
    setRunning(false);
  }, [contextKey]);

  const canRecompute = hasRole("admin") && Boolean(workspaceId);

  const run = async (): Promise<void> => {
    if (!workspaceId) return;
    const generation = requestGeneration.current;
    setRunning(true);
    setError(null);
    try {
      const dispatched = await reactionRulesApi.recompute({
        workspace_id: workspaceId,
        item_type: itemType,
      });
      if (generation !== requestGeneration.current) return;
      setJob(dispatched);
    } catch (err: unknown) {
      if (generation !== requestGeneration.current) return;
      setError(extractApiErrorMessage(err) ?? (err instanceof Error ? err.message : String(err)));
    } finally {
      if (generation === requestGeneration.current) setRunning(false);
    }
  };

  return (
    <div className={styles.notice} data-testid={`${testIdPrefix}-reaction-notice`}>
      <div className={styles.row}>
        <p className={styles.text}>{t("reactionRecompute.notRun")}</p>
        {canRecompute ? (
          <button
            type="button"
            className="btn-secondary"
            data-testid={`${testIdPrefix}-reaction-recompute`}
            onClick={() => void run()}
            disabled={running}
          >
            {running ? t("reactionRecompute.running") : t("reactionRecompute.run")}
          </button>
        ) : null}
      </div>
      {job ? (
        <p
          className={styles.feedback}
          data-testid={`${testIdPrefix}-reaction-job`}
          data-status={job.status}
        >
          {t("reactionRecompute.job", { id: job.id, status: job.status })}
        </p>
      ) : null}
      {error ? (
        <p role="alert" className={styles.error} data-testid={`${testIdPrefix}-reaction-error`}>
          {t("reactionRecompute.error", { message: error })}
        </p>
      ) : null}
    </div>
  );
}

ReactionRecomputeNotice.displayName = "ReactionRecomputeNotice";
