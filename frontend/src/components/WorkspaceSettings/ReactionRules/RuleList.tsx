/**
 * RuleList — visible rules of the active settings scope (workspace or tenant).
 *
 * Selection is a button list (keyboard reachable, visible focus) and the
 * "new rule" action opens an empty editor. A rule's stored execution error
 * (`rule.error`, set when an attribute it referenced was renamed/hidden) is
 * surfaced on the row so the admin sees broken rules before running a dry-run.
 */

import { useTranslation } from "react-i18next";

import type { ReactionRule, ReactionTrigger } from "../../../api/reaction-rules";
import styles from "./ReactionRules.module.css";

export interface RuleListProps {
  rules: readonly ReactionRule[];
  selectedId: string | null;
  onSelect: (rule: ReactionRule) => void;
  onNew: () => void;
  onRefresh: () => void;
  loading: boolean;
  error: string | null;
  canEdit: boolean;
}

function summarizeTrigger(trigger: ReactionTrigger): string {
  if (trigger.kind === "transition") {
    const from = trigger.from && trigger.from.length > 0 ? trigger.from.join(", ") : "*";
    const to = trigger.to.join(", ");
    return `${from} → ${to}`;
  }
  return trigger.fields.join(", ");
}

export function RuleList({
  rules,
  selectedId,
  onSelect,
  onNew,
  onRefresh,
  loading,
  error,
  canEdit,
}: RuleListProps): JSX.Element {
  const { t } = useTranslation();

  return (
    <section className={styles.section} data-testid="reaction-rules-list-section">
      <div className={styles.sectionHeader}>
        <h2 className={styles.heading}>{t("reactionRules.title")}</h2>
        <div className={styles.actions}>
          <button
            type="button"
            className="btn-secondary"
            data-testid="reaction-rules-refresh"
            onClick={onRefresh}
            disabled={loading}
          >
            {t("reactionRules.refresh")}
          </button>
          <button
            type="button"
            className="btn-primary"
            data-testid="reaction-rule-new"
            onClick={onNew}
            disabled={!canEdit}
          >
            {t("reactionRules.newRule")}
          </button>
        </div>
      </div>

      {loading ? (
        <p className={styles.hint} data-testid="reaction-rules-loading">
          {t("reactionRules.loading")}
        </p>
      ) : null}
      {error ? (
        <p role="alert" className={styles.error} data-testid="reaction-rules-error">
          {error}
        </p>
      ) : null}

      {!loading && !error && rules.length === 0 ? (
        <p className={styles.hint} data-testid="reaction-rules-empty">
          {t("reactionRules.empty")}
        </p>
      ) : null}

      {rules.length > 0 ? (
        <ul className={styles.list} data-testid="reaction-rules-list">
          {rules.map((rule) => {
            const selected = rule.id === selectedId;
            return (
              <li key={rule.id}>
                <button
                  type="button"
                  className={`btn-ghost ${styles.ruleRow} ${selected ? styles.ruleRowActive : ""}`}
                  data-testid={`reaction-rule-row-${rule.id}`}
                  aria-current={selected ? "true" : undefined}
                  onClick={() => onSelect(rule)}
                >
                  <span className={styles.rowTitle}>{rule.name || rule.key}</span>
                  <span className={styles.rowMeta}>
                    <span className={styles.code}>{rule.key}</span>
                    <span>{rule.item_type}</span>
                    <span className={styles.badge}>{rule.trigger.kind}</span>
                    <span>{summarizeTrigger(rule.trigger)}</span>
                    <span className={styles.badge}>
                      {rule.active ? t("reactionRules.active") : t("reactionRules.inactive")}
                    </span>
                  </span>
                  {rule.error ? (
                    <span
                      role="alert"
                      className={styles.error}
                      data-testid={`reaction-rule-row-error-${rule.id}`}
                    >
                      {rule.error}
                    </span>
                  ) : null}
                </button>
              </li>
            );
          })}
        </ul>
      ) : null}
    </section>
  );
}
