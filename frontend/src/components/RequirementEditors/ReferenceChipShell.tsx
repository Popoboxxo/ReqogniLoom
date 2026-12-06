/**
 * ARCH-L1-001 ReactFrontend — <ReferenceChipShell> (#2269).
 *
 * The one chip shell both reference kinds render through: glossary chips
 * (#2268) and artifact chips (#2269) differ in *content* (term vs key + title,
 * revision vs status), never in behaviour. Keeping the shell here means the
 * accessibility contract exists once instead of being copied per kind — the two
 * chips cannot drift into "this one is reachable by keyboard, that one is not".
 *
 * Accessibility contract:
 *   - the chip root is a real focus stop (`tabIndex=0`) so keyboard users can
 *     reach it, and the global `:focus-visible` rule draws the ring;
 *   - `aria-label` carries the readable identity (term / key + title) because
 *     the token text is not in the DOM — a screen reader hears the reference,
 *     never a UUID;
 *   - `aria-describedby` points at the description element, which is revealed
 *     on hover **and** on focus (`:focus-within`), so the extra detail is not
 *     hover-only (WCAG 1.4.13 / 2.1.1);
 *   - an editable field passes `onRemove`; the remove control is a real
 *     `<button>` with its own accessible name and never removes the chip
 *     visually only — the caller rewrites the value.
 */

import { useId, type ReactNode } from "react";
import { X } from "lucide-react";

import styles from "./ReferenceChipShell.module.css";

/**
 * Visual tone of the chip. `attention` is the shared "recoverable, but look at
 * it" state (glossary version drift, artifact `outdated`/`archived`) — one name
 * so both kinds read the same colour for the same meaning.
 */
export type ReferenceChipTone = "neutral" | "unknown" | "pending" | "attention";

export interface ReferenceChipShellProps {
  /** Readable identity, announced instead of the token text. */
  ariaLabel: string;
  /** Native tooltip (unavailable help is spelled out by the caller). */
  title: string;
  /** Long-form text revealed on hover/focus; also the described-by element. */
  description?: string;
  tone?: ReferenceChipTone;
  /** Provided by editable fields: removes the underlying token. */
  onRemove?: () => void;
  /** Accessible name of the remove control. */
  removeLabel?: string;
  /** Kind-specific test id (`glossary-editor-chip`, `artifact-editor-chip`, …). */
  testId: string;
  /** Extra layout class from the kind's own CSS module. */
  className?: string;
  /**
   * Extra `data-*` attributes for assertions (e.g. `data-status`,
   * `data-unknown`). Values are strings; `undefined` is dropped by React.
   */
  dataAttributes?: Record<string, string | undefined>;
  /** Visible chip content — term + abbreviation, key + title, … */
  children: ReactNode;
}

export function ReferenceChipShell({
  ariaLabel,
  title,
  description,
  tone = "neutral",
  onRemove,
  removeLabel,
  testId,
  className,
  dataAttributes,
  children,
}: ReferenceChipShellProps): JSX.Element {
  const descriptionId = useId();

  const rootClassName = [styles.shell, styles[tone], className]
    .filter(Boolean)
    .join(" ");

  return (
    <span
      {...dataAttributes}
      className={rootClassName}
      role="note"
      tabIndex={0}
      aria-label={ariaLabel}
      aria-describedby={description ? descriptionId : undefined}
      title={title}
      data-testid={testId}
    >
      {children}
      {description ? (
        <span id={descriptionId} role="tooltip" className={styles.description}>
          {description}
        </span>
      ) : null}
      {onRemove ? (
        <button
          type="button"
          className={`btn-icon btn-sm ${styles.remove}`}
          data-testid={`${testId}-remove`}
          aria-label={removeLabel ?? title}
          title={removeLabel ?? title}
          onClick={(event) => {
            // The chip is one interaction; removing must not also move the
            // caret or open whatever the chip sits in.
            event.stopPropagation();
            onRemove();
          }}
        >
          <X aria-hidden="true" size={12} />
        </button>
      ) : null}
    </span>
  );
}

ReferenceChipShell.displayName = "ReferenceChipShell";
