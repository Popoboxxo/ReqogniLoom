/**
 * ARCH-L1-001 ReactFrontend — <MarkdownText> (plan S6.8).
 *
 * Read-only markdown for server-generated text (`impact_summary`, the impact
 * addendum, a finding's `rationale`). It is deliberately **not**
 * `MarkdownPreview`: that component is an editor (textarea + toolbar + glossary
 * insertion) and mounting it would offer writes the CR detail view does not
 * perform.
 *
 * ## No raw HTML — the XSS contract
 *
 * - No `dangerouslySetInnerHTML` anywhere in this module. `react-markdown`
 *   renders raw HTML nodes as *text* unless a `rehype-raw` plugin is added;
 *   none is, so `<img src=x onerror=alert(1)>` prints as that literal string.
 * - `urlTransform` is pinned to `react-markdown`'s `defaultUrlTransform`, which
 *   drops unsafe protocols (`javascript:`, `vbscript:`, `data:` except images).
 *   Pinning it explicitly means a future refactor cannot silently remove the
 *   sanitisation by deleting an import.
 *
 * `ChangeRequestDetailView.xss.test.tsx` asserts both properties against the
 * rendered DOM (no `<img>` element, no `javascript:` href, payload visible as
 * text).
 */

import ReactMarkdown, { defaultUrlTransform } from "react-markdown";
import remarkGfm from "remark-gfm";

import styles from "./ChangeRequests.module.css";

export interface MarkdownTextProps {
  children: string;
  /** `data-testid` of the wrapper, for state-region assertions. */
  testId?: string;
}

export function MarkdownText({ children, testId }: MarkdownTextProps): JSX.Element {
  return (
    <div className={styles.markdown} data-testid={testId}>
      <ReactMarkdown remarkPlugins={[remarkGfm]} urlTransform={defaultUrlTransform}>
        {children}
      </ReactMarkdown>
    </div>
  );
}
