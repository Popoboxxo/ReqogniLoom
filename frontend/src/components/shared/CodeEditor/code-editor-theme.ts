/**
 * ARCH-L1-001 ReactFrontend — shared CodeMirror 6 chrome (#2263, #2267).
 *
 * One theme for every CodeMirror surface in the app (the markdown document
 * editor and the prompt editor). Colours, spacing and type come from
 * `styles/tokens.css` through `var(--…)` so all five themes and both modes
 * recolour the editor for free — no colour literal lives here.
 *
 * The reference to a token rather than a value is deliberate: `ui-ratchet` and
 * `hardcoded-styles` scan `.ts`/`.tsx` for colour literals, and a token
 * reference is the supported form.
 */

import { HighlightStyle, syntaxHighlighting } from "@codemirror/language";
import { EditorView } from "@codemirror/view";
import { tags as t } from "@lezer/highlight";

/** Selection background derived from the primary token (alpha, not a literal). */
const SELECTION_BG = "rgba(var(--color-primary-rgb), 0.28)";

export const codeEditorTheme = EditorView.theme({
  "&": {
    color: "var(--color-text)",
    backgroundColor: "var(--color-surface-raised)",
    fontSize: "var(--font-size-sm)",
  },
  "&.cm-focused": {
    // WCAG 2.4.7: a keyboard-only focus indicator on the editable surface.
    outline: "2px solid var(--color-focus)",
    outlineOffset: "1px",
  },
  ".cm-scroller": {
    fontFamily: "var(--font-mono)",
    lineHeight: "var(--leading-normal)",
    overflow: "auto",
  },
  ".cm-content": {
    padding: "var(--space-3)",
    caretColor: "var(--color-text)",
    minHeight: "inherit",
  },
  ".cm-line": { padding: "0" },
  ".cm-placeholder": {
    color: "var(--color-text-muted)",
    fontStyle: "italic",
  },
  ".cm-selectionBackground, &.cm-focused .cm-selectionBackground, ::selection": {
    backgroundColor: SELECTION_BG,
  },
  "&.cm-focused > .cm-scroller > .cm-selectionLayer .cm-selectionBackground": {
    backgroundColor: SELECTION_BG,
  },
  ".cm-cursor, .cm-dropCursor": {
    borderLeftColor: "var(--color-text)",
  },
  ".cm-panels": {
    backgroundColor: "var(--color-surface)",
    color: "var(--color-text)",
  },
  ".cm-panels.cm-panels-top": { borderBottom: "1px solid var(--color-border)" },
  ".cm-searchMatch": {
    backgroundColor: "rgba(var(--color-warning-rgb), 0.25)",
  },
  ".cm-searchMatch.cm-searchMatch-selected": {
    backgroundColor: "rgba(var(--color-warning-rgb), 0.5)",
  },
  ".cm-tooltip": {
    backgroundColor: "var(--color-surface)",
    color: "var(--color-text)",
    border: "1px solid var(--color-border)",
    borderRadius: "var(--radius-sm)",
  },
  ".cm-tooltip-autocomplete > ul > li[aria-selected]": {
    backgroundColor: "var(--color-card-active-bg)",
    color: "var(--color-text)",
  },
  ".cm-diagnostic-error": { borderLeftColor: "var(--color-danger)" },
  ".cm-diagnostic-warning": { borderLeftColor: "var(--color-warning)" },
});

/**
 * Markdown/prose highlight. Deliberately small: headings, emphasis, links,
 * inline code and quotes get a visual cue; everything else stays body text so
 * a document still *reads* like a document while being editable.
 */
export const proseHighlightStyle = HighlightStyle.define([
  { tag: t.heading, color: "var(--color-primary-text)", fontWeight: "700" },
  { tag: t.strong, fontWeight: "700" },
  { tag: t.emphasis, fontStyle: "italic" },
  { tag: [t.link, t.url], color: "var(--color-primary-text)", textDecoration: "underline" },
  { tag: t.monospace, fontFamily: "var(--font-mono)", color: "var(--color-text)" },
  { tag: t.quote, color: "var(--color-text-muted)", fontStyle: "italic" },
  { tag: t.strikethrough, textDecoration: "line-through" },
  { tag: [t.atom, t.labelName], color: "var(--color-warning-text)" },
]);

export const proseHighlighting = syntaxHighlighting(proseHighlightStyle);
