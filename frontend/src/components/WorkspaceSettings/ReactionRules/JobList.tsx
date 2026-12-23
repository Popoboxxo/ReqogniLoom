/**
 * JobList — async reaction-job overview and "Regeln jetzt nachrechnen".
 *
 * Shows status, counters (total/changed/skipped/failed), the
 * `loop_detected` marker, per-job errors and progress. Retry/cancel call the
 * job-control routes; a workspace job that ended `partial` (or still carries a
 * resume cursor) offers "Fortsetzen", which repeats the recompute call with
 * `resume_job_id`. While queued/running jobs exist the list refreshes itself
 * (plus a manual refresh button), so progress advances without a page reload.
 */

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useTranslation } from "react-i18next";

import { extractApiErrorMessage } from "../../../api/client";
import {
  REACTION_ITEM_TYPES,
  reactionRulesApi,
  type ReactionJob,
  type ReactionJobStatus,
  type ReactionRecomputePayload,
} from "../../../api/reaction-rules";
import { collectPages } from "./collect-pages";
import styles from "./ReactionRules.module.css";

export interface JobListProps {
  /** Workspace filter for `GET /reaction-rules/jobs/` (null = all readable). */
  filterWorkspaceId?: string | null;
  /** Workspace a "recompute" runs on. */
  recomputeWorkspaceId?: string | null;
  /** Restrict the displayed jobs to these rule ids (tenant scope). */
  ruleIds?: readonly string[] | null;
  defaultItemType?: string;
  canEdit?: boolean;
  refreshKey?: number;
  /** Bump to trigger a recompute from a parent (e.g. after saving a rule). */
  recomputeSignal?: number;
}

const STATUS_KEYS: Record<ReactionJobStatus, string> = {
  queued: "reactionRules.jobs.statusQueued",
  running: "reactionRules.jobs.statusRunning",
  succeeded: "reactionRules.jobs.statusSucceeded",
  partial: "reactionRules.jobs.statusPartial",
  failed: "reactionRules.jobs.statusFailed",
  cancelled: "reactionRules.jobs.statusCancelled",
};

function formatJobError(error: Record<string, unknown>): string {
  const detail = error.detail ?? error.message ?? error.error;
  if (typeof detail === "string" && detail.trim() !== "") return detail;
  try {
    return JSON.stringify(error);
  } catch {
    return String(error);
  }
}

function isActiveJob(job: ReactionJob): boolean {
  return job.status === "queued" || job.status === "running";
}

function canRetry(job: ReactionJob): boolean {
  return job.status === "failed" || job.status === "partial" || job.status === "cancelled";
}

function canCancel(job: ReactionJob): boolean {
  return job.status === "queued" || job.status === "running";
}

function canResume(job: ReactionJob): boolean {
  if (job.kind !== "workspace") return false;
  if (job.status === "succeeded" || job.status === "running" || job.status === "queued") {
    return false;
  }
  return job.status === "partial" || job.resume_cursor.trim() !== "";
}

export function JobList({
  filterWorkspaceId = null,
  recomputeWorkspaceId = null,
  ruleIds = null,
  defaultItemType = "Requirement",
  canEdit = true,
  refreshKey = 0,
  recomputeSignal = 0,
}: JobListProps): JSX.Element {
  const { t } = useTranslation();
  const [jobs, setJobs] = useState<ReactionJob[]>([]);
  const [isLoading, setIsLoading] = useState(true);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const [isRecomputing, setIsRecomputing] = useState(false);
  const [pendingJobId, setPendingJobId] = useState<string | null>(null);
  const [itemType, setItemType] = useState(defaultItemType || "Requirement");
  const lastRecomputeSignal = useRef(recomputeSignal);
  const requestSeq = useRef(0);

  // `null` = no filter (all jobs); a list = only jobs of those rules. The key
  // keeps the two apart: `[]` joins to "" and must NOT collapse into "no
  // filter" the way a plain falsy check would.
  const ruleIdsKey = ruleIds === null ? null : ruleIds.join("|");
  const ruleFilter = useMemo<ReadonlySet<string> | null>(() => {
    if (ruleIdsKey === null) return null;
    return new Set(ruleIdsKey === "" ? [] : ruleIdsKey.split("|"));
  }, [ruleIdsKey]);

  useEffect(() => {
    if (defaultItemType) setItemType(defaultItemType);
  }, [defaultItemType]);

  const refreshJobs = useCallback(
    async (extra?: ReactionJob, showLoading = false): Promise<void> => {
      const seq = requestSeq.current + 1;
      requestSeq.current = seq;
      const isCancelled = (): boolean => requestSeq.current !== seq;
      if (showLoading) setIsLoading(true);
      try {
        if (ruleFilter !== null && ruleFilter.size === 0) {
          // An active filter over zero visible rules shows zero jobs; falling
          // through to the unfiltered list would leak every workspace's jobs.
          setJobs([]);
          setLoadError(null);
          return;
        }
        const rows = await collectPages<ReactionJob>(
          (page) =>
            reactionRulesApi.listJobs({ workspace_id: filterWorkspaceId ?? undefined, page }),
          (job) => job.id,
          { isCancelled }
        );
        if (isCancelled()) return;
        let nextRows = rows;
        if (extra) {
          nextRows = nextRows.some((job) => job.id === extra.id)
            ? nextRows.map((job) => (job.id === extra.id ? extra : job))
            : [extra, ...nextRows];
        }
        setJobs(
          ruleFilter === null
            ? nextRows
            : nextRows.filter((job) => job.rule_id !== null && ruleFilter.has(job.rule_id))
        );
        setLoadError(null);
      } catch (err: unknown) {
        if (isCancelled()) return;
        setLoadError(extractApiErrorMessage(err) ?? t("reactionRules.errorGeneric"));
      } finally {
        if (showLoading && !isCancelled()) setIsLoading(false);
      }
    },
    [filterWorkspaceId, ruleFilter, t]
  );

  useEffect(() => {
    void refreshJobs(undefined, true);
    return () => {
      // Invalidate the in-flight page walk of this effect run (unmount or a
      // changed scope/filter), so a late page cannot overwrite the new state.
      requestSeq.current += 1;
    };
  }, [refreshJobs, refreshKey]);

  const hasActive = useMemo(() => jobs.some(isActiveJob), [jobs]);

  useEffect(() => {
    if (!hasActive) return;
    const timer = window.setInterval(() => {
      void refreshJobs();
    }, 3000);
    return () => window.clearInterval(timer);
  }, [hasActive, refreshJobs]);

  const runRecompute = useCallback(
    async (resumeJob?: ReactionJob): Promise<void> => {
      if (!recomputeWorkspaceId) {
        setActionError(t("reactionRules.jobs.recomputeNeedsWorkspace"));
        return;
      }
      setIsRecomputing(true);
      setActionError(null);
      try {
        const payload: ReactionRecomputePayload = {
          workspace_id: recomputeWorkspaceId,
          item_type: resumeJob?.item_type ?? itemType,
        };
        if (resumeJob) payload.resume_job_id = resumeJob.id;
        const job = await reactionRulesApi.recompute(payload);
        await refreshJobs(job);
      } catch (err: unknown) {
        setActionError(extractApiErrorMessage(err) ?? t("reactionRules.errorGeneric"));
      } finally {
        setIsRecomputing(false);
      }
    },
    [itemType, recomputeWorkspaceId, refreshJobs, t]
  );

  useEffect(() => {
    if (recomputeSignal !== lastRecomputeSignal.current) {
      lastRecomputeSignal.current = recomputeSignal;
      if (recomputeSignal > 0) void runRecompute();
    }
  }, [recomputeSignal, runRecompute]);

  const handleRetry = async (job: ReactionJob): Promise<void> => {
    setPendingJobId(job.id);
    setActionError(null);
    try {
      const updated = await reactionRulesApi.retryJob(job.id);
      await refreshJobs(updated);
    } catch (err: unknown) {
      setActionError(extractApiErrorMessage(err) ?? t("reactionRules.errorGeneric"));
    } finally {
      setPendingJobId(null);
    }
  };

  const handleCancel = async (job: ReactionJob): Promise<void> => {
    setPendingJobId(job.id);
    setActionError(null);
    try {
      const updated = await reactionRulesApi.cancelJob(job.id);
      await refreshJobs(updated);
    } catch (err: unknown) {
      setActionError(extractApiErrorMessage(err) ?? t("reactionRules.errorGeneric"));
    } finally {
      setPendingJobId(null);
    }
  };

  const displayError = loadError ?? actionError;

  return (
    <section className={styles.section} data-testid="reaction-job-list">
      <div className={styles.sectionHeader}>
        <h2 className={styles.heading}>{t("reactionRules.jobs.title")}</h2>
        <div className={styles.actions}>
          <button
            type="button"
            className="btn-secondary"
            data-testid="jobs-refresh"
            onClick={() => void refreshJobs()}
            disabled={isLoading}
          >
            {t("reactionRules.jobs.refresh")}
          </button>
        </div>
      </div>

      <div className={styles.fieldGrid}>
        <label className={styles.field}>
          <span className={styles.label}>{t("reactionRules.jobs.itemType")}</span>
          <select
            className="field-select"
            data-testid="recompute-item-type"
            value={itemType}
            onChange={(event) => setItemType(event.target.value)}
            disabled={!canEdit || isRecomputing}
          >
            {REACTION_ITEM_TYPES.map((entry) => (
              <option key={entry} value={entry}>
                {entry}
              </option>
            ))}
            {!REACTION_ITEM_TYPES.includes(itemType as (typeof REACTION_ITEM_TYPES)[number]) ? (
              <option value={itemType}>{itemType}</option>
            ) : null}
          </select>
        </label>
        <div className={styles.actions}>
          <button
            type="button"
            className="btn-primary"
            data-testid="recompute-now"
            onClick={() => void runRecompute()}
            disabled={!canEdit || isRecomputing || !recomputeWorkspaceId}
          >
            {isRecomputing
              ? t("reactionRules.jobs.recomputing")
              : t("reactionRules.jobs.recompute")}
          </button>
        </div>
      </div>
      {!recomputeWorkspaceId ? (
        <p className={styles.hint} data-testid="recompute-needs-workspace">
          {t("reactionRules.jobs.recomputeNeedsWorkspace")}
        </p>
      ) : null}

      {displayError ? (
        <p role="alert" className={styles.error} data-testid="reaction-jobs-error">
          {displayError}
        </p>
      ) : null}
      {isLoading ? (
        <p className={styles.hint} data-testid="reaction-jobs-loading">
          {t("reactionRules.jobs.loading")}
        </p>
      ) : null}
      {!isLoading && jobs.length === 0 ? (
        <p className={styles.hint} data-testid="reaction-jobs-empty">
          {t("reactionRules.jobs.empty")}
        </p>
      ) : null}

      {jobs.length > 0 ? (
        <ul className={styles.jobList}>
          {jobs.map((job) => {
            const processed = job.changed + job.skipped + job.failed_count;
            const max = job.total > 0 ? job.total : 1;
            return (
              <li
                key={job.id}
                className={styles.jobRow}
                data-testid={`reaction-job-row-${job.id}`}
                data-status={job.status}
              >
                <div className={styles.jobHeader}>
                  <span className={styles.rowTitle}>
                    {job.rule_name || job.rule_id || t("reactionRules.jobs.workspaceJob")}
                  </span>
                  <span className={styles.badge} data-testid={`job-status-${job.id}`}>
                    {t(STATUS_KEYS[job.status])}
                  </span>
                  <span className={styles.badge} data-testid={`job-kind-${job.id}`}>
                    {job.kind}
                  </span>
                  <span className={styles.code}>{job.item_type}</span>
                  {job.loop_detected ? (
                    <span
                      className={`${styles.badge} ${styles.badgeDanger}`}
                      data-testid={`job-loop-detected-${job.id}`}
                    >
                      {t("reactionRules.jobs.loopDetected")}
                    </span>
                  ) : null}
                </div>

                <dl className={styles.counters}>
                  <div className={styles.counterItem}>
                    <dt className={styles.counterLabel}>{t("reactionRules.jobs.total")}</dt>
                    <dd className={styles.counterValue} data-testid={`job-total-${job.id}`}>
                      {job.total}
                    </dd>
                  </div>
                  <div className={styles.counterItem}>
                    <dt className={styles.counterLabel}>{t("reactionRules.jobs.changed")}</dt>
                    <dd className={styles.counterValue} data-testid={`job-changed-${job.id}`}>
                      {job.changed}
                    </dd>
                  </div>
                  <div className={styles.counterItem}>
                    <dt className={styles.counterLabel}>{t("reactionRules.jobs.skipped")}</dt>
                    <dd className={styles.counterValue} data-testid={`job-skipped-${job.id}`}>
                      {job.skipped}
                    </dd>
                  </div>
                  <div className={styles.counterItem}>
                    <dt className={styles.counterLabel}>{t("reactionRules.jobs.failed")}</dt>
                    <dd className={styles.counterValue} data-testid={`job-failed-${job.id}`}>
                      {job.failed_count}
                    </dd>
                  </div>
                </dl>

                <div className={styles.field}>
                  <span className={styles.counterLabel} data-testid={`job-progress-text-${job.id}`}>
                    {t("reactionRules.jobs.progress")}: {processed}/{job.total}
                  </span>
                  <progress
                    className={styles.progress}
                    data-testid={`job-progress-${job.id}`}
                    value={Math.min(processed, max)}
                    max={max}
                  />
                </div>

                {job.errors.length > 0 ? (
                  <div className={styles.field} data-testid={`job-errors-${job.id}`}>
                    <span className={styles.fieldHeading}>{t("reactionRules.jobs.errors")}</span>
                    <ul className={styles.issueList}>
                      {job.errors.map((error, index) => (
                        <li
                          key={index}
                          className={styles.error}
                          data-testid={`job-error-${job.id}-${index}`}
                        >
                          {formatJobError(error)}
                        </li>
                      ))}
                    </ul>
                  </div>
                ) : null}

                <div className={styles.actions}>
                  {canEdit && canResume(job) ? (
                    <button
                      type="button"
                      className="btn-secondary btn-sm"
                      data-testid={`job-resume-${job.id}`}
                      onClick={() => void runRecompute(job)}
                      disabled={isRecomputing}
                    >
                      {t("reactionRules.jobs.resume")}
                    </button>
                  ) : null}
                  {canEdit && canRetry(job) ? (
                    <button
                      type="button"
                      className="btn-secondary btn-sm"
                      data-testid={`job-retry-${job.id}`}
                      onClick={() => void handleRetry(job)}
                      disabled={pendingJobId === job.id}
                    >
                      {t("reactionRules.jobs.retry")}
                    </button>
                  ) : null}
                  {canEdit && canCancel(job) ? (
                    <button
                      type="button"
                      className="btn-danger btn-sm"
                      data-testid={`job-cancel-${job.id}`}
                      onClick={() => void handleCancel(job)}
                      disabled={pendingJobId === job.id}
                    >
                      {t("reactionRules.jobs.cancel")}
                    </button>
                  ) : null}
                </div>
              </li>
            );
          })}
        </ul>
      ) : null}
    </section>
  );
}
