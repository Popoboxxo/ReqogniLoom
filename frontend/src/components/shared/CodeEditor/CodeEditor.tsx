/**
 * ARCH-L1-001 ReactFrontend — the one CodeMirror 6 host (#2263, #2267).
 *
 * `MarkdownField` (documents, work items, ADRs, artifact forms) and the prompt
 * editor both render **this** component. It owns the only `EditorView` in the
 * app, so history, search, line wrapping, read-only handling and the
 * accessible-name bridge are implemented once instead of per surface.
 *
 * Controlled contract
 * -------------------
 * `value` / `onChange` behave like a controlled input: the parent owns the
 * string, the editor is a view of it. Two guards keep that from fighting the
 * cursor:
 *
 *  - a transaction the user typed is emitted through `onChange` and recorded as
 *    one of "our" values; the sync effect ignores a parent value it produced
 *    itself (even a lagging one from an earlier keystroke) — no revert, no lost
 *    selection;
 *  - a genuinely external change (reset, programmatic replace) is applied as a
 *    replacement transaction with the selection clamped into the new document,
 *    annotated so it is not echoed back as a user edit.
 *
 * Accessibility
 * -------------
 * CodeMirror renders a `contenteditable`, which `<label htmlFor>` cannot label
 * (it is not a labelable element). The editor therefore carries an explicit
 * `role="textbox"` + `aria-multiline`, and its name comes from `ariaLabel` or
 * `ariaLabelledBy`. When a caller passed an `id` for a `<label htmlFor={id}>`
 * (the historical contract of `MarkdownPreview`), `resolveLabelledBy` finds
 * that label and points `aria-labelledby` at it, so existing callers keep their
 * accessible name without changing a line. Tab moves focus in and out; no
 * `indentWithTab` (WCAG 2.1.2, no keyboard trap).
 */

import { useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { Annotation, Compartment, EditorState, Prec, type Extension } from "@codemirror/state";
import {
  EditorView,
  keymap,
  placeholder as cmPlaceholder,
} from "@codemirror/view";
import { defaultKeymap, history, historyKeymap } from "@codemirror/commands";
import { search, searchKeymap } from "@codemirror/search";

import { codeEditorTheme } from "./code-editor-theme";
import styles from "./CodeEditor.module.css";

/**
 * `defaultKeymap` covers the standard editing bindings, but Tab is deliberately
 * NOT bound to indentation: `indentWithTab` would trap keyboard users in the
 * editor (WCAG 2.1.2). Tab therefore moves focus in and out, as it should.
 */

/** Marks a transaction the editor applied on behalf of an external value. */
const externalSync = Annotation.define<boolean>();

export interface CodeEditorProps {
  /** Current document. The parent owns it. */
  value: string;
  onChange: (next: string) => void;
  /**
   * Id of the editor host. When no `ariaLabelledBy` is supplied, a sibling
   * `<label htmlFor={id}>` is located and used as the accessible name.
   */
  id?: string;
  /** Explicit accessible name (used when there is no visible label). */
  ariaLabel?: string;
  /** Id of the element that names the editor (preferred over `ariaLabel`). */
  ariaLabelledBy?: string;
  /** Id(s) of help/error text. */
  ariaDescribedBy?: string;
  /** `data-testid` placed on the contenteditable (e2e/unit selectors). */
  testId?: string;
  placeholder?: string;
  disabled?: boolean;
  readOnly?: boolean;
  /** Extra CM6 extensions (language, completion, lint, …). */
  extensions?: Extension[];
  /** Extra attributes merged onto the contenteditable (aria-* wiring). */
  contentAttributes?: Record<string, string | undefined>;
  /** Class applied to the host element (sizing belongs to the caller). */
  className?: string;
  /** Wrap long lines. On by default — prose must never scroll horizontally. */
  lineWrapping?: boolean;
  autoFocus?: boolean;
  /** Receives the live view (toolbar/selection commands need it). */
  onViewReady?: (view: EditorView | null) => void;
}

/**
 * Point `aria-labelledby` at an existing `<label htmlFor={id}>`.
 *
 * A `contenteditable` is not a labelable element, so the historical
 * `htmlFor` contract silently loses the name when the control changes type.
 * This bridge keeps it: the label is the one the caller already renders, and
 * pointing at it (rather than copying its text) means a language switch updates
 * the accessible name for free.
 */
function resolveLabelledBy(id: string | undefined, explicit?: string): string | undefined {
  if (explicit) return explicit;
  if (!id || typeof document === "undefined") return undefined;
  const escaped = id.replace(/["\\]/g, "\\$&");
  const label = document.querySelector<HTMLLabelElement>(`label[for="${escaped}"]`);
  if (!label) return undefined;
  if (!label.id) label.id = `${id}-label`;
  return label.id;
}

function buildContentAttributes(
  props: Pick<
    CodeEditorProps,
    | "ariaLabel"
    | "ariaDescribedBy"
    | "testId"
    | "disabled"
    | "readOnly"
    | "contentAttributes"
  >,
  labelledBy: string | undefined
): Record<string, string> {
  const merged: Record<string, string | undefined> = {
    role: "textbox",
    "aria-multiline": "true",
    "aria-label": props.ariaLabel,
    "aria-labelledby": labelledBy,
    "aria-describedby": props.ariaDescribedBy,
    "aria-disabled": props.disabled ? "true" : undefined,
    "aria-readonly": props.readOnly ? "true" : undefined,
    "data-testid": props.testId,
    ...props.contentAttributes,
  };
  const out: Record<string, string> = {};
  Object.entries(merged).forEach(([key, value]) => {
    if (typeof value === "string" && value.length > 0) out[key] = value;
  });
  return out;
}

export function CodeEditor(props: CodeEditorProps): JSX.Element {
  const {
    value,
    onChange,
    id,
    ariaLabel,
    ariaLabelledBy,
    ariaDescribedBy,
    testId,
    placeholder,
    disabled = false,
    readOnly = false,
    extensions,
    contentAttributes,
    className,
    lineWrapping = true,
    autoFocus = false,
    onViewReady,
  } = props;

  const hostRef = useRef<HTMLDivElement | null>(null);
  const viewRef = useRef<EditorView | null>(null);
  /** Latest `onChange`, so the update listener never closes over a stale one. */
  const onChangeRef = useRef(onChange);
  onChangeRef.current = onChange;
  /**
   * Every value this editor emitted since the parent last caught up. A parent
   * that is mid-render (or a test that types faster than React commits) can
   * hand back an *older* value than the current document; those are echoes of
   * our own edits, not external changes, and must never roll the document back.
   */
  const emittedValuesRef = useRef<Set<string>>(new Set());

  const [resolvedLabelledBy, setResolvedLabelledBy] = useState<string | undefined>(
    ariaLabelledBy
  );

  const contentAttrs = useMemo(
    () =>
      buildContentAttributes(
        { ariaLabel, ariaDescribedBy, testId, disabled, readOnly, contentAttributes },
        resolvedLabelledBy
      ),
    [
      ariaLabel,
      ariaDescribedBy,
      testId,
      disabled,
      readOnly,
      contentAttributes,
      resolvedLabelledBy,
    ]
  );

  const compartments = useRef({
    attributes: new Compartment(),
    editable: new Compartment(),
    extensions: new Compartment(),
  });
  const contentAttrsRef = useRef<string>("");
  const editableRef = useRef<boolean | null>(null);
  const extensionsRef = useRef<Extension[] | undefined>(undefined);

  // Resolve the visible `<label htmlFor>` once the DOM around us exists.
  useEffect(() => {
    const next = resolveLabelledBy(id, ariaLabelledBy);
    setResolvedLabelledBy(next);
  }, [id, ariaLabelledBy]);

  // Create the view exactly once per mount.
  useLayoutEffect(() => {
    const host = hostRef.current;
    if (!host) return;

    const attributes = buildContentAttributes(
      { ariaLabel, ariaDescribedBy, testId, disabled, readOnly, contentAttributes },
      resolvedLabelledBy
    );
    contentAttrsRef.current = JSON.stringify(attributes);
    editableRef.current = !disabled && !readOnly;
    extensionsRef.current = extensions;

    const state = EditorState.create({
      doc: value,
      extensions: [
        // Order matters: history + keymaps first so a caller extension cannot
        // accidentally shadow undo/redo or the standard editing keys.
        history(),
        keymap.of([...defaultKeymap, ...historyKeymap, ...searchKeymap]),
        search({ top: true }),
        lineWrapping ? EditorView.lineWrapping : [],
        codeEditorTheme,
        cmPlaceholder(placeholder ?? ""),
        compartments.current.attributes.of(
          EditorView.contentAttributes.of(attributes)
        ),
        compartments.current.editable.of([
          EditorState.readOnly.of(disabled || readOnly),
          EditorView.editable.of(!disabled && !readOnly),
        ]),
        // Caller extensions win over the base bindings: a surface that binds
        // Enter for its own popup (reference/variable completion) must not be
        // pre-empted by the default "insert newline" binding.
        Prec.highest(compartments.current.extensions.of(extensions ?? [])),
        EditorView.updateListener.of((update) => {
          if (!update.docChanged) return;
          if (update.transactions.some((tr) => tr.annotation(externalSync))) return;
          const next = update.state.doc.toString();
          const emitted = emittedValuesRef.current;
          // Bound the echo set: a parent that never feeds the value back (an
          // uncontrolled caller) would otherwise grow it per keystroke.
          if (emitted.size > 64) emitted.clear();
          emitted.add(next);
          onChangeRef.current(next);
        }),
      ],
    });

    const view = new EditorView({ state, parent: host });
    viewRef.current = view;
    onViewReady?.(view);
    if (autoFocus) view.focus();

    return () => {
      onViewReady?.(null);
      viewRef.current = null;
      view.destroy();
    };
    // Mount-only: `value`, `disabled` and `extensions` are reconciled below.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  // Reconcile an external value change.
  useEffect(() => {
    const view = viewRef.current;
    if (!view) return;
    const current = view.state.doc.toString();
    if (current === value) {
      emittedValuesRef.current.clear();
      return;
    }
    // The parent has not caught up with the edit we just emitted (possibly
    // several keystrokes behind): keep the user's document and caret instead
    // of reverting to the stale prop.
    if (emittedValuesRef.current.has(value)) return;
    const selection = view.state.selection.main;
    const maxPos = value.length;
    view.dispatch({
      changes: { from: 0, to: current.length, insert: value },
      selection: {
        anchor: Math.min(selection.anchor, maxPos),
        head: Math.min(selection.head, maxPos),
      },
      annotations: externalSync.of(true),
      scrollIntoView: false,
    });
    emittedValuesRef.current.clear();
  }, [value]);

  // Reconcile read-only / editable.
  useEffect(() => {
    const view = viewRef.current;
    if (!view) return;
    const editable = !disabled && !readOnly;
    if (editableRef.current === editable) return;
    editableRef.current = editable;
    view.dispatch({
      effects: compartments.current.editable.reconfigure([
        EditorState.readOnly.of(disabled || readOnly),
        EditorView.editable.of(editable),
      ]),
    });
  }, [disabled, readOnly]);

  // Reconcile the accessible-name / aria wiring.
  useEffect(() => {
    const view = viewRef.current;
    if (!view) return;
    const serialized = JSON.stringify(contentAttrs);
    if (contentAttrsRef.current === serialized) return;
    contentAttrsRef.current = serialized;
    view.dispatch({
      effects: compartments.current.attributes.reconfigure(
        EditorView.contentAttributes.of(contentAttrs)
      ),
    });
  }, [contentAttrs]);

  // Reconcile caller extensions (language, completion, lint). Identity-based:
  // callers memoise the array, so an inline literal would reconfigure every
  // render and reset completion state.
  useEffect(() => {
    const view = viewRef.current;
    if (!view) return;
    if (extensionsRef.current === extensions) return;
    extensionsRef.current = extensions;
    view.dispatch({
      effects: compartments.current.extensions.reconfigure(
        Prec.highest(extensions ?? [])
      ),
    });
  }, [extensions]);

  return (
    <div
      ref={hostRef}
      id={id}
      className={`${styles.host} ${disabled ? styles.hostDisabled : ""} ${
        className ?? ""
      }`}
      data-testid={testId ? `${testId}-editor` : undefined}
    />
  );
}

CodeEditor.displayName = "CodeEditor";
