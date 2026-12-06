/**
 * ARCH-L1-001 ReactFrontend — markdown language bundle for the shared editor
 * (#2267).
 *
 * The markdown *language* is separated from the editor *frame* on purpose:
 * `MarkdownField` wants highlighting and outline-ish structure, while the
 * prompt editor (#2263) wants none of it. Both still render the same
 * `CodeEditor`, so history, search, wrapping and the accessible-name bridge are
 * not duplicated.
 *
 * Not enabled (deliberately, per #2267's pitfall list):
 *  - `closeBrackets` — in prose it turns a typed `(` into `()`.
 *  - `autocompletion` — markdown fields use the existing `[[` reference
 *    listbox (one popup implementation, already tested); the prompt editor
 *    supplies its own variable completion instead.
 *  - `indentWithTab` — WCAG 2.1.2 keyboard trap.
 */

import { markdown } from "@codemirror/lang-markdown";
import type { Extension } from "@codemirror/state";

import { proseHighlighting } from "./code-editor-theme";

/** Extensions that turn the shared frame into a markdown document editor. */
export const markdownEditingExtensions: Extension[] = [
  markdown(),
  proseHighlighting,
];
