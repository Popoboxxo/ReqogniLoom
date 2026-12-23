/**
 * DryRunPanel — evaluates one selected rule against one item without saving
 * anything (SPEC 6.7 / 8, AC-20).
 *
 * The panel only calls `POST /reaction-rules/{id}/dry-run/`; it never calls
 * create/update. The no-save contract is stated visibly. For a transition
 * rule the optional target state can be chosen; leaving it empty asks the
 * server for all configured target states, which are rendered per state.
 */

import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";

import { extractApiErrorMessage } from "../../../api/client";
import {
  reactionRulesApi,
  type ReactionRule,
  type ReactionRuleDryRunResponse,
  type ReactionRuleOutcome,
} from "../../../api/reaction-rules";
import styles from "./ReactionRules.module.css";

export interface DryRunPanelProps {
  rule: ReactionRule | null;
  canRun?: boolean;
}

function formatValue(value: unknown): string {
  if (typeof value === "string") return value;
  if (value === null || value === undefined) return "—";
  try {
    return JSON.stringify(value);
  } catch {
    return String(value);
  }
}

interface OutcomeViewProps {
  outcome: ReactionRuleOutcome | Partial<ReactionRuleOutcome>;
  testIdPrefix: string;
}

function OutcomeView({ outcome, testIdPrefix }: OutcomeViewProps): JSX.Element {
  const { t } = useTranslation();
  const changes = Object.entries(outcome.changes ?? {});
  const warnings = outcome.warnings ?? [];
  const comments = outcome.comments ?? [];
  const manualOverrides = outcome.manual_overrides ?? [];
  const blocked = outcome.blocked;

  return (
    <div className={styles.outcome} data-testid={testIdPrefix}>
      <div className={styles.field}>
        <span className={styles.fieldHeading}>{t("reactionRules.dryRun.changes")}</span>
        <div data-testid={`${testIdPrefix}-changes`}>
          {changes.length === 0 ? (
            <span className={styles.hint}>{t("reactionRules.dryRun.empty")}</span>
          ) : (
            <ul className={styles.issueList}>
              {changes.map(([attribute, value]) => (
                <li key={attribute} data-testid={`${testIdPrefix}-change-${attribute}`}>
                  <span className={styles.code}>{attribute}</span>: {formatValue(value)}
                </li>
              ))}
            </ul>
          )}
        </div>
      </div>

      {warnings.length > 0 ? (
        <div className={styles.field} data-testid={`${testIdPrefix}-warnings`}>
          <span className={styles.fieldHeading}>{t("reactionRules.dryRun.warnings")}</span>
          <ul className={styles.issueList}>
            {warnings.map((warning, index) => (
              <li
                key={`${warning.code}-${index}`}
                data-testid={`${testIdPrefix}-warning-${index}`}
                className={styles.warning}
              >
                <span className={styles.code}>{warning.code}</span>: {warning.detail}
                {warning.rule ? ` (${warning.rule})` : ""}
              </li>
            ))}
          </ul>
        </div>
      ) : null}

      {comments.length > 0 ? (
        <div className={styles.field} data-testid={`${testIdPrefix}-comments`}>
          <span className={styles.fieldHeading}>{t("reactionRules.dryRun.comments")}</span>
          <ul className={styles.issueList}>
            {comments.map((comment, index) => (
              <li key={index} data-testid={`${testIdPrefix}-comment-${index}`}>
                {comment}
              </li>
            ))}
          </ul>
        </div>
      ) : null}

      {manualOverrides.length > 0 ? (
        <div className={styles.field} data-testid={`${testIdPrefix}-manual-overrides`}>
          <span className={styles.fieldHeading}>{t("reactionRules.dryRun.manualOverrides")}</span>
          <ul className={styles.issueList}>
            {manualOverrides.map((field, index) => (
              <li
                key={`${field}-${index}`}
                data-testid={`${testIdPrefix}-manual-override-${index}`}
                className={styles.code}
              >
                {field}
              </li>
            ))}
          </ul>
        </div>
      ) : null}

      {blocked ? (
        <p role="alert" className={styles.error} data-testid={`${testIdPrefix}-blocked`}>
          {t("reactionRules.dryRun.blocked")}: {blocked.rule_name} — {blocked.detail}
        </p>
      ) : null}
    </div>
  );
}

export function DryRunPanel({ rule, canRun = true }: DryRunPanelProps): JSX.Element {
  const { t } = useTranslation();
  const [itemId, setItemId] = useState("");
  const [toState, setToState] = useState("");
  const [result, setResult] = useState<ReactionRuleDryRunResponse | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [isRunning, setIsRunning] = useState(false);
  const ruleId = rule?.id ?? null;

  useEffect(() => {
    setResult(null);
    setError(null);
    setToState("");
  }, [ruleId]);

  const handleRun = async (): Promise<void> => {
    if (!rule) return;
    const trimmed = itemId.trim();
    if (!trimmed) {
      setError(t("reactionRules.dryRun.itemRequired"));
      return;
    }
    setIsRunning(true);
    setError(null);
    setResult(null);
    try {
      const payload: { item_id: string; to_state?: string } = { item_id: trimmed };
      if (rule.trigger.kind === "transition" && toState.trim() !== "") {
        payload.to_state = toState.trim();
      }
      const response = await reactionRulesApi.dryRun(rule.id, payload);
      setResult(response);
    } catch (err: unknown) {
      setError(extractApiErrorMessage(err) ?? t("reactionRules.errorGeneric"));
    } finally {
      setIsRunning(false);
    }
  };

  const isTransition = rule?.trigger.kind === "transition";

  return (
    <section className={styles.section} data-testid="dry-run-panel">
      <div className={styles.sectionHeader}>
        <h2 className={styles.heading}>{t("reactionRules.dryRun.title")}</h2>
      </div>
      <p className={styles.hint} data-testid="dry-run-no-save-notice">
        {t("reactionRules.dryRun.hint")}
      </p>

      {!rule ? (
        <p className={styles.hint} data-testid="dry-run-no-rule">
          {t("reactionRules.dryRun.noRule")}
        </p>
      ) : (
        <>
          <div className={styles.fieldGrid}>
            <label className={styles.field}>
              <span className={styles.label}>{t("reactionRules.dryRun.itemId")}</span>
              <input
                className="field-input"
                data-testid="dry-run-item-id"
                value={itemId}
                onChange={(event) => setItemId(event.target.value)}
                disabled={isRunning || !canRun}
                spellCheck={false}
              />
            </label>
            {isTransition ? (
              <label className={styles.field}>
                <span className={styles.label}>{t("reactionRules.dryRun.toState")}</span>
                <select
                  className="field-select"
                  data-testid="dry-run-to-state"
                  value={toState}
                  onChange={(event) => setToState(event.target.value)}
                  disabled={isRunning || !canRun}
                >
                  <option value="">{t("reactionRules.dryRun.allStates")}</option>
                  {rule.trigger.kind === "transition"
                    ? rule.trigger.to.map((state) => (
                        <option key={state} value={state}>
                          {state}
                        </option>
                      ))
                    : null}
                </select>
              </label>
            ) : null}
          </div>

          <div className={styles.actions}>
            <button
              type="button"
              className="btn-primary"
              data-testid="dry-run-run"
              onClick={() => void handleRun()}
              disabled={isRunning || !canRun}
            >
              {isRunning ? t("reactionRules.dryRun.running") : t("reactionRules.dryRun.run")}
            </button>
          </div>
        </>
      )}

      {error ? (
        <p role="alert" className={styles.error} data-testid="dry-run-error">
          {error}
        </p>
      ) : null}

      {result ? (
        <div className={styles.stack} data-testid="dry-run-result">
          {result.to_states && result.outcomes ? (
            <div className={styles.stack} data-testid="dry-run-outcomes">
              {result.to_states.map((state) => (
                <div key={state} className={styles.stack} data-testid={`dry-run-state-${state}`}>
                  <h3 className={styles.subheading}>
                    {t("reactionRules.dryRun.toState")}: {state}
                  </h3>
                  <OutcomeView
                    outcome={result.outcomes?.[state] ?? {}}
                    testIdPrefix={`dry-run-outcome-${state}`}
                  />
                </div>
              ))}
            </div>
          ) : (
            <OutcomeView outcome={result} testIdPrefix="dry-run" />
          )}
        </div>
      ) : null}
    </section>
  );
}
