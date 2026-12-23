/**
 * RuleEditor — create/edit one reaction rule (SPEC 8).
 *
 * The expression inputs reuse the shared combobox pattern
 * (`RuleExpressionField`) with suggestions from the reaction capabilities
 * endpoint, so extended attributes, functions and link types are offered as
 * the server's parser accepts them. Validation is run through
 * `POST /reaction-rules/validate/` before saving (and on demand) so cycle
 * paths and workspace state hints are visible; a save refused with
 * `RULE_CYCLE` also surfaces the server's cycle path.
 *
 * Matrices are edited as a small draft grid and serialised back to the
 * `{matrix: {row: {column: value}}}` wire shape on save.
 */

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useTranslation } from "react-i18next";

import { extractApiErrorMessage } from "../../../api/client";
import {
  REACTION_ITEM_TYPES,
  reactionRulesApi,
  type ReactionAction,
  type ReactionActionType,
  type ReactionCapabilities,
  type ReactionDirection,
  type ReactionMatrices,
  type ReactionRule,
  type ReactionRuleValidationError,
  type ReactionRuleValidationReport,
  type ReactionRuleWritePayload,
  type ReactionWorkspaceIssue,
} from "../../../api/reaction-rules";
import { useReportDirty } from "../../../hooks/use-report-dirty";
import { ConfirmDialog } from "../../shared/ConfirmDialog";
import { RuleExpressionField } from "./RuleExpressionField";
import styles from "./ReactionRules.module.css";

export interface RuleEditorProps {
  scope: "workspace" | "tenant";
  workspaceId: string | null;
  capabilitiesWorkspaceId: string | null;
  rule: ReactionRule | null;
  canEdit: boolean;
  onSaved: (rule: ReactionRule) => void;
  onDeleted: (ruleId: string) => void;
  onCancelNew?: () => void;
  onDirtyChange?: (dirty: boolean) => void;
}

type TriggerKind = "attributes_changed" | "transition";

interface ActionDraft {
  type: ReactionActionType;
  text: string;
  attribute: string;
  expression: string;
  link_type: string;
  direction: ReactionDirection;
  item_type: string;
}

interface MatrixRowDraft {
  name: string;
  values: Record<string, string>;
}

interface MatrixDraft {
  name: string;
  columns: string[];
  rows: MatrixRowDraft[];
}

interface RuleDraft {
  key: string;
  name: string;
  item_type: string;
  active: boolean;
  order: string;
  triggerKind: TriggerKind;
  triggerFields: string;
  triggerFrom: string;
  triggerTo: string;
  condition: string;
  actions: ActionDraft[];
  matrices: MatrixDraft[];
}

const COMPUTING_ACTIONS: readonly ReactionActionType[] = ["set_value", "recompute_linked"];
const ALL_ACTION_TYPES: readonly ReactionActionType[] = [
  "warn",
  "block",
  "add_comment",
  "set_value",
  "recompute_linked",
];
const TEXT_ACTION_TYPES: readonly ReactionActionType[] = ["warn", "block", "add_comment"];

function actionDraftFrom(action: ReactionAction): ActionDraft {
  return {
    type: action.type,
    text: action.text ?? "",
    attribute: action.attribute ?? "",
    expression: action.expression ?? "",
    link_type: action.link_type ?? "",
    direction: action.direction === "incoming" ? "incoming" : "outgoing",
    item_type: action.item_type ?? "Requirement",
  };
}

function matricesToDrafts(matrices: ReactionMatrices | undefined): MatrixDraft[] {
  if (!matrices || typeof matrices !== "object") return [];
  return Object.entries(matrices).map(([name, rows]) => {
    const rowEntries = Object.entries(rows ?? {});
    const columns: string[] = [];
    for (const [, cells] of rowEntries) {
      for (const column of Object.keys(cells ?? {})) {
        if (!columns.includes(column)) columns.push(column);
      }
    }
    return {
      name,
      columns,
      rows: rowEntries.map(([rowName, cells]) => ({
        name: rowName,
        values: Object.fromEntries(
          columns.map((column) => [
            column,
            cells?.[column] === undefined ? "" : String(cells[column]),
          ])
        ),
      })),
    };
  });
}

function ruleToDraft(rule: ReactionRule | null): RuleDraft {
  if (!rule) {
    return {
      key: "",
      name: "",
      item_type: "Requirement",
      active: true,
      order: "100",
      triggerKind: "attributes_changed",
      triggerFields: "",
      triggerFrom: "",
      triggerTo: "",
      condition: "",
      actions: [actionDraftFrom({ type: "warn", text: "" })],
      matrices: [],
    };
  }
  const trigger = rule.trigger;
  const isTransition = trigger.kind === "transition";
  return {
    key: rule.key,
    name: rule.name,
    item_type: rule.item_type,
    active: rule.active,
    order: String(rule.order),
    triggerKind: isTransition ? "transition" : "attributes_changed",
    triggerFields: isTransition ? "" : trigger.fields.join(", "),
    triggerFrom: isTransition ? (trigger.from ?? []).join(", ") : "",
    triggerTo: isTransition ? trigger.to.join(", ") : "",
    condition: rule.condition ?? "",
    actions:
      Array.isArray(rule.actions) && rule.actions.length > 0
        ? rule.actions.map(actionDraftFrom)
        : [actionDraftFrom({ type: "warn", text: "" })],
    matrices: matricesToDrafts(rule.matrices),
  };
}

function splitList(text: string): string[] {
  return text
    .split(",")
    .map((entry) => entry.trim())
    .filter((entry) => entry.length > 0);
}

function draftsToMatrices(drafts: readonly MatrixDraft[]): ReactionMatrices {
  const result: ReactionMatrices = {};
  for (const matrix of drafts) {
    const name = matrix.name.trim();
    if (!name) continue;
    const rows: Record<string, Record<string, string>> = {};
    for (const row of matrix.rows) {
      const rowName = row.name.trim();
      if (!rowName) continue;
      const cells: Record<string, string> = {};
      for (const column of matrix.columns) {
        const columnName = column.trim();
        if (!columnName) continue;
        cells[columnName] = row.values[column] ?? "";
      }
      rows[rowName] = cells;
    }
    result[name] = rows;
  }
  return result;
}

function actionToWire(action: ActionDraft): ReactionAction {
  if (action.type === "set_value") {
    return {
      type: "set_value",
      attribute: action.attribute,
      expression: action.expression,
    };
  }
  if (action.type === "recompute_linked") {
    return {
      type: "recompute_linked",
      link_type: action.link_type,
      direction: action.direction,
      item_type: action.item_type,
    };
  }
  return { type: action.type, text: action.text };
}

function buildPayload(
  draft: RuleDraft,
  scope: "workspace" | "tenant",
  workspaceId: string | null,
  order: number
): ReactionRuleWritePayload {
  const trigger =
    draft.triggerKind === "transition"
      ? {
          kind: "transition" as const,
          from: splitList(draft.triggerFrom),
          to: splitList(draft.triggerTo),
        }
      : {
          kind: "attributes_changed" as const,
          fields: splitList(draft.triggerFields),
        };
  return {
    workspace_id: scope === "workspace" ? workspaceId : null,
    key: draft.key.trim(),
    name: draft.name.trim(),
    item_type: draft.item_type,
    active: draft.active,
    order,
    trigger,
    condition: draft.condition,
    actions: draft.actions.map(actionToWire),
    matrices: draftsToMatrices(draft.matrices),
  };
}

function formatCycle(cycle: readonly (readonly string[])[]): string {
  const single = new Set(cycle.map((node) => node[0])).size <= 1;
  return cycle.map(([itemType, field]) => (single ? field : `${itemType}.${field}`)).join(" → ");
}

function cycleFromError(err: unknown): { cycle: string[][] | null; cyclePath: string | null } {
  if (!err || typeof err !== "object") return { cycle: null, cyclePath: null };
  const record = err as Record<string, unknown>;
  const candidates: unknown[] = [record.details];
  if (record.error && typeof record.error === "object") {
    const envelope = record.error as Record<string, unknown>;
    candidates.push(envelope.details);
  }
  for (const details of candidates) {
    if (details && typeof details === "object" && !Array.isArray(details)) {
      const detailsRecord = details as Record<string, unknown>;
      const rawCycle = detailsRecord.cycle;
      const cycle = Array.isArray(rawCycle)
        ? rawCycle
            .filter((node): node is unknown[] => Array.isArray(node) && node.length >= 2)
            .map((node) => [String(node[0]), String(node[1])])
        : null;
      const cyclePath =
        typeof detailsRecord.cycle_path === "string" ? detailsRecord.cycle_path : null;
      if ((cycle && cycle.length > 0) || cyclePath) return { cycle, cyclePath };
    }
  }
  const code =
    typeof record.code === "string"
      ? record.code
      : record.error && typeof record.error === "object"
        ? (record.error as Record<string, unknown>).code
        : undefined;
  if (code === "RULE_CYCLE") {
    return { cycle: null, cyclePath: extractApiErrorMessage(err) };
  }
  return { cycle: null, cyclePath: null };
}

function actionTypeLabelKey(type: ReactionActionType): string {
  switch (type) {
    case "warn":
      return "reactionRules.actionWarn";
    case "block":
      return "reactionRules.actionBlock";
    case "add_comment":
      return "reactionRules.actionComment";
    case "set_value":
      return "reactionRules.actionSetValue";
    case "recompute_linked":
      return "reactionRules.actionRecomputeLinked";
  }
}

export function RuleEditor({
  scope,
  workspaceId,
  capabilitiesWorkspaceId,
  rule,
  canEdit,
  onSaved,
  onDeleted,
  onCancelNew,
  onDirtyChange,
}: RuleEditorProps): JSX.Element {
  const { t } = useTranslation();
  const [draft, setDraft] = useState<RuleDraft>(() => ruleToDraft(rule));
  const [baseline, setBaseline] = useState<string>(() => JSON.stringify(ruleToDraft(rule)));
  const [capabilities, setCapabilities] = useState<ReactionCapabilities | null>(null);
  const [capsError, setCapsError] = useState<string | null>(null);
  const [validationErrors, setValidationErrors] = useState<ReactionRuleValidationError[]>([]);
  const [cycle, setCycle] = useState<string[][] | null>(null);
  const [cyclePath, setCyclePath] = useState<string | null>(null);
  const [workspaceIssues, setWorkspaceIssues] = useState<ReactionWorkspaceIssue[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [savedNotice, setSavedNotice] = useState<string | null>(null);
  const [isChecking, setIsChecking] = useState(false);
  const [isSaving, setIsSaving] = useState(false);
  const [confirmDelete, setConfirmDelete] = useState(false);
  const justSavedRef = useRef(false);
  const ruleId = rule?.id ?? null;

  // Reset the editor when another rule (or "new") is selected. A save that
  // transitions new -> saved keeps the notice, because the fields already
  // hold the server's answer.
  useEffect(() => {
    const next = ruleToDraft(rule);
    setDraft(next);
    setBaseline(JSON.stringify(next));
    setValidationErrors([]);
    setCycle(null);
    setCyclePath(null);
    setWorkspaceIssues([]);
    setError(null);
    if (justSavedRef.current) {
      justSavedRef.current = false;
    } else {
      setSavedNotice(null);
    }
    // ruleId is the identity that changes; rule updates with the same id
    // (e.g. after a save) must not clobber a user's in-progress edits.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [ruleId]);

  useEffect(() => {
    if (!capabilitiesWorkspaceId || !draft.item_type) {
      setCapabilities(null);
      setCapsError(null);
      return;
    }
    let cancelled = false;
    setCapsError(null);
    reactionRulesApi
      .capabilities(capabilitiesWorkspaceId, draft.item_type)
      .then((result) => {
        if (!cancelled) setCapabilities(result);
      })
      .catch((err: unknown) => {
        if (cancelled) return;
        setCapabilities(null);
        setCapsError(extractApiErrorMessage(err) ?? "");
      });
    return () => {
      cancelled = true;
    };
  }, [capabilitiesWorkspaceId, draft.item_type]);

  const matrixNames = useMemo(
    () => draft.matrices.map((matrix) => matrix.name).filter((name) => name.trim() !== ""),
    [draft.matrices]
  );
  const currentSnapshot = useMemo(() => JSON.stringify(draft), [draft]);
  useReportDirty(canEdit && currentSnapshot !== baseline, onDirtyChange);

  const applyReport = useCallback((report: ReactionRuleValidationReport): void => {
    setValidationErrors(report.errors ?? []);
    setCycle(report.cycle ?? null);
    setCyclePath(
      report.cycle_path ??
        (report.cycle && report.cycle.length > 0 ? formatCycle(report.cycle) : null)
    );
    setWorkspaceIssues(report.workspace_issues ?? []);
  }, []);

  const updateDraft = useCallback(
    <K extends keyof RuleDraft>(field: K, value: RuleDraft[K]): void => {
      setSavedNotice(null);
      setDraft((current) => ({ ...current, [field]: value }));
    },
    []
  );

  const updateAction = useCallback((index: number, patch: Partial<ActionDraft>): void => {
    setSavedNotice(null);
    setDraft((current) => ({
      ...current,
      actions: current.actions.map((action, position) =>
        position === index ? { ...action, ...patch } : action
      ),
    }));
  }, []);

  const addAction = useCallback((): void => {
    setSavedNotice(null);
    setDraft((current) => ({
      ...current,
      actions: [...current.actions, actionDraftFrom({ type: "warn", text: "" })],
    }));
  }, []);

  const removeAction = useCallback((index: number): void => {
    setSavedNotice(null);
    setDraft((current) => ({
      ...current,
      actions: current.actions.filter((_action, position) => position !== index),
    }));
  }, []);

  const triggerKindChanged = useCallback((kind: TriggerKind): void => {
    setSavedNotice(null);
    setDraft((current) => ({
      ...current,
      triggerKind: kind,
      actions:
        kind === "transition"
          ? current.actions.map((action) =>
              COMPUTING_ACTIONS.includes(action.type)
                ? { ...action, type: "warn" as const }
                : action
            )
          : current.actions,
    }));
  }, []);

  const updateMatrix = useCallback(
    (index: number, updater: (matrix: MatrixDraft) => MatrixDraft): void => {
      setSavedNotice(null);
      setDraft((current) => ({
        ...current,
        matrices: current.matrices.map((matrix, position) =>
          position === index ? updater(matrix) : matrix
        ),
      }));
    },
    []
  );

  const addMatrix = useCallback((): void => {
    setSavedNotice(null);
    setDraft((current) => {
      let index = current.matrices.length + 1;
      const used = new Set(current.matrices.map((matrix) => matrix.name));
      while (used.has(`matrix_${index}`)) index += 1;
      const name = `matrix_${index}`;
      return {
        ...current,
        matrices: [
          ...current.matrices,
          {
            name,
            columns: ["column_1"],
            rows: [{ name: "row_1", values: { column_1: "" } }],
          },
        ],
      };
    });
  }, []);

  const renameMatrixColumn = useCallback(
    (matrixIndex: number, columnIndex: number, nextName: string): void => {
      updateMatrix(matrixIndex, (matrix) => {
        const previous = matrix.columns[columnIndex] ?? "";
        const columns = matrix.columns.map((column, position) =>
          position === columnIndex ? nextName : column
        );
        const rows = matrix.rows.map((row) => {
          if (previous === nextName) return row;
          const values = { ...row.values, [nextName]: row.values[previous] ?? "" };
          delete values[previous];
          return { ...row, values };
        });
        return { ...matrix, columns, rows };
      });
    },
    [updateMatrix]
  );

  const removeMatrixColumn = useCallback(
    (matrixIndex: number, columnIndex: number): void => {
      updateMatrix(matrixIndex, (matrix) => {
        const removed = matrix.columns[columnIndex] ?? "";
        const columns = matrix.columns.filter((_column, position) => position !== columnIndex);
        const rows = matrix.rows.map((row) => {
          const values = { ...row.values };
          delete values[removed];
          return { ...row, values };
        });
        return { ...matrix, columns, rows };
      });
    },
    [updateMatrix]
  );

  const addMatrixRow = useCallback(
    (matrixIndex: number): void => {
      updateMatrix(matrixIndex, (matrix) => {
        let index = matrix.rows.length + 1;
        const used = new Set(matrix.rows.map((row) => row.name));
        while (used.has(`row_${index}`)) index += 1;
        return {
          ...matrix,
          rows: [
            ...matrix.rows,
            {
              name: `row_${index}`,
              values: Object.fromEntries(matrix.columns.map((column) => [column, ""])),
            },
          ],
        };
      });
    },
    [updateMatrix]
  );

  const addMatrixColumn = useCallback(
    (matrixIndex: number): void => {
      updateMatrix(matrixIndex, (matrix) => {
        let index = matrix.columns.length + 1;
        const used = new Set(matrix.columns);
        while (used.has(`column_${index}`)) index += 1;
        const name = `column_${index}`;
        return {
          ...matrix,
          columns: [...matrix.columns, name],
          rows: matrix.rows.map((row) => ({
            ...row,
            values: { ...row.values, [name]: "" },
          })),
        };
      });
    },
    [updateMatrix]
  );

  const parseOrder = useCallback((raw: string): number | null => {
    const trimmed = raw.trim();
    if (!/^-?\d+$/.test(trimmed)) return null;
    const value = Number(trimmed);
    return Number.isSafeInteger(value) ? value : null;
  }, []);

  const buildCurrentPayload = useCallback((): ReactionRuleWritePayload | null => {
    const order = parseOrder(draft.order);
    if (order === null) {
      setError(t("reactionRules.invalidOrder"));
      return null;
    }
    return buildPayload(draft, scope, workspaceId, order);
  }, [draft, parseOrder, scope, t, workspaceId]);

  const validateCurrent = useCallback(
    async (showErrors: boolean): Promise<ReactionRuleValidationReport | null> => {
      const payload = buildCurrentPayload();
      if (!payload) return null;
      if (showErrors) {
        setIsChecking(true);
        setError(null);
      }
      try {
        const report = await reactionRulesApi.validate({
          ...payload,
          ...(rule ? { rule_id: rule.id } : {}),
        });
        applyReport(report);
        return report;
      } catch (err: unknown) {
        if (showErrors) setError(extractApiErrorMessage(err) ?? t("reactionRules.errorGeneric"));
        return null;
      } finally {
        if (showErrors) setIsChecking(false);
      }
    },
    [applyReport, buildCurrentPayload, rule, t]
  );

  const handleCheck = useCallback(async (): Promise<void> => {
    await validateCurrent(true);
  }, [validateCurrent]);

  const handleSave = useCallback(async (): Promise<void> => {
    setIsSaving(true);
    setError(null);
    setSavedNotice(null);
    try {
      const payload = buildCurrentPayload();
      if (!payload) return;
      const report = await reactionRulesApi.validate({
        ...payload,
        ...(rule ? { rule_id: rule.id } : {}),
      });
      applyReport(report);
      if ((report.errors ?? []).length > 0) return;
      const saved = rule
        ? await reactionRulesApi.update(rule.id, {
            ...payload,
            expected_version: rule.version,
          })
        : await reactionRulesApi.create(payload);
      justSavedRef.current = true;
      setBaseline(JSON.stringify(draft));
      setSavedNotice(t("reactionRules.saved"));
      onSaved(saved);
    } catch (err: unknown) {
      setError(extractApiErrorMessage(err) ?? t("reactionRules.errorGeneric"));
      const fromError = cycleFromError(err);
      if (fromError.cycle || fromError.cyclePath) {
        setCycle(fromError.cycle);
        setCyclePath(fromError.cyclePath);
      } else {
        // The server refused the save without structured details; ask the
        // validate endpoint once so a cycle/workspace hint still becomes
        // visible instead of a bare "Validation failed".
        const payload = buildCurrentPayload();
        if (payload) {
          try {
            const report = await reactionRulesApi.validate({
              ...payload,
              ...(rule ? { rule_id: rule.id } : {}),
            });
            applyReport(report);
          } catch {
            // Keep the original save error above.
          }
        }
      }
    } finally {
      setIsSaving(false);
    }
  }, [applyReport, buildCurrentPayload, draft, onSaved, rule, t]);

  const handleDelete = useCallback(async (): Promise<void> => {
    if (!rule) return;
    setConfirmDelete(false);
    setError(null);
    try {
      await reactionRulesApi.remove(rule.id);
      onDeleted(rule.id);
    } catch (err: unknown) {
      setError(extractApiErrorMessage(err) ?? t("reactionRules.errorGeneric"));
    }
  }, [onDeleted, rule, t]);

  const allowedActionTypes =
    draft.triggerKind === "transition"
      ? ALL_ACTION_TYPES.filter((type) => !COMPUTING_ACTIONS.includes(type))
      : ALL_ACTION_TYPES;

  const displayedCyclePath = cyclePath ?? (cycle && cycle.length > 0 ? formatCycle(cycle) : null);

  const itemTypeOptions = REACTION_ITEM_TYPES.includes(
    draft.item_type as (typeof REACTION_ITEM_TYPES)[number]
  )
    ? [...REACTION_ITEM_TYPES]
    : [draft.item_type, ...REACTION_ITEM_TYPES];

  const fieldNames = Object.keys(capabilities?.fields ?? {});
  const linkTypeKeys = Object.keys(capabilities?.link_types ?? {});
  const disabled = !canEdit || isSaving;

  return (
    <section className={styles.section} data-testid="reaction-rule-editor">
      <div className={styles.sectionHeader}>
        <h2 className={styles.heading}>
          {rule ? rule.name || rule.key : t("reactionRules.newRule")}
        </h2>
        {rule ? (
          <span className={styles.rowMeta}>
            <span className={styles.code}>{rule.key}</span>
          </span>
        ) : null}
      </div>

      <p className={styles.hint} data-testid="reaction-rule-visibility-hint">
        {t("reactionRules.visibilityHint")}
      </p>

      {rule?.error ? (
        <p role="alert" className={styles.error} data-testid="reaction-rule-stored-error">
          {t("reactionRules.storedError")}: {rule.error}
        </p>
      ) : null}
      {capsError ? (
        <p role="alert" className={styles.error} data-testid="reaction-rule-capabilities-error">
          {capsError}
        </p>
      ) : null}
      {error ? (
        <p role="alert" className={styles.error} data-testid="reaction-rule-error">
          {error}
        </p>
      ) : null}
      {savedNotice ? (
        <p role="status" className={styles.success} data-testid="reaction-rule-saved">
          {savedNotice}
        </p>
      ) : null}

      {validationErrors.length > 0 ? (
        <div role="alert" className={styles.banner} data-testid="reaction-rule-validation-errors">
          <p className={styles.fieldHeading}>{t("reactionRules.validationErrors")}</p>
          <ul className={styles.issueList}>
            {validationErrors.map((issue, index) => (
              <li
                key={`${issue.code}-${index}`}
                data-testid={`reaction-rule-validation-error-${index}`}
              >
                <span className={styles.code}>{issue.code}</span>: {issue.message}
              </li>
            ))}
          </ul>
        </div>
      ) : null}

      {displayedCyclePath ? (
        <p role="alert" className={styles.error} data-testid="reaction-rule-cycle-error">
          {t("reactionRules.cycleError")}: <span className={styles.code}>{displayedCyclePath}</span>
        </p>
      ) : null}

      {workspaceIssues.length > 0 ? (
        <div className={styles.banner} data-testid="reaction-rule-workspace-issues">
          <p className={styles.fieldHeading}>{t("reactionRules.workspaceIssues")}</p>
          <ul className={styles.issueList}>
            {workspaceIssues.map((issue, index) => (
              <li
                key={`${issue.workspace_id}-${issue.state}-${index}`}
                data-testid={`reaction-rule-workspace-issue-${index}`}
              >
                {t("reactionRules.workspaceIssueRow", {
                  workspace: issue.workspace_name,
                  state: issue.state,
                })}
              </li>
            ))}
          </ul>
        </div>
      ) : null}

      <div className={styles.fieldGrid}>
        <label className={styles.field}>
          <span className={styles.label}>{t("reactionRules.ruleKey")}</span>
          <input
            className="field-input"
            data-testid="reaction-rule-key"
            value={draft.key}
            onChange={(event) => updateDraft("key", event.target.value)}
            disabled={disabled}
            maxLength={100}
          />
        </label>
        <label className={styles.field}>
          <span className={styles.label}>{t("reactionRules.ruleName")}</span>
          <input
            className="field-input"
            data-testid="reaction-rule-name"
            value={draft.name}
            onChange={(event) => updateDraft("name", event.target.value)}
            disabled={disabled}
            maxLength={200}
          />
        </label>
        <label className={styles.field}>
          <span className={styles.label}>{t("reactionRules.itemType")}</span>
          <select
            className="field-select"
            data-testid="reaction-rule-item-type"
            value={draft.item_type}
            onChange={(event) => updateDraft("item_type", event.target.value)}
            disabled={disabled}
          >
            {itemTypeOptions.map((itemType) => (
              <option key={itemType} value={itemType}>
                {itemType}
              </option>
            ))}
          </select>
        </label>
        <label className={styles.field}>
          <span className={styles.label}>{t("reactionRules.order")}</span>
          <input
            className="field-input"
            type="number"
            data-testid="reaction-rule-order"
            value={draft.order}
            onChange={(event) => updateDraft("order", event.target.value)}
            disabled={disabled}
          />
        </label>
        <label className={styles.checkboxRow}>
          <input
            type="checkbox"
            data-testid="reaction-rule-active"
            checked={draft.active}
            onChange={(event) => updateDraft("active", event.target.checked)}
            disabled={disabled}
          />
          {t("reactionRules.active")}
        </label>
      </div>

      <div className={styles.subSection}>
        <h3 className={styles.subheading}>{t("reactionRules.trigger")}</h3>
        <div className={styles.fieldGrid}>
          <label className={styles.field}>
            <span className={styles.label}>{t("reactionRules.triggerKind")}</span>
            <select
              className="field-select"
              data-testid="reaction-rule-trigger-kind"
              value={draft.triggerKind}
              onChange={(event) => triggerKindChanged(event.target.value as TriggerKind)}
              disabled={disabled}
            >
              <option value="attributes_changed">{t("reactionRules.triggerAttributes")}</option>
              <option value="transition">{t("reactionRules.triggerTransition")}</option>
            </select>
          </label>
          {draft.triggerKind === "attributes_changed" ? (
            <label className={styles.field}>
              <span className={styles.label}>{t("reactionRules.triggerFields")}</span>
              <input
                className="field-input"
                data-testid="reaction-rule-trigger-fields"
                value={draft.triggerFields}
                onChange={(event) => updateDraft("triggerFields", event.target.value)}
                disabled={disabled}
              />
            </label>
          ) : (
            <>
              <label className={styles.field}>
                <span className={styles.label}>{t("reactionRules.triggerFrom")}</span>
                <input
                  className="field-input"
                  data-testid="reaction-rule-trigger-from"
                  value={draft.triggerFrom}
                  onChange={(event) => updateDraft("triggerFrom", event.target.value)}
                  disabled={disabled}
                />
              </label>
              <label className={styles.field}>
                <span className={styles.label}>{t("reactionRules.triggerTo")}</span>
                <input
                  className="field-input"
                  data-testid="reaction-rule-trigger-to"
                  value={draft.triggerTo}
                  onChange={(event) => updateDraft("triggerTo", event.target.value)}
                  disabled={disabled}
                />
              </label>
            </>
          )}
        </div>
      </div>

      <div className={styles.subSection}>
        <h3 className={styles.subheading}>{t("reactionRules.condition")}</h3>
        <RuleExpressionField
          inputId="reaction-rule-condition-expression"
          label={t("reactionRules.condition")}
          value={draft.condition}
          onChange={(next) => updateDraft("condition", next)}
          capabilities={capabilities}
          matrices={matrixNames}
          testIdPrefix="reaction-rule-condition"
          disabled={disabled}
        />
      </div>

      <div className={styles.subSection}>
        <div className={styles.sectionHeader}>
          <h3 className={styles.subheading}>{t("reactionRules.actions")}</h3>
          <button
            type="button"
            className="btn-secondary"
            data-testid="reaction-rule-action-add"
            onClick={addAction}
            disabled={disabled}
          >
            {t("reactionRules.addAction")}
          </button>
        </div>
        {draft.actions.length === 0 ? (
          <p className={styles.hint} data-testid="reaction-rule-actions-empty">
            {t("reactionRules.noActions")}
          </p>
        ) : null}
        {draft.actions.map((action, index) => {
          const isTextAction = TEXT_ACTION_TYPES.includes(action.type);
          return (
            <div
              key={index}
              className={styles.actionRow}
              data-testid={`reaction-rule-action-${index}`}
            >
              <div className={styles.actionFields}>
                <label className={styles.field}>
                  <span className={styles.label}>{t("reactionRules.actionType")}</span>
                  <select
                    className="field-select"
                    data-testid={`reaction-rule-action-type-${index}`}
                    value={action.type}
                    onChange={(event) =>
                      updateAction(index, { type: event.target.value as ReactionActionType })
                    }
                    disabled={disabled}
                  >
                    {allowedActionTypes.map((type) => (
                      <option key={type} value={type}>
                        {t(actionTypeLabelKey(type))}
                      </option>
                    ))}
                  </select>
                </label>

                {isTextAction ? (
                  <label className={`${styles.field} ${styles.fieldGrow}`}>
                    <span className={styles.label}>{t("reactionRules.actionText")}</span>
                    <input
                      className="field-input"
                      data-testid={`reaction-rule-action-text-${index}`}
                      value={action.text}
                      onChange={(event) => updateAction(index, { text: event.target.value })}
                      disabled={disabled}
                    />
                  </label>
                ) : null}

                {action.type === "set_value" ? (
                  <>
                    <label className={styles.field}>
                      <span className={styles.label}>{t("reactionRules.actionAttribute")}</span>
                      <select
                        className="field-select"
                        data-testid={`reaction-rule-action-attribute-${index}`}
                        value={action.attribute}
                        onChange={(event) => updateAction(index, { attribute: event.target.value })}
                        disabled={disabled}
                      >
                        <option value="">—</option>
                        {action.attribute && !fieldNames.includes(action.attribute) ? (
                          <option value={action.attribute}>{action.attribute}</option>
                        ) : null}
                        {fieldNames.map((name) => (
                          <option key={name} value={name}>
                            {name}
                          </option>
                        ))}
                      </select>
                    </label>
                    <div className={`${styles.field} ${styles.fieldGrow}`}>
                      <RuleExpressionField
                        inputId={`reaction-rule-action-expression-${index}`}
                        label={t("reactionRules.actionExpression")}
                        value={action.expression}
                        onChange={(next) => updateAction(index, { expression: next })}
                        capabilities={capabilities}
                        matrices={matrixNames}
                        testIdPrefix={`reaction-rule-action-expression-${index}`}
                        disabled={disabled}
                      />
                    </div>
                  </>
                ) : null}

                {action.type === "recompute_linked" ? (
                  <>
                    <label className={styles.field}>
                      <span className={styles.label}>{t("reactionRules.actionLinkType")}</span>
                      <select
                        className="field-select"
                        data-testid={`reaction-rule-action-link-type-${index}`}
                        value={action.link_type}
                        onChange={(event) => updateAction(index, { link_type: event.target.value })}
                        disabled={disabled}
                      >
                        <option value="">—</option>
                        {action.link_type && !linkTypeKeys.includes(action.link_type) ? (
                          <option value={action.link_type}>{action.link_type}</option>
                        ) : null}
                        {linkTypeKeys.map((key) => (
                          <option key={key} value={key}>
                            {key}
                          </option>
                        ))}
                      </select>
                    </label>
                    <label className={styles.field}>
                      <span className={styles.label}>{t("reactionRules.actionDirection")}</span>
                      <select
                        className="field-select"
                        data-testid={`reaction-rule-action-direction-${index}`}
                        value={action.direction}
                        onChange={(event) =>
                          updateAction(index, {
                            direction: event.target.value as ReactionDirection,
                          })
                        }
                        disabled={disabled}
                      >
                        <option value="outgoing">{t("reactionRules.directionOutgoing")}</option>
                        <option value="incoming">{t("reactionRules.directionIncoming")}</option>
                      </select>
                    </label>
                    <label className={styles.field}>
                      <span className={styles.label}>{t("reactionRules.actionItemType")}</span>
                      <select
                        className="field-select"
                        data-testid={`reaction-rule-action-item-type-${index}`}
                        value={action.item_type}
                        onChange={(event) => updateAction(index, { item_type: event.target.value })}
                        disabled={disabled}
                      >
                        {REACTION_ITEM_TYPES.map((itemType) => (
                          <option key={itemType} value={itemType}>
                            {itemType}
                          </option>
                        ))}
                        {!REACTION_ITEM_TYPES.includes(
                          action.item_type as (typeof REACTION_ITEM_TYPES)[number]
                        ) ? (
                          <option value={action.item_type}>{action.item_type}</option>
                        ) : null}
                      </select>
                    </label>
                  </>
                ) : null}
              </div>
              <button
                type="button"
                className="btn-secondary btn-sm"
                data-testid={`reaction-rule-action-remove-${index}`}
                onClick={() => removeAction(index)}
                disabled={disabled}
              >
                {t("reactionRules.removeAction")}
              </button>
            </div>
          );
        })}
      </div>

      <div className={styles.subSection}>
        <div className={styles.sectionHeader}>
          <h3 className={styles.subheading}>{t("reactionRules.matrices")}</h3>
          <button
            type="button"
            className="btn-secondary"
            data-testid="reaction-rule-matrix-add"
            onClick={addMatrix}
            disabled={disabled}
          >
            {t("reactionRules.addMatrix")}
          </button>
        </div>
        {draft.matrices.length === 0 ? (
          <p className={styles.hint} data-testid="reaction-rule-matrices-empty">
            {t("reactionRules.noMatrices")}
          </p>
        ) : null}
        <div className={styles.matrixList}>
          {draft.matrices.map((matrix, matrixIndex) => (
            <div
              key={matrixIndex}
              className={styles.matrixCard}
              data-testid={`reaction-rule-matrix-${matrixIndex}`}
            >
              <div className={styles.matrixToolbar}>
                <label className={styles.field}>
                  <span className={styles.label}>{t("reactionRules.matrixName")}</span>
                  <input
                    className={`field-input ${styles.matrixNameInput}`}
                    data-testid={`reaction-rule-matrix-name-${matrixIndex}`}
                    value={matrix.name}
                    onChange={(event) =>
                      updateMatrix(matrixIndex, (current) => ({
                        ...current,
                        name: event.target.value,
                      }))
                    }
                    disabled={disabled}
                  />
                </label>
                <div className={styles.actions}>
                  <button
                    type="button"
                    className="btn-secondary btn-sm"
                    data-testid={`reaction-rule-matrix-row-add-${matrixIndex}`}
                    onClick={() => addMatrixRow(matrixIndex)}
                    disabled={disabled}
                  >
                    {t("reactionRules.addMatrixRow")}
                  </button>
                  <button
                    type="button"
                    className="btn-secondary btn-sm"
                    data-testid={`reaction-rule-matrix-column-add-${matrixIndex}`}
                    onClick={() => addMatrixColumn(matrixIndex)}
                    disabled={disabled}
                  >
                    {t("reactionRules.addMatrixColumn")}
                  </button>
                  <button
                    type="button"
                    className="btn-danger btn-sm"
                    data-testid={`reaction-rule-matrix-remove-${matrixIndex}`}
                    onClick={() =>
                      updateDraft(
                        "matrices",
                        draft.matrices.filter((_entry, position) => position !== matrixIndex)
                      )
                    }
                    disabled={disabled}
                  >
                    {t("reactionRules.removeMatrix")}
                  </button>
                </div>
              </div>
              <div className={styles.matrixScroll}>
                <table
                  className={styles.matrixTable}
                  data-testid={`reaction-rule-matrix-table-${matrixIndex}`}
                >
                  <thead>
                    <tr>
                      <th scope="col">{t("reactionRules.matrixRow")}</th>
                      {matrix.columns.map((column, columnIndex) => (
                        <th key={columnIndex} scope="col">
                          <div className={styles.field}>
                            <input
                              aria-label={`${t("reactionRules.matrixColumn")} ${columnIndex + 1}`}
                              className={`field-input ${styles.matrixCellInput}`}
                              data-testid={`reaction-rule-matrix-col-name-${matrixIndex}-${columnIndex}`}
                              value={column}
                              onChange={(event) =>
                                renameMatrixColumn(matrixIndex, columnIndex, event.target.value)
                              }
                              disabled={disabled}
                            />
                            <button
                              type="button"
                              className="btn-ghost btn-sm"
                              data-testid={`reaction-rule-matrix-col-remove-${matrixIndex}-${columnIndex}`}
                              onClick={() => removeMatrixColumn(matrixIndex, columnIndex)}
                              disabled={disabled}
                            >
                              {t("reactionRules.removeMatrixColumn")}
                            </button>
                          </div>
                        </th>
                      ))}
                    </tr>
                  </thead>
                  <tbody>
                    {matrix.rows.map((row, rowIndex) => (
                      <tr key={rowIndex}>
                        <td>
                          <div className={styles.field}>
                            <input
                              aria-label={`${t("reactionRules.matrixRow")} ${rowIndex + 1}`}
                              className={`field-input ${styles.matrixCellInput}`}
                              data-testid={`reaction-rule-matrix-row-name-${matrixIndex}-${rowIndex}`}
                              value={row.name}
                              onChange={(event) =>
                                updateMatrix(matrixIndex, (current) => ({
                                  ...current,
                                  rows: current.rows.map((entry, position) =>
                                    position === rowIndex
                                      ? { ...entry, name: event.target.value }
                                      : entry
                                  ),
                                }))
                              }
                              disabled={disabled}
                            />
                            <button
                              type="button"
                              className="btn-ghost btn-sm"
                              data-testid={`reaction-rule-matrix-row-remove-${matrixIndex}-${rowIndex}`}
                              onClick={() =>
                                updateMatrix(matrixIndex, (current) => ({
                                  ...current,
                                  rows: current.rows.filter(
                                    (_entry, position) => position !== rowIndex
                                  ),
                                }))
                              }
                              disabled={disabled}
                            >
                              {t("reactionRules.removeMatrixRow")}
                            </button>
                          </div>
                        </td>
                        {matrix.columns.map((column, columnIndex) => (
                          <td key={columnIndex}>
                            <input
                              aria-label={`${row.name || rowIndex + 1} / ${column || columnIndex + 1}`}
                              className={`field-input ${styles.matrixCellInput}`}
                              data-testid={`reaction-rule-matrix-cell-${matrixIndex}-${rowIndex}-${columnIndex}`}
                              value={row.values[column] ?? ""}
                              onChange={(event) =>
                                updateMatrix(matrixIndex, (current) => ({
                                  ...current,
                                  rows: current.rows.map((entry, position) =>
                                    position === rowIndex
                                      ? {
                                          ...entry,
                                          values: {
                                            ...entry.values,
                                            [column]: event.target.value,
                                          },
                                        }
                                      : entry
                                  ),
                                }))
                              }
                              disabled={disabled}
                            />
                          </td>
                        ))}
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </div>
          ))}
        </div>
      </div>

      <div className={styles.actions}>
        <button
          type="button"
          className="btn-primary"
          data-testid="reaction-rule-save"
          onClick={() => void handleSave()}
          disabled={disabled || isChecking}
        >
          {isSaving ? t("reactionRules.saving") : t("reactionRules.save")}
        </button>
        <button
          type="button"
          className="btn-secondary"
          data-testid="reaction-rule-check"
          onClick={() => void handleCheck()}
          disabled={disabled || isChecking}
        >
          {isChecking ? t("reactionRules.checking") : t("reactionRules.check")}
        </button>
        {rule ? (
          <button
            type="button"
            className="btn-danger"
            data-testid="reaction-rule-delete"
            onClick={() => setConfirmDelete(true)}
            disabled={disabled}
          >
            {t("reactionRules.delete")}
          </button>
        ) : null}
        {!rule && onCancelNew ? (
          <button
            type="button"
            className="btn-secondary"
            data-testid="reaction-rule-cancel"
            onClick={onCancelNew}
            disabled={isSaving}
          >
            {t("reactionRules.cancel")}
          </button>
        ) : null}
      </div>

      {confirmDelete ? (
        <ConfirmDialog
          title={t("reactionRules.deleteConfirmTitle")}
          message={t("reactionRules.deleteConfirmMessage")}
          confirmLabel={t("reactionRules.deleteConfirmLabel")}
          cancelLabel={t("reactionRules.cancel")}
          onConfirm={() => void handleDelete()}
          onCancel={() => setConfirmDelete(false)}
          testId="reaction-rule-delete-confirm"
        />
      ) : null}
    </section>
  );
}
