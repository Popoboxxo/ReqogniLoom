/**
 * ARCH-L1-001 ReactFrontend — central prompt variable management (spec §5).
 *
 * leaf_id: COMP-RF-001 (WorkspaceSettings — admin configuration)
 * req_id:  REQ-L2-PT-001
 *
 * The one place where a variable's value is edited, deliberately separate
 * from the per-slot tables in `AiPromptsSection`: a variable is shared by
 * every prompt that references it, so editing it inside one prompt's editor
 * would misrepresent the blast radius of the change.
 *
 * Issue #1968: the scope is fixed by the mounting surface — workspace
 * settings passes "workspace" (a workspace override), the system settings
 * prompt tab passes "global" (the tenant-wide default). There is no in-component
 * switcher, so the two surfaces can no longer write into each other's scope.
 * `kind: "data"` rows render read-only with a "code-bound" note.
 *
 * All styles are hoisted module constants (no inline style-object literals) —
 * the `ui-ratchet` test asserts the project-wide count with strict equality.
 */

import type { CSSProperties } from "react";
import { useCallback, useEffect, useState } from "react";
import { useTranslation } from "react-i18next";

import {
  promptVariablesApi,
  type PromptVariableState,
  type PromptVariableType,
} from "../../api/prompt-variables";
import { classifyUserError, toUserErrorMessage } from "../../utils/userErrorMessage";
import { useReportDirty } from "../../hooks/use-report-dirty";

export interface PromptVariablesSectionProps {
  /** Workspace whose overrides are edited when the scope is "workspace". */
  workspaceId?: string;
  /** The one scope this surface owns (issue #1968). */
  scope?: EditScope;
  /** False when the caller already knows the user may not write here. */
  canEdit?: boolean;
  /** Issue #2234: staged-draft signal for the host's unsaved-changes guard. */
  onDirtyChange?: (dirty: boolean) => void;
}

/** Which scope this mounted surface edits. */
type EditScope = "workspace" | "global";

const VARIABLE_TYPES: readonly PromptVariableType[] = ["str", "int", "bool", "json"] as const;

const sectionStyle: CSSProperties = {
  background: "var(--color-surface)",
  border: "1px solid var(--color-border)",
  borderRadius: "var(--radius-lg)",
  padding: "var(--space-5)",
  marginBottom: "var(--space-5)",
  boxShadow: "var(--shadow-card)",
};

const headingStyle: CSSProperties = {
  fontSize: "var(--font-size-lg)",
  fontWeight: 600,
  color: "var(--color-text)",
  margin: "0 0 var(--space-4) 0",
};

const hintStyle: CSSProperties = {
  fontSize: "var(--font-size-sm)",
  color: "var(--color-text-muted)",
  marginBottom: "var(--space-4)",
};

const rowStyle: CSSProperties = {
  display: "flex",
  alignItems: "flex-start",
  gap: "var(--space-3)",
  flexWrap: "wrap",
  padding: "var(--space-2) 0",
  borderTop: "1px solid var(--color-border)",
};

const nameStyle: CSSProperties = {
  fontFamily: "var(--font-mono, monospace)",
  fontSize: "var(--font-size-sm)",
  color: "var(--color-text)",
  minWidth: "14rem",
};

const descriptionStyle: CSSProperties = {
  flex: 1,
  minWidth: "16rem",
  fontSize: "var(--font-size-sm)",
  color: "var(--color-text-muted)",
};

const inputStyle: CSSProperties = {
  width: "10rem",
  padding: "var(--space-1) var(--space-2)",
  background: "var(--color-surface-raised)",
  border: "1px solid var(--color-border)",
  borderRadius: "var(--radius-md)",
  color: "var(--color-text)",
  fontSize: "var(--font-size-sm)",
};

const selectStyle: CSSProperties = {
  padding: "var(--space-2) var(--space-3)",
  background: "var(--color-surface-raised)",
  border: "1px solid var(--color-border)",
  borderRadius: "var(--radius-md)",
  color: "var(--color-text)",
  fontSize: "var(--font-size-sm)",
};

const badgeStyle: CSSProperties = {
  display: "inline-block",
  padding: "0 var(--space-2)",
  borderRadius: "var(--radius-sm, 4px)",
  border: "1px solid var(--color-border)",
  fontSize: "var(--font-size-xs, 0.75rem)",
  color: "var(--color-text-muted)",
  fontWeight: 500,
};

const errorStyle: CSSProperties = {
  color: "var(--color-danger)",
  marginBottom: "var(--space-3)",
};

const createRowStyle: CSSProperties = {
  display: "flex",
  alignItems: "flex-end",
  gap: "var(--space-2)",
  flexWrap: "wrap",
  marginTop: "var(--space-4)",
  paddingTop: "var(--space-3)",
  borderTop: "1px solid var(--color-border)",
};

const labelStyle: CSSProperties = {
  display: "block",
  marginBottom: "var(--space-1)",
  fontWeight: 600,
  color: "var(--color-text)",
  fontSize: "var(--font-size-sm)",
};

/** The value shown for a variable at the scope currently being edited. */
function valueForScope(variable: PromptVariableState, scope: EditScope): unknown {
  if (scope === "workspace") return variable.effective_value;
  return variable.global_value ?? variable.factory_default;
}

/** Where the shown value comes from, at the scope being edited. */
function originForScope(variable: PromptVariableState, scope: EditScope): string {
  if (scope === "workspace") return variable.effective_scope;
  return variable.global_value === null ? "factory" : "global";
}

/**
 * Turn the raw input text back into the variable's declared type.
 *
 * Throws for a `json` value that doesn't parse — silently falling back to
 * the raw string would let the backend store text where a structured value
 * was intended, with no indication anything went wrong. `bool` values are
 * sourced from a bounded `<select>` (see the "true"/"false" options below),
 * so `raw === "true"` can never mis-parse an unrecognised string to `false`.
 */
function parseValue(raw: string, varType: PromptVariableType): unknown {
  if (varType === "int") return Number.parseInt(raw, 10);
  if (varType === "bool") return raw === "true";
  if (varType === "json") {
    try {
      return JSON.parse(raw);
    } catch {
      throw new Error(`Invalid JSON: ${raw}`);
    }
  }
  return raw;
}

/** Render a value into the text an input field shows. */
function displayValue(value: unknown): string {
  if (value === null || value === undefined) return "";
  if (typeof value === "string") return value;
  return JSON.stringify(value);
}

/** Options for the true/false select used for `var_type: "bool"` values. */
interface BoolValueSelectProps {
  testId: string;
  value: string;
  disabled: boolean;
  onChange: (raw: string) => void;
  trueLabel: string;
  falseLabel: string;
  id?: string;
}

/**
 * Bounded control for boolean variable values. A free-text field would
 * accept anything ("True", "1", "yes", ...) and `parseValue` would silently
 * coerce every unrecognised string to `false` — a `<select>` with exactly
 * two options makes that class of mistake structurally impossible.
 */
function BoolValueSelect({
  testId,
  value,
  disabled,
  onChange,
  trueLabel,
  falseLabel,
  id,
}: BoolValueSelectProps): JSX.Element {
  return (
    <select
      id={id}
      data-testid={testId}
      value={value === "true" ? "true" : "false"}
      disabled={disabled}
      onChange={(e) => onChange(e.target.value)}
      style={selectStyle}
    >
      <option value="true">{trueLabel}</option>
      <option value="false">{falseLabel}</option>
    </select>
  );
}

export function PromptVariablesSection({
  workspaceId,
  scope = "workspace",
  canEdit = true,
  onDirtyChange,
}: PromptVariablesSectionProps): JSX.Element {
  const { t } = useTranslation();
  const [variables, setVariables] = useState<PromptVariableState[]>([]);
  // Only variables the admin actually edited appear here — an absent entry
  // means "show whatever the server last reported".
  const [drafts, setDrafts] = useState<Record<string, string>>({});
  const [isLoading, setIsLoading] = useState(true);
  const [busyName, setBusyName] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [newName, setNewName] = useState("");
  const [newType, setNewType] = useState<PromptVariableType>("str");
  const [newDescription, setNewDescription] = useState("");
  const [newValue, setNewValue] = useState("");
  // Issue #1968: latch an RBAC denial so every control can be disabled with
  // one clear message instead of failing on each individual save.
  const [accessDenied, setAccessDenied] = useState(false);
  const readOnly = !canEdit || accessDenied;

  // Issue #2234: saved-on-click drafts (and a half-filled "new variable"
  // form) are lost on a tab switch/route change; report them to the guard.
  useReportDirty(
    !readOnly && (Object.keys(drafts).length > 0 || newName.trim() !== "" || newValue !== ""),
    onDirtyChange
  );

  /**
   * Refetch the catalog.
   *
   * `dropDraft` names the one variable whose local draft is discarded with the
   * reload (the variable that was just written). Every other unsaved draft
   * survives: a global-scope save has to refetch for the accurate combined
   * state, and clearing the whole draft map would silently throw away the
   * admin's edits to every other variable (H-118).
   */
  const load = useCallback(
    async (dropDraft?: string): Promise<void> => {
      setError(null);
      try {
        const data = await promptVariablesApi.list(workspaceId);
        setVariables(data.variables);
        setDrafts((prev) => {
          if (dropDraft === undefined) return prev;
          const next = { ...prev };
          delete next[dropDraft];
          return next;
        });
      } catch (err) {
        if (classifyUserError(err) === "unauthorized") setAccessDenied(true);
        setError(toUserErrorMessage(err, t));
      } finally {
        setIsLoading(false);
      }
    },
    [workspaceId]
  );

  useEffect(() => {
    // A different workspace resolves different values, so drafts of the
    // previous one no longer apply. Drafts are kept across the reload after a
    // save (see load's `dropDraft`).
    setDrafts({});
    void load();
  }, [load]);

  /** Fail closed: a workspace-scope mount must never fall back to a global write. */
  const targetScopeId = (): string | null => {
    if (scope === "global") return null;
    if (!workspaceId) {
      throw new Error("A workspaceId is required for workspace-scope prompt writes");
    }
    return workspaceId;
  };

  /** Replace one variable in local state with the server's post-write truth. */
  const applyUpdated = (updated: PromptVariableState): void => {
    setVariables((prev) => {
      const exists = prev.some((v) => v.name === updated.name);
      return exists
        ? prev.map((v) => (v.name === updated.name ? updated : v))
        : [...prev, updated].sort((a, b) => a.name.localeCompare(b.name));
    });
    setDrafts((prev) => {
      const next = { ...prev };
      delete next[updated.name];
      return next;
    });
  };

  /**
   * Apply a mutation's result to local state. Writing at "workspace" scope
   * always passes an explicit `workspace_id`, so the backend resolves and
   * returns the *full* state (global + workspace) and `applyUpdated` can
   * merge it in directly. Writing at "global" scope omits `workspace_id`,
   * and the backend's state resolver skips workspace-row lookup entirely in
   * that case — its response reports `has_workspace_override: false` even
   * when a workspace override still exists. Trusting that partial response
   * would silently blank out the override in the UI, so a global-scope
   * write instead triggers a full refetch (`load`, which always includes
   * `workspaceId`) to recover the accurate combined state. Only the written
   * variable's draft is dropped by that reload; drafts for other variables
   * are unsaved edits and stay.
   */
  const applyMutationResult = async (updated: PromptVariableState): Promise<void> => {
    if (scope === "global") {
      await load(updated.name);
      return;
    }
    applyUpdated(updated);
  };

  const handleSave = async (variable: PromptVariableState): Promise<void> => {
    if (readOnly) return;
    setBusyName(variable.name);
    setError(null);
    try {
      const raw = drafts[variable.name] ?? displayValue(valueForScope(variable, scope));
      let parsed: unknown;
      try {
        parsed = parseValue(raw, variable.var_type);
      } catch (parseErr) {
        setError(toUserErrorMessage(parseErr, t));
        return;
      }
      const updated = await promptVariablesApi.save(variable.name, parsed, targetScopeId());
      await applyMutationResult(updated);
    } catch (err) {
      if (classifyUserError(err) === "unauthorized") setAccessDenied(true);
      setError(toUserErrorMessage(err, t));
    } finally {
      setBusyName(null);
    }
  };

  const handleReset = async (variable: PromptVariableState): Promise<void> => {
    if (readOnly) return;
    setBusyName(variable.name);
    setError(null);
    try {
      const updated = await promptVariablesApi.clear(variable.name, targetScopeId());
      await applyMutationResult(updated);
    } catch (err) {
      if (classifyUserError(err) === "unauthorized") setAccessDenied(true);
      setError(toUserErrorMessage(err, t));
    } finally {
      setBusyName(null);
    }
  };

  const handleCreate = async (): Promise<void> => {
    const name = newName.trim();
    if (!name || readOnly) return;
    setBusyName(name);
    setError(null);
    try {
      let parsed: unknown;
      try {
        parsed = parseValue(newValue, newType);
      } catch (parseErr) {
        setError(toUserErrorMessage(parseErr, t));
        return;
      }
      const updated = await promptVariablesApi.save(name, parsed, targetScopeId(), {
        varType: newType,
        description: newDescription,
      });
      await applyMutationResult(updated);
      setNewName("");
      setNewDescription("");
      setNewValue("");
    } catch (err) {
      if (classifyUserError(err) === "unauthorized") setAccessDenied(true);
      setError(toUserErrorMessage(err, t));
    } finally {
      setBusyName(null);
    }
  };

  const originLabel = (origin: string): string => {
    if (origin === "workspace") {
      return t("settings.promptVariables.origin.workspace", "Workspace-Override");
    }
    if (origin === "global") {
      return t("settings.promptVariables.origin.global", "Globaler Standard");
    }
    return t("settings.promptVariables.origin.factory", "Werkseinstellung");
  };

  if (isLoading) {
    return (
      <section style={sectionStyle} data-testid="prompt-variables-section">
        <h2 style={headingStyle}>{t("settings.promptVariables.title", "Prompt-Variablen")}</h2>
        <p>{t("loading", "Loading...")}</p>
      </section>
    );
  }

  return (
    <section style={sectionStyle} data-testid="prompt-variables-section">
      <h2 style={headingStyle}>{t("settings.promptVariables.title", "Prompt-Variablen")}</h2>
      <p style={hintStyle}>
        {t(
          "settings.promptVariables.description",
          "Zentral verwaltete Werte, die in Prompt-Texten als {name} referenziert werden. 'code-gebunden' bedeutet: der Wert wird vom System aus echten Artefaktdaten berechnet."
        )}
      </p>

      {/* Issue #1968: no scope switcher — the mounting surface owns the scope. */}
      <p style={hintStyle} data-testid="prompt-variables-scope-note">
        {scope === "workspace"
          ? t("settings.promptTemplates.scopeWorkspaceNote")
          : t("settings.promptTemplates.scopeGlobalNote")}
      </p>

      {readOnly && (
        <p role="alert" data-testid="prompt-variables-readonly" style={errorStyle}>
          {t("settings.promptVariables.readOnly")}
        </p>
      )}

      {error && (
        <p role="alert" data-testid="prompt-variables-error" style={errorStyle}>
          {error}
        </p>
      )}

      {variables.map((variable) => {
        const isBusy = busyName === variable.name;
        const origin = originForScope(variable, scope);
        const value = drafts[variable.name] ?? displayValue(valueForScope(variable, scope));
        return (
          <div
            key={variable.name}
            style={rowStyle}
            data-testid={`prompt-variable-row-${variable.name}`}
          >
            <label htmlFor={`prompt-variable-${variable.name}-input`} style={nameStyle}>
              {`{${variable.name}}`}
            </label>
            <span style={descriptionStyle}>{variable.description}</span>
            {variable.is_editable ? (
              <>
                {variable.var_type === "bool" ? (
                  <BoolValueSelect
                    id={`prompt-variable-${variable.name}-input`}
                    testId={`prompt-variable-${variable.name}-input`}
                    value={value}
                    disabled={isBusy || readOnly}
                    onChange={(raw) => setDrafts((prev) => ({ ...prev, [variable.name]: raw }))}
                    trueLabel={t("settings.promptVariables.boolTrue", "Wahr")}
                    falseLabel={t("settings.promptVariables.boolFalse", "Falsch")}
                  />
                ) : (
                  <input
                    id={`prompt-variable-${variable.name}-input`}
                    data-testid={`prompt-variable-${variable.name}-input`}
                    value={value}
                    disabled={isBusy || readOnly}
                    onChange={(e) =>
                      setDrafts((prev) => ({ ...prev, [variable.name]: e.target.value }))
                    }
                    style={inputStyle}
                  />
                )}
                <button
                  type="button"
                  data-testid={`prompt-variable-${variable.name}-save`}
                  onClick={() => void handleSave(variable)}
                  disabled={isBusy || readOnly}
                  className="btn-primary"
                >
                  {t("actions.save")}
                </button>
                <button
                  type="button"
                  data-testid={`prompt-variable-${variable.name}-reset`}
                  onClick={() => void handleReset(variable)}
                  disabled={isBusy || readOnly || origin !== scope}
                  className="btn-secondary"
                >
                  {scope === "workspace"
                    ? t("settings.promptTemplates.resetToGlobal")
                    : t("settings.promptTemplates.reset")}
                </button>
                <span style={badgeStyle} data-testid={`prompt-variable-${variable.name}-origin`}>
                  {originLabel(origin)}
                </span>
              </>
            ) : (
              <span style={badgeStyle} data-testid={`prompt-variable-${variable.name}-origin`}>
                {t("settings.promptVariables.kindData", "code-gebunden")}
              </span>
            )}
          </div>
        );
      })}

      <div style={createRowStyle}>
        <label style={labelStyle} htmlFor="prompt-variable-new-name">
          {t("settings.promptVariables.newName", "Neue Variable")}
          <input
            id="prompt-variable-new-name"
            data-testid="prompt-variable-new-name"
            value={newName}
            disabled={readOnly}
            onChange={(e) => setNewName(e.target.value)}
            style={inputStyle}
          />
        </label>
        <label style={labelStyle} htmlFor="prompt-variable-new-type">
          {t("settings.promptVariables.columnType", "Typ")}
          <select
            id="prompt-variable-new-type"
            data-testid="prompt-variable-new-type"
            value={newType}
            disabled={readOnly}
            onChange={(e) => setNewType(e.target.value as PromptVariableType)}
            style={selectStyle}
          >
            {VARIABLE_TYPES.map((option) => (
              <option key={option} value={option}>
                {option}
              </option>
            ))}
          </select>
        </label>
        <label style={labelStyle} htmlFor="prompt-variable-new-description">
          {t("settings.promptVariables.columnDescription", "Beschreibung")}
          <input
            id="prompt-variable-new-description"
            data-testid="prompt-variable-new-description"
            value={newDescription}
            disabled={readOnly}
            onChange={(e) => setNewDescription(e.target.value)}
            style={inputStyle}
          />
        </label>
        <label style={labelStyle} htmlFor="prompt-variable-new-value">
          {t("settings.promptVariables.columnValue", "Effektiver Wert")}
          {newType === "bool" ? (
            <BoolValueSelect
              id="prompt-variable-new-value"
              testId="prompt-variable-new-value"
              value={newValue}
              disabled={busyName !== null || readOnly}
              onChange={setNewValue}
              trueLabel={t("settings.promptVariables.boolTrue", "Wahr")}
              falseLabel={t("settings.promptVariables.boolFalse", "Falsch")}
            />
          ) : (
            <input
              id="prompt-variable-new-value"
              data-testid="prompt-variable-new-value"
              value={newValue}
              disabled={readOnly}
              onChange={(e) => setNewValue(e.target.value)}
              style={inputStyle}
            />
          )}
        </label>
        <button
          type="button"
          data-testid="prompt-variable-new-save"
          onClick={() => void handleCreate()}
          disabled={busyName !== null || readOnly}
          className="btn-primary"
        >
          {t("actions.create")}
        </button>
      </div>
    </section>
  );
}
