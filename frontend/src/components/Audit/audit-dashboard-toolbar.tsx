/**
 * AuditDashboardToolbar — the SE-Auditor dashboard's control bar.
 *
 * Extracted verbatim from `audit-dashboard.tsx` (option N1): the toolbar's five
 * label+select blocks plus the "show suppressed" switch and the Refresh
 * button. It is a pure presentational move — every value comes in through the
 * grouped props object and every control only reports the intent back, so no
 * state ownership or run/scope semantics moved with it.
 *
 * It deliberately imports the same `audit-dashboard.module.css` module as the
 * dashboard: the `.toolbar`, `.toolbarLabel` and `.select` classes (the last
 * one pinned by `interactive-hit-targets.test.ts`) stay shared, not copied.
 */

import { useTranslation } from "react-i18next";
import type { AuditScopeKind } from "../../api/audit";
import type { Artifact } from "../../types";
import { ARTIFACT_TYPE_OPTIONS, SCOPES, artifactLabel } from "./audit-dashboard.logic";
import type { AuditSeverityFilter } from "./use-audit-filters";
import styles from "./audit-dashboard.module.css";

export interface AuditDashboardToolbarProps {
  /** Project/document/global scope selector; changing it also resets the
   * document-scope artifact pick (the host owns that reset). */
  scope: {
    value: AuditScopeKind;
    onChange: (value: AuditScopeKind) => void;
  };
  /** Document-scope artifact picker (rendered only while scope === "document"). */
  documentScope: {
    artifacts: Artifact[];
    value: string;
    onChange: (value: string) => void;
  };
  /** Client-side severity filter. */
  severity: {
    value: AuditSeverityFilter;
    onChange: (value: AuditSeverityFilter) => void;
  };
  /** Client-side rule filter with per-rule counters over the mounted rows. */
  rule: {
    value: string;
    options: ReadonlyArray<[string, number]>;
    onChange: (value: string) => void;
  };
  /** Server-side artifact-type filter. */
  artifactType: {
    value: string;
    onChange: (value: string) => void;
  };
  /** "Show suppressed" switch. */
  suppressed: {
    checked: boolean;
    onChange: (checked: boolean) => void;
  };
  /** Refresh button state and action. */
  refresh: {
    isLoading: boolean;
    onClick: () => void;
  };
}

export function AuditDashboardToolbar({
  scope,
  documentScope,
  severity,
  rule,
  artifactType,
  suppressed,
  refresh,
}: AuditDashboardToolbarProps): JSX.Element {
  const { t } = useTranslation();

  return (
    <div className={styles.toolbar}>
      <label className={styles.toolbarLabel}>
        {t("audit.scope.label", "Scope")}
        <select
          data-testid="audit-scope-select"
          value={scope.value}
          onChange={(e) => scope.onChange(e.target.value as AuditScopeKind)}
          className={styles.select}
        >
          {SCOPES.map((s) => (
            <option key={s} value={s}>
              {t(`audit.scope.${s}`, s)}
            </option>
          ))}
        </select>
      </label>

      {scope.value === "document" && (
        <label className={styles.toolbarLabel}>
          {t("audit.scopeArtifact.label", "Document")}
          <select
            data-testid="audit-scope-artifact-select"
            value={documentScope.value}
            onChange={(e) => documentScope.onChange(e.target.value)}
            disabled={documentScope.artifacts.length === 0}
            className={styles.select}
          >
            {documentScope.artifacts.length === 0 ? (
              <option value="">{t("audit.scopeArtifact.empty", "No artifacts available.")}</option>
            ) : (
              documentScope.artifacts.map((a) => (
                <option key={a.id} value={a.id}>
                  {artifactLabel(a)}
                </option>
              ))
            )}
          </select>
        </label>
      )}

      <label className={styles.toolbarLabel}>
        {t("audit.severityFilter.label", "Severity")}
        <select
          data-testid="audit-severity-filter"
          value={severity.value}
          onChange={(e) => severity.onChange(e.target.value as AuditSeverityFilter)}
          className={styles.select}
        >
          <option value="all">{t("audit.severityFilter.all", "All")}</option>
          <option value="blocker">{t("audit.severityFilter.blocker", "Blockers")}</option>
          <option value="warning">{t("audit.severityFilter.warning", "Warnings")}</option>
        </select>
      </label>

      {/* #1262: rule filter with per-rule counters (client-side). The
          counters count the mounted rows only, not the full run, so the
          control says so (#1382 follow-up) instead of implying a run total. */}
      <label className={styles.toolbarLabel}>
        {t("audit.ruleFilter.label")}
        <select
          data-testid="audit-rule-filter"
          title={t("audit.loadedOnlyCountsHint")}
          value={rule.value}
          onChange={(e) => rule.onChange(e.target.value)}
          className={styles.select}
        >
          <option value="all">{t("audit.ruleFilter.all")}</option>
          {rule.options.map(([id, count]) => (
            <option key={id} value={id}>
              {id} ({count})
            </option>
          ))}
        </select>
      </label>

      {/* #1262: artifact-type filter — server-side (a finding's artifact
          types cannot be derived client-side from its ids alone). */}
      <label className={styles.toolbarLabel}>
        {t("audit.artifactTypeFilter.label")}
        <select
          data-testid="audit-artifact-type-filter"
          value={artifactType.value}
          onChange={(e) => artifactType.onChange(e.target.value)}
          className={styles.select}
        >
          <option value="all">{t("audit.artifactTypeFilter.all")}</option>
          {ARTIFACT_TYPE_OPTIONS.map((type) => (
            <option key={type} value={type}>
              {t(`audit.artifactTypeFilter.${type}`)}
            </option>
          ))}
        </select>
      </label>

      {/* #569: default ON — nothing is hidden by default (O3). Unchecking
          filters suppressed findings out client-side. */}
      <label className={styles.toolbarLabel}>
        <input
          type="checkbox"
          data-testid="audit-show-suppressed"
          checked={suppressed.checked}
          onChange={(e) => suppressed.onChange(e.target.checked)}
        />
        {t("audit.showSuppressed", "Show suppressed")}
      </label>

      <button
        type="button"
        data-testid="audit-refresh-btn"
        onClick={refresh.onClick}
        disabled={refresh.isLoading}
        className="btn-primary"
      >
        {refresh.isLoading ? t("audit.refreshing", "Refreshing...") : t("audit.refresh", "Refresh")}
      </button>
    </div>
  );
}
