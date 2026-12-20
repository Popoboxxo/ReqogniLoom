/**
 * ARCH-L1-001 ReactFrontend — <ImpactRunPanel> (spec §4.7 / plan S6.2, S6.4, S6.5).
 *
 * The analysis half of the CR detail view: run status, the counters that exist
 * in the context, the truncation reason, the effective impact policy with its
 * per-key source, and the analyze/refresh controls with their explicit
 * role/feature gating.
 *
 * ## State model (S6.5) — response → state, never guessed
 *
 * | `latest_analysis`                    | state      |
 * |--------------------------------------|------------|
 * | `null`                               | `empty`    |
 * | `status = "pending"`                 | `pending`  |
 * | `status = "running"`                 | `running`  |
 * | `status = "failed"`                  | `failed`   |
 * | `status = "completed"` + `stale`     | `stale`    |
 * | `status = "completed"`               | `completed`|
 * | anything else                        | `unknown`  |
 *
 * `failed` deliberately uses the run detail's `error` string: the light
 * `latest_analysis` profile has no reason field, and inventing one ("something
 * went wrong") is worse than naming the server's own sentence. The view fetches
 * the run on demand and passes it in as `failedReason`.
 *
 * ## Counters (honesty note)
 *
 * `node_count`/`edge_count`/`path_count` live on `ImpactRun`, **not** on
 * `latest_analysis`, so this panel does not display them (it would need a
 * second request on every CR load). It shows what the context actually
 * carries: visible findings, blocking findings, highest weight, fan-out.
 *
 * Accessibility baseline: `aria-busy` on the running action, `aria-disabled`
 * semantics via a real `disabled` attribute (with a visible reason next to it,
 * never a silently missing button), focusable `<h2>` for the anchor target.
 */

import { useTranslation } from "react-i18next";

import type { ImpactLatestAnalysis, ImpactPolicy, ImpactStats } from "../../api/change-requests";
import { resolveBadgeVariant } from "../../utils/statusBadge";
import { Badge } from "../shared/Badge";
import styles from "./ChangeRequests.module.css";

/** Coarse run state derived purely from the response (see the table above). */
export type ImpactRunState =
  "empty" | "pending" | "running" | "failed" | "stale" | "completed" | "unknown";

/** Map `latest_analysis` to a render state. Exported for the RTL contract. */
export function resolveRunState(analysis: ImpactLatestAnalysis | null): ImpactRunState {
  if (analysis === null) return "empty";
  if (analysis.status === "failed") return "failed";
  if (analysis.status === "pending") return "pending";
  if (analysis.status === "running") return "running";
  if (analysis.status === "completed") return analysis.stale ? "stale" : "completed";
  return "unknown";
}

export interface ImpactRunPanelProps {
  analysis: ImpactLatestAnalysis | null;
  policy: ImpactPolicy;
  stats: ImpactStats;
  findingsCount: number;
  graphTruncated: boolean;
  truncatedReason: string | null;
  /** `ImpactRun.error` of the failed run, fetched on demand. */
  failedReason: string | null;
  canAnalyze: boolean;
  canForce: boolean;
  /** Why the analyze control is unavailable (write endpoint still missing). */
  analyzeUnavailableReason: string | null;
  /**
   * Why the forced-analysis control is unavailable. Separate from the analyze
   * reason because the two controls have different role gates (editor vs
   * approver): an approver may force but not analyze, so the forced control
   * must not inherit the editor-gate copy.
   */
  forceUnavailableReason?: string | null;
  /** In-flight refresh/analysis — drives `aria-busy`. */
  isBusy: boolean;
  /** Starts a normal impact analysis. Omitted while the write slice is unwired. */
  onAnalyze?: () => void;
  /**
   * Starts a *forced* impact analysis (`force: true`). Deliberately separate
   * from {@link onAnalyze}: forcing bypasses the graph fingerprint and is gated
   * on a different role (approver vs editor), so sharing one handler silently
   * sent the wrong request (H-144).
   */
  onForceAnalyze?: () => void;
  onRefresh: () => void;
}

/** Policy keys the panel can label; anything else renders its raw key. */
const POLICY_KEYS = [
  "trigger",
  "semantic_edges",
  "max_depth",
  "max_nodes",
  "min_weight",
  "llm_annotation",
] as const;

function formatPolicyValue(value: unknown, yes: string, no: string): string {
  if (value === null || value === undefined) return "—";
  if (typeof value === "boolean") return value ? yes : no;
  return String(value);
}

export function ImpactRunPanel({
  analysis,
  policy,
  stats,
  findingsCount,
  graphTruncated,
  truncatedReason,
  failedReason,
  canAnalyze,
  canForce,
  analyzeUnavailableReason,
  forceUnavailableReason,
  isBusy,
  onAnalyze,
  onForceAnalyze,
  onRefresh,
}: ImpactRunPanelProps): JSX.Element {
  const { t } = useTranslation();
  const state = resolveRunState(analysis);

  const stateLabel = (): string => {
    if (state === "empty") return t("changeRequests.run.empty");
    if (state === "unknown") return t("changeRequests.run.status.unknown");
    if (state === "stale") return t("changeRequests.run.status.completed");
    return t(`changeRequests.run.status.${state}`);
  };

  // Gating: the write path is not wired into this view yet (S6.11), so the
  // control is disabled for everyone — and says why. Role gating is layered on
  // top, not instead: an editor without the wiring still sees the reason that
  // applies to them.
  const analyzeDisabled = !canAnalyze || !onAnalyze || Boolean(analyzeUnavailableReason) || isBusy;
  const forceDisabled =
    !canForce ||
    !onForceAnalyze ||
    Boolean(forceUnavailableReason ?? analyzeUnavailableReason) ||
    isBusy;
  const analyzeReason = !canAnalyze
    ? t("changeRequests.gate.analyze")
    : (analyzeUnavailableReason ?? null);
  const forceReason = !canForce
    ? t("changeRequests.gate.force")
    : (forceUnavailableReason ?? analyzeUnavailableReason ?? null);

  const policyEntries = Object.entries(policy.effective);

  return (
    <section
      className={styles.section}
      aria-labelledby="cr-impact-run-heading"
      data-testid="cr-impact-run-panel"
    >
      <div className={styles.sectionHeadRow}>
        <h2 id="cr-impact-run-heading" tabIndex={-1} className={styles.sectionHeading}>
          {t("changeRequests.run.title")}
        </h2>
        <div className={styles.actionRow}>
          <button
            type="button"
            className="btn-secondary"
            data-testid="cr-impact-refresh"
            onClick={onRefresh}
            aria-busy={isBusy}
            disabled={isBusy}
          >
            {isBusy ? t("changeRequests.run.refreshing") : t("changeRequests.run.refresh")}
          </button>
          <button
            type="button"
            className="btn-primary"
            data-testid="cr-impact-analyze"
            onClick={onAnalyze}
            disabled={analyzeDisabled}
            aria-busy={isBusy}
          >
            {state === "stale" ? t("changeRequests.run.restart") : t("changeRequests.run.analyze")}
          </button>
          <button
            type="button"
            className="btn-secondary"
            data-testid="cr-impact-force"
            onClick={onForceAnalyze}
            disabled={forceDisabled}
            aria-busy={isBusy}
          >
            {t("changeRequests.run.force")}
          </button>
        </div>
      </div>

      {state === "empty" ? (
        <div data-testid="cr-impact-state-empty">
          <p className={styles.muted}>{t("changeRequests.run.empty")}</p>
          <p className={styles.hint}>{t("changeRequests.run.emptyHint")}</p>
        </div>
      ) : (
        <div data-testid={`cr-impact-state-${state}`}>
          <dl className={styles.inlineDefinitionList}>
            <div>
              <dt>{t("changeRequests.run.statusLabel")}</dt>
              <dd>
                <Badge variant={resolveBadgeVariant(state === "stale" ? "completed" : state)}>
                  {stateLabel()}
                </Badge>
              </dd>
            </div>
            {analysis ? (
              <>
                <div>
                  <dt>{t("changeRequests.run.finishedAt")}</dt>
                  <dd>{analysis.finished_at ?? t("changeRequests.changeSet.noValue")}</dd>
                </div>
                <div>
                  <dt>{t("changeRequests.run.algorithm")}</dt>
                  <dd className={styles.mono}>{analysis.algorithm_version}</dd>
                </div>
                <div>
                  <dt>{t("changeRequests.run.llmUsed")}</dt>
                  <dd>
                    {analysis.llm_used ? t("changeRequests.run.yes") : t("changeRequests.run.no")}
                  </dd>
                </div>
              </>
            ) : null}
          </dl>

          <dl className={styles.counterList}>
            <div>
              <dt>{t("changeRequests.run.counters.findings")}</dt>
              <dd className={styles.numericBold}>{findingsCount}</dd>
            </div>
            <div>
              <dt>{t("changeRequests.run.counters.blocking")}</dt>
              <dd className={styles.numericBold}>{stats.blocking_count}</dd>
            </div>
            <div>
              <dt>{t("changeRequests.run.counters.maxWeight")}</dt>
              <dd className={styles.numericBold}>{stats.max_weight}</dd>
            </div>
            <div>
              <dt>{t("changeRequests.run.counters.fanOut")}</dt>
              <dd className={styles.numericBold}>{stats.fan_out_max}</dd>
            </div>
          </dl>

          {state === "failed" ? (
            <p className={styles.stateError} data-testid="cr-impact-run-failed">
              {failedReason
                ? t("changeRequests.run.failedReason", { reason: failedReason })
                : t("changeRequests.run.failedNoReason")}{" "}
              <span className={styles.hint}>{t("changeRequests.run.failedHint")}</span>
            </p>
          ) : null}

          {state === "stale" ? (
            <p className={styles.stateWarning} data-testid="cr-impact-run-stale">
              {t("changeRequests.run.stale")}
            </p>
          ) : null}

          {state === "running" || state === "pending" ? (
            <p className={styles.hint} data-testid="cr-impact-run-running">
              {t("changeRequests.run.refresh")}
            </p>
          ) : null}

          {graphTruncated ? (
            <p className={styles.stateWarning} data-testid="cr-impact-run-truncated">
              {truncatedReason
                ? t("changeRequests.run.truncated", { reason: truncatedReason })
                : t("changeRequests.run.truncatedNoReason")}
            </p>
          ) : null}
        </div>
      )}

      {analyzeReason ? (
        <p className={styles.gateNote} data-testid="cr-impact-analyze-reason">
          {analyzeReason}
        </p>
      ) : null}
      {forceReason ? (
        <p className={styles.gateNote} data-testid="cr-impact-force-reason">
          {forceReason}
        </p>
      ) : null}

      <div className={styles.policyBlock} data-testid="cr-impact-policy">
        <h3 className={styles.subHeading}>{t("changeRequests.run.policy.title")}</h3>
        {policyEntries.length === 0 ? (
          <p className={styles.muted}>{t("changeRequests.run.policy.empty")}</p>
        ) : (
          <div className={styles.tableScroll}>
            <table className={styles.table}>
              <caption className="visually-hidden">{t("changeRequests.run.policy.title")}</caption>
              <thead>
                <tr>
                  <th scope="col">{t("changeRequests.run.policy.key")}</th>
                  <th scope="col">{t("changeRequests.run.policy.value")}</th>
                  <th scope="col">{t("changeRequests.run.policy.source")}</th>
                </tr>
              </thead>
              <tbody>
                {policyEntries.map(([key, value]) => {
                  const short = key.split(".").pop() ?? key;
                  const labelled = (POLICY_KEYS as readonly string[]).includes(short);
                  const source = policy.source[key];
                  return (
                    <tr key={key}>
                      <td>{labelled ? t(`changeRequests.run.policy.keys.${short}`) : short}</td>
                      <td className={styles.numeric}>
                        {formatPolicyValue(
                          value,
                          t("changeRequests.run.yes"),
                          t("changeRequests.run.no")
                        )}
                      </td>
                      <td>
                        {source === "workspace" || source === "global" || source === "default"
                          ? t(`changeRequests.run.policy.sourceValues.${source}`)
                          : t("changeRequests.changeSet.noValue")}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
      </div>
    </section>
  );
}
