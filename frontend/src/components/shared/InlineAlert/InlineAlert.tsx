/**
 * InlineAlert — the shared one-paragraph status row of the Memory feature
 * (frontend code-health plan §2 A3, 2026-12-07).
 *
 * HONEST SCOPE — derived from the real call sites, not from the plan's wording
 * -------------------------------------------------------------------------
 * The Memory feature renders the same four shapes over and over: an error
 * paragraph (optionally followed by a retry button), a loading paragraph, an
 * empty paragraph and a degraded notice. Verified site by site before
 * extraction:
 *
 *   - `error`    → `<p role="alert" …>` (plus a `btn-secondary` retry button in
 *                  a host-owned wrapper `<div className={styles.errorBlock}>`),
 *   - `loading`  → `<p role="status" …>`,
 *   - `degraded` → `<p role="status" …>`,
 *   - `empty`    → a plain `<p>` with NO role attribute at all.
 *
 * `MemoryPage.tsx` carries 13 of them, `ArtifactMemoryPanel.tsx` 9 and
 * `MemoryAskPanel.tsx` 5 — all structurally identical, which is why the plan's
 * own "3 + 2" panel count (it counted only the `role="alert"` sites) was
 * widened to the full tone set: leaving the sibling `loading`/`empty`/
 * `degraded` copies in the same file would have kept the duplication.
 *
 * DELIBERATE SCOPE LIMIT — the 200+ other `role="alert"` sites
 * ------------------------------------------------------------
 * The rest of the repo renders 200+ `role="alert"` / `role="status"` rows, each
 * with its own CSS module and, in several cases, a different element (`<div>`
 * vs `<p>`) or an `aria-live` attribute. Migrating them is a redesign, not
 * duplication removal (plan §3, A3 scope note), and it is NOT part of this
 * component. Nothing outside `components/Memory/` imports this file.
 *
 * DOM contract (must stay byte-identical at every call site)
 * ---------------------------------------------------------
 *   - `tone` decides the element's role attribute — never the caller, so a
 *     tone cannot drift from its ARIA semantics,
 *   - `className` is the host's CSS-module class for the `<p>`; nothing about
 *     the paragraph's class is hardcoded here (every consumer owns its own
 *     module),
 *   - the retry button's chrome class is this component's own contract: the
 *     `btn-secondary` literal sits directly in the `className` attribute, so
 *     the design-system ratchet (a static scan of the attribute text) can see
 *     it. A forwarded or computed class would render the identical DOM but
 *     leave the button invisible to the scanner (#2300),
 *   - the wrapper `<div>` exists ONLY when `onRetry` is passed, because only
 *     the error rows that own a retry control have one; its class comes from
 *     `containerClassName`,
 *   - `data-testid` values are passed through unchanged, so every existing
 *     unit test and e2e locator keeps resolving.
 *
 * Deviation from the plan's proposed prop list: `containerClassName` was
 * ADDED. The four retry rows wrap the paragraph in
 * `<div className={styles.errorBlock}>`; without a prop for that class the
 * extraction would change the rendered DOM (the wrapper would lose its class).
 *
 * A `retryVariant`/`retryExtraClassName` pair existed for one commit and was
 * removed again: no call site ever set either, so they were API that only its
 * own unit test exercised.
 */

import type { ReactNode } from "react";

export type InlineAlertTone = "error" | "loading" | "empty" | "degraded";

/**
 * Tone → ARIA role. `undefined` (not `""`) is what keeps the `empty` tone a
 * bare `<p>`: React omits the attribute entirely for an undefined value.
 */
const ROLE_BY_TONE: Record<InlineAlertTone, "alert" | "status" | undefined> = {
  error: "alert",
  loading: "status",
  degraded: "status",
  empty: undefined,
};

export interface InlineAlertProps {
  tone: InlineAlertTone;
  /** The message; every consumer passes already-translated text. */
  children: ReactNode;
  testId: string;
  /** Host CSS-module class for the `<p>` — never hardcoded (DOM byte-identity). */
  className?: string;
  /** Renders the retry button next to the paragraph when set. */
  onRetry?: () => void;
  retryLabel?: ReactNode;
  retryTestId?: string;
  /** Host class for the wrapper `<div>`; only rendered when `onRetry` is set. */
  containerClassName?: string;
}

export function InlineAlert({
  tone,
  children,
  testId,
  className,
  onRetry,
  retryLabel,
  retryTestId,
  containerClassName,
}: InlineAlertProps): JSX.Element {
  const paragraph = (
    <p role={ROLE_BY_TONE[tone]} data-testid={testId} className={className}>
      {children}
    </p>
  );

  if (!onRetry) return paragraph;

  return (
    <div className={containerClassName}>
      {paragraph}
      <button
        type="button"
        className="btn-secondary"
        data-testid={retryTestId}
        onClick={onRetry}
      >
        {retryLabel}
      </button>
    </div>
  );
}
