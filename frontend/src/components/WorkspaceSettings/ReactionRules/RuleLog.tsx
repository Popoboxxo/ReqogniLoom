/**
 * RuleLog — the rule protocol extracted from the audit log (SPEC 6.7 / 8).
 *
 * Shows rule, item, actor, timestamp, attribute changes (`old → new`) and
 * error entries (`code` + `detail`). Scoped to the workspace filter and, in
 * the tenant settings, restricted to the visible tenant-wide rules.
 */

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useTranslation } from "react-i18next";

import { extractApiErrorMessage } from "../../../api/client";
import { reactionRulesApi, type ReactionRuleLogEntry } from "../../../api/reaction-rules";
import { collectPages } from "./collect-pages";
import styles from "./ReactionRules.module.css";

export interface RuleLogProps {
  workspaceId?: string | null;
  ruleIds?: readonly string[] | null;
  refreshKey?: number;
}

function formatValue(value: unknown): string {
  if (value === null || value === undefined) return "—";
  if (typeof value === "string") return value;
  try {
    return JSON.stringify(value);
  } catch {
    return String(value);
  }
}

function formatTimestamp(value: string | null): string {
  if (!value) return "—";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  return date.toLocaleString();
}

/** Stable identity of one protocol row for de-duplication across pages. */
function logEntryKey(entry: ReactionRuleLogEntry): string {
  return [
    entry.rule_id ?? "",
    entry.item_id,
    entry.timestamp ?? "",
    entry.attribute ?? "",
    entry.code ?? "",
  ].join("|");
}

export function RuleLog({
  workspaceId = null,
  ruleIds = null,
  refreshKey = 0,
}: RuleLogProps): JSX.Element {
  const { t } = useTranslation();
  const [entries, setEntries] = useState<ReactionRuleLogEntry[]>([]);
  const [isLoading, setIsLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const requestSeq = useRef(0);

  // `null` = no filter (all rows); a list = only rows of those rules. The key
  // keeps the two apart: `[]` joins to "" and must NOT collapse into "no
  // filter" the way a plain falsy check would.
  const ruleIdsKey = ruleIds === null ? null : ruleIds.join("|");
  const ruleFilter = useMemo<ReadonlySet<string> | null>(() => {
    if (ruleIdsKey === null) return null;
    return new Set(ruleIdsKey === "" ? [] : ruleIdsKey.split("|"));
  }, [ruleIdsKey]);

  const loadLog = useCallback(
    async (showLoading = false): Promise<void> => {
      const seq = requestSeq.current + 1;
      requestSeq.current = seq;
      const isCancelled = (): boolean => requestSeq.current !== seq;
      if (showLoading) setIsLoading(true);
      try {
        if (ruleFilter !== null && ruleFilter.size === 0) {
          // An active filter over zero visible rules shows zero rows; falling
          // through to the unfiltered list would leak every workspace's log.
          setEntries([]);
          setError(null);
          return;
        }
        const rows = await collectPages<ReactionRuleLogEntry>(
          (page) => reactionRulesApi.listLog({ workspace_id: workspaceId ?? undefined, page }),
          logEntryKey,
          { isCancelled }
        );
        if (isCancelled()) return;
        setEntries(
          ruleFilter === null
            ? rows
            : rows.filter(
                (row) =>
                  row.rule_id !== undefined && row.rule_id !== null && ruleFilter.has(row.rule_id)
              )
        );
        setError(null);
      } catch (err: unknown) {
        if (isCancelled()) return;
        setError(extractApiErrorMessage(err) ?? t("reactionRules.errorGeneric"));
      } finally {
        if (showLoading && !isCancelled()) setIsLoading(false);
      }
    },
    [ruleFilter, t, workspaceId]
  );

  useEffect(() => {
    void loadLog(true);
    return () => {
      // Invalidate the in-flight page walk of this effect run (unmount or a
      // changed scope/filter), so a late page cannot overwrite the new state.
      requestSeq.current += 1;
    };
  }, [loadLog, refreshKey]);

  return (
    <section className={styles.section} data-testid="rule-log">
      <div className={styles.sectionHeader}>
        <h2 className={styles.heading}>{t("reactionRules.log.title")}</h2>
        <div className={styles.actions}>
          <button
            type="button"
            className="btn-secondary"
            data-testid="rule-log-refresh"
            onClick={() => void loadLog()}
            disabled={isLoading}
          >
            {t("reactionRules.log.refresh")}
          </button>
        </div>
      </div>

      {error ? (
        <p role="alert" className={styles.error} data-testid="rule-log-error">
          {error}
        </p>
      ) : null}
      {isLoading ? (
        <p className={styles.hint} data-testid="rule-log-loading">
          {t("reactionRules.loading")}
        </p>
      ) : null}
      {!isLoading && !error && entries.length === 0 ? (
        <p className={styles.hint} data-testid="rule-log-empty">
          {t("reactionRules.log.empty")}
        </p>
      ) : null}

      {entries.length > 0 ? (
        <div className={styles.tableWrap}>
          <table className={styles.logTable} data-testid="rule-log-table">
            <thead>
              <tr>
                <th scope="col">{t("reactionRules.log.time")}</th>
                <th scope="col">{t("reactionRules.log.rule")}</th>
                <th scope="col">{t("reactionRules.log.item")}</th>
                <th scope="col">{t("reactionRules.log.actor")}</th>
                <th scope="col">{t("reactionRules.log.change")}</th>
                <th scope="col">{t("reactionRules.log.detail")}</th>
              </tr>
            </thead>
            <tbody>
              {entries.map((entry, index) => (
                <tr
                  key={`${entry.rule_id ?? "rule"}-${entry.item_id}-${entry.timestamp ?? index}-${index}`}
                  data-testid={`rule-log-row-${index}`}
                >
                  <td data-testid={`rule-log-time-${index}`}>{formatTimestamp(entry.timestamp)}</td>
                  <td data-testid={`rule-log-rule-${index}`}>
                    {entry.rule || entry.rule_id || "—"}
                  </td>
                  <td data-testid={`rule-log-item-${index}`}>
                    <span className={styles.code}>{entry.item_type}</span>{" "}
                    <span className={styles.code}>{entry.item_id}</span>
                  </td>
                  <td data-testid={`rule-log-actor-${index}`}>{entry.actor}</td>
                  <td data-testid={`rule-log-change-${index}`}>
                    {entry.attribute ? (
                      <>
                        <span className={styles.code}>{entry.attribute}</span>:{" "}
                        {formatValue(entry.old)} → {formatValue(entry.new)}
                      </>
                    ) : (
                      "—"
                    )}
                  </td>
                  <td data-testid={`rule-log-detail-${index}`}>
                    {entry.code ? (
                      <span className={styles.code} data-testid={`rule-log-code-${index}`}>
                        {entry.code}
                      </span>
                    ) : null}
                    {entry.code && entry.detail ? ": " : ""}
                    {entry.detail ?? ""}
                    {!entry.code && !entry.detail ? "—" : ""}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : null}
    </section>
  );
}
