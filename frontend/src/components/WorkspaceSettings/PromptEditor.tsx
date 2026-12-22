/**
 * ARCH-L1-001 ReactFrontend — prompt editor on the shared CodeMirror host
 * (#2263).
 *
 * Replaces the naked `<textarea>` in `AiPromptsSection`: the same `value` /
 * `onChange` contract, plus what the server already knows and the editor
 * previously ignored —
 *
 *  - **variable autocomplete**: typing offers only the variables the slot can
 *    actually fill (`data_variables ∪ config_variables`), with type and
 *    description from the variable catalog. The popup opens on `{`, on a bare
 *    word typed *without* a brace, and on Ctrl-Space anywhere — the original
 *    `{`-only trigger meant plain typing suggested nothing, which read as "no
 *    IntelliSense at all". It is rendered into `document.body` because the
 *    editor frame clips its own overflow, which cut the popup off;
 *  - **variable chips**: one keyboard-reachable button per allowed variable
 *    inserts `{name}` at the cursor — no name typing at all;
 *  - **live diagnostics**: local stage-1 rules answer on every keystroke
 *    (unknown/duplicate placeholders, foreign or unbalanced delimiters, empty
 *    body, size ceiling); the backend's deterministic stage-1 endpoint
 *    (#2264) adds the findings only it can know (e.g. the prompt-contract
 *    heuristic). The backend call is debounced by CodeMirror's linter and every
 *    superseded request is aborted, so typing never spams the endpoint.
 *
 * The editor never blocks saving: findings are advisory, exactly like the
 * server-side `unknown_placeholders` list that already existed.
 */

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import type { TFunction } from "i18next";
import { autocompletion } from "@codemirror/autocomplete";
import { linter, type Diagnostic } from "@codemirror/lint";
import { tooltips, type EditorView } from "@codemirror/view";

import { promptTemplatesApi } from "../../api/prompt-templates";
import type { PromptVariableState } from "../../api/prompt-variables";
import { CodeEditor } from "../shared/CodeEditor/CodeEditor";
import {
  LOCALLY_COVERED,
  localPromptIssues,
  MAX_PROMPT_LENGTH,
  placeholderFallbackNames,
  promptCompletionSource,
  remotePromptFindings,
  type PromptIssue,
  type RemotePromptFinding,
} from "./prompt-editor-support";
import styles from "./PromptEditor.module.css";

/** Stable empty default: a fresh `[]` per render would rebuild extensions. */
const EMPTY_VARIABLES: readonly PromptVariableState[] = [];

/** Nothing is locally covered while the local unknown-rule is suppressed. */
const NOTHING_LOCALLY_COVERED: ReadonlySet<string> = new Set<string>();

/**
 * Render the completion/lint tooltips into `document.body`.
 *
 * The editor frame (`CodeEditor.module.css .host`) sets `overflow: hidden` so
 * its rounded corners clip the scroller. CodeMirror appends a tooltip inside
 * `.cm-editor` by default, so that same rule cut the completion popup off at
 * the frame — the defect reported as "the popup is not visible". Re-parenting
 * to the body takes the popup out of the clipping context entirely.
 */
const TOOLTIP_HOST =
  typeof document === "undefined" ? tooltips() : tooltips({ parent: document.body });

export interface PromptEditorProps {
  /** Slot name — selects the validation contract on the server. */
  slotName: string;
  value: string;
  onChange: (next: string) => void;
  /** Workspace whose overrides/config variables apply; omit for tenant scope. */
  workspaceId?: string | null;
  /** The slot's fillable names (`data_variables ∪ config_variables`). */
  allowedVariables: readonly string[];
  /** Variable catalog, used only for the completion/chip descriptions. */
  variables?: readonly PromptVariableState[];
  /** Id of the element naming the editor. */
  ariaLabelledBy?: string;
  disabled?: boolean;
  placeholder?: string;
}

interface RemoteState {
  /** The document the findings belong to; prevents a stale summary. */
  content: string;
  findings: readonly RemotePromptFinding[];
}

export function PromptEditor({
  slotName,
  value,
  onChange,
  workspaceId,
  allowedVariables,
  variables = EMPTY_VARIABLES,
  ariaLabelledBy,
  disabled = false,
  placeholder,
}: PromptEditorProps): JSX.Element {
  const { t } = useTranslation();
  const viewRef = useRef<EditorView | null>(null);

  // The array identity changes on every render; its content is the input.
  const allowedKey = allowedVariables.join("\u0000");
  const declared = useMemo(
    () => (allowedKey ? Array.from(new Set(allowedKey.split("\u0000"))) : []),
    [allowedKey]
  );

  /**
   * A slot introduced at runtime (via MCP) declares no variables at all. The
   * editor would then have nothing to offer and would mark every placeholder in
   * the body as unknown — an empty, actively misleading surface. Fall back to
   * the names the body itself uses: they are the de-facto contract of that slot,
   * they keep the chips and the popup useful, and the backend stays the
   * authority (its `PROMPT_UNKNOWN_VAR` finding is passed through instead of
   * being dropped as a duplicate, see `remotePromptFindings`).
   */
  const usesFallback = declared.length === 0;
  const fallbackKey = useMemo(
    () => (usesFallback ? placeholderFallbackNames(value).join("\u0000") : ""),
    [usesFallback, value]
  );
  const allowed = useMemo(
    () => (usesFallback ? (fallbackKey ? fallbackKey.split("\u0000") : []) : declared),
    [usesFallback, fallbackKey, declared]
  );
  const allowedSet = useMemo(() => new Set(allowed), [allowed]);

  const allowedMeta = useMemo(
    () =>
      allowed.map((name) => {
        const known = variables.find((variable) => variable.name === name);
        return {
          name,
          varType: known?.var_type,
          description: known?.description,
        };
      }),
    [allowed, variables]
  );

  // Refs keep the long-lived linter/completion closures current without
  // rebuilding them on every keystroke.
  const allowedSetRef = useRef(allowedSet);
  allowedSetRef.current = allowedSet;
  const tRef = useRef(t);
  tRef.current = t;
  const locallyCoveredRef = useRef<ReadonlySet<string>>(LOCALLY_COVERED);
  locallyCoveredRef.current = usesFallback ? NOTHING_LOCALLY_COVERED : LOCALLY_COVERED;

  const [remote, setRemote] = useState<RemoteState | null>(null);
  /** Set once the server refuses (no admin role) — local lint still works. */
  const backendDisabledRef = useRef(false);
  const abortRef = useRef<AbortController | null>(null);
  /**
   * The backend pass only starts after the first real edit. Mounting the
   * settings surface renders one editor per slot (~8-32); validating every
   * unchanged body on mount would be exactly the request spam the issue asks
   * to avoid. Local rules still answer immediately, so nothing is hidden.
   */
  const interactedRef = useRef(false);

  useEffect(
    () => () => {
      // Cancel any in-flight validation on unmount.
      abortRef.current?.abort();
    },
    []
  );

  // A different slot/scope has a different contract: drop findings from the
  // previous one instead of showing them against the new body.
  useEffect(() => {
    setRemote(null);
    backendDisabledRef.current = false;
    abortRef.current?.abort();
    interactedRef.current = false;
  }, [slotName, workspaceId]);

  const runRemoteValidation = useCallback(
    async (content: string): Promise<readonly RemotePromptFinding[]> => {
      if (backendDisabledRef.current || !interactedRef.current) return [];
      abortRef.current?.abort();
      const controller = new AbortController();
      abortRef.current = controller;
      try {
        const result = await promptTemplatesApi.validateSlot(
          slotName,
          content,
          workspaceId ?? null,
          controller.signal
        );
        if (controller.signal.aborted) return [];
        const mapped = remotePromptFindings(result.findings, content, locallyCoveredRef.current);
        setRemote({ content, findings: mapped });
        return mapped;
      } catch (error) {
        if (controller.signal.aborted) return [];
        // A 403 (no admin role) or a transient failure means "no server lint",
        // never a user-facing error: the editor stays fully usable.
        backendDisabledRef.current = true;
        void error;
        return [];
      }
    },
    [slotName, workspaceId]
  );

  const completion = useMemo(() => promptCompletionSource(allowedMeta), [allowedMeta]);

  const localLint = useMemo(
    () =>
      linter(
        (view) =>
          localPromptIssues(view.state.doc.toString(), allowedSetRef.current).map((issue) =>
            localIssueToDiagnostic(issue, tRef.current, view.state.doc.length)
          ),
        // Immediate-ish: an unknown placeholder is visible while typing, long
        // before the (debounced) backend round-trip answers.
        { delay: 120 }
      ),
    []
  );

  const remoteLint = useMemo(
    () =>
      linter(
        async (view) => {
          const findings = await runRemoteValidation(view.state.doc.toString());
          const docLength = view.state.doc.length;
          return findings.map((finding): Diagnostic => {
            const { from, to } = clampRange(finding.from, finding.to, docLength);
            return {
              from,
              to,
              severity: finding.severity,
              message: finding.message,
              source: "prompt-server",
            };
          });
        },
        // Backend lint is a slower, advisory pass: debounce typing and let the
        // AbortController drop a superseded response.
        { delay: 700 }
      ),
    [runRemoteValidation]
  );

  const extensions = useMemo(
    () => [
      autocompletion({
        override: [completion],
        // Suggestions appear while typing (not only after an explicit
        // Ctrl-Space) and the popup survives a click on its own scrollbar.
        activateOnTyping: true,
        closeOnBlur: true,
        icons: true,
        // The names are unique; sorting them alphabetically keeps the list
        // position of a variable stable between keystrokes.
        compareCompletions: (a, b) => a.label.localeCompare(b.label),
      }),
      TOOLTIP_HOST,
      localLint,
      remoteLint,
    ],
    [completion, localLint, remoteLint]
  );

  const handleChange = useCallback(
    (next: string): void => {
      interactedRef.current = true;
      onChange(next);
    },
    [onChange]
  );

  const insertPlaceholder = useCallback(
    (name: string): void => {
      const token = `{${name}}`;
      const view = viewRef.current;
      if (!view) {
        onChange(`${value}${token}`);
        return;
      }
      const { from, to } = view.state.selection.main;
      view.dispatch({
        changes: { from, to, insert: token },
        selection: { anchor: from + token.length },
      });
      view.focus();
    },
    [onChange, value]
  );

  const localIssues = useMemo(() => localPromptIssues(value, allowedSet), [value, allowedSet]);
  const remoteFindings = useMemo(
    () => (remote && remote.content === value ? remote.findings : []),
    [remote, value]
  );

  const errorCount =
    localIssues.filter((issue) => issue.severity === "error").length +
    remoteFindings.filter((finding) => finding.severity === "error").length;
  const warningCount =
    localIssues.filter((issue) => issue.severity === "warning").length +
    remoteFindings.filter((finding) => finding.severity === "warning").length;

  const messages = useMemo(() => {
    const local = localIssues.map((issue) => localIssueMessage(issue, t));
    const server = remoteFindings.map((finding) => finding.message);
    return [...local, ...server];
  }, [localIssues, remoteFindings, t]);

  const hintId = `prompt-${slotName}-completion-hint`;
  /**
   * Memoised: `CodeEditor` reconfigures its attribute compartment on identity
   * change, so an inline object would dispatch a transaction every render.
   */
  const contentAttributes = useMemo(
    () => ({
      "aria-keyshortcuts": "Control+Space",
      "aria-describedby": hintId,
    }),
    [hintId]
  );

  return (
    <div className={styles.wrapper}>
      {allowedMeta.length > 0 ? (
        <div
          className={styles.chips}
          role="group"
          aria-label={t("settings.promptEditor.variablesLabel")}
          data-testid={`prompt-${slotName}-variables`}
        >
          {allowedMeta.map((variable) => (
            <button
              key={variable.name}
              type="button"
              className="btn-ghost"
              data-testid={`prompt-${slotName}-var-${variable.name}`}
              disabled={disabled}
              title={variable.description}
              aria-label={t("settings.promptEditor.insertVariable", {
                name: variable.name,
              })}
              onClick={() => insertPlaceholder(variable.name)}
            >
              {`{${variable.name}}`}
            </button>
          ))}
        </div>
      ) : (
        // Never an empty, unexplained surface: a slot that declares no
        // variables and whose body uses none says so.
        <p className={styles.hint} data-testid={`prompt-${slotName}-variables-empty`}>
          {t("settings.promptEditor.noVariables")}
        </p>
      )}

      <CodeEditor
        id={`prompt-${slotName}`}
        value={value}
        onChange={handleChange}
        onViewReady={(view) => {
          viewRef.current = view;
        }}
        ariaLabelledBy={ariaLabelledBy}
        testId={`prompt-${slotName}-input`}
        disabled={disabled}
        placeholder={placeholder}
        extensions={extensions}
        contentAttributes={contentAttributes}
      />

      {/* The description the editor's `aria-describedby` points at: how to get
          the variable popup, for authors who never guess at a key binding. */}
      <p className={styles.hint} id={hintId} data-testid={hintId}>
        {usesFallback && allowedMeta.length > 0
          ? t("settings.promptEditor.completionHintFallback")
          : t("settings.promptEditor.completionHint")}
      </p>

      {errorCount + warningCount > 0 ? (
        <div
          className={styles.lint}
          role="status"
          aria-live="polite"
          data-testid={`prompt-${slotName}-lint`}
        >
          <p className={styles.lintSummary}>
            {t("settings.promptEditor.lintSummary", {
              errors: errorCount,
              warnings: warningCount,
            })}
          </p>
          <ul className={styles.lintList}>
            {messages.map((message, index) => (
              <li key={`${index}-${message}`} className={styles.lintItem}>
                {message}
              </li>
            ))}
          </ul>
        </div>
      ) : null}
    </div>
  );
}

/** Clamp a diagnostic range into the document (empty ranges are allowed). */
function clampRange(from: number, to: number, docLength: number): { from: number; to: number } {
  const safeFrom = Math.min(Math.max(from, 0), docLength);
  const safeTo = Math.min(Math.max(to, safeFrom), docLength);
  return { from: safeFrom, to: safeTo };
}

function localIssueToDiagnostic(issue: PromptIssue, t: TFunction, docLength: number): Diagnostic {
  const { from, to } = clampRange(issue.from, issue.to, docLength);
  return {
    from,
    to,
    severity: issue.severity,
    message: localIssueMessage(issue, t),
    source: "prompt-editor",
  };
}

/**
 * Render a placeholder the way the author writes it. The braces have to be
 * part of the *value*: i18next does not interpolate `{{{name}}}` (its scanner
 * sees `{{` + `{`), so the message used to print the raw key text.
 */
function bracedName(variable: string | undefined): string {
  return `{${variable ?? ""}}`;
}

function localIssueMessage(issue: PromptIssue, t: TFunction): string {
  switch (issue.code) {
    case "empty":
      return t("settings.promptEditor.lint.empty");
    case "tooLong":
      return t("settings.promptEditor.lint.tooLong", { max: MAX_PROMPT_LENGTH });
    case "unknown":
      return t("settings.promptEditor.lint.unknown", {
        name: bracedName(issue.variable),
      });
    case "duplicate":
      return t("settings.promptEditor.lint.duplicate", {
        name: bracedName(issue.variable),
      });
    case "unbalanced":
    default:
      return t("settings.promptEditor.lint.unbalanced");
  }
}

PromptEditor.displayName = "PromptEditor";
