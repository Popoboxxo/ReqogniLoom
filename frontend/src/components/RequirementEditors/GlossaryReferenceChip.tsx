/**
 * ARCH-L1-001 ReactFrontend — <GlossaryReferenceChip> (#2268).
 *
 * One readable chip for a `[[glossary:<uuid>@<rev>]]` token: the term, its
 * abbreviation and the pinned revision, with the definition revealed on
 * hover/focus. The token text itself never appears — a chip that cannot be
 * resolved degrades to a labelled placeholder, never to a raw UUID and never
 * to a thrown error.
 *
 * Accessibility contract:
 *   - the chip root is a real focus stop (`tabIndex=0`) so keyboard users can
 *     reach it, and the global `:focus-visible` rule draws the ring;
 *   - `aria-label` carries the term (plus abbreviation/version) because the
 *     visible token text is not in the DOM — a screen reader hears the term,
 *     not the UUID;
 *   - `aria-describedby` points at the definition element, which is revealed
 *     on hover and on focus (`:focus-within`);
 *   - an editable field passes `onRemove`; the remove control is a real
 *     `<button>` with its own accessible name and never removes the chip
 *     visually only — the caller rewrites the value.
 */

import { useId } from "react";
import { useTranslation } from "react-i18next";
import { X } from "lucide-react";

import styles from "./GlossaryReferenceChip.module.css";

export interface GlossaryReferenceChipProps {
  /** Resolved term name. Ignored while `unknown`/`pending` is set. */
  term: string;
  abbreviation?: string;
  /** Definition at the pinned revision (resolved payload). */
  definition?: string;
  /** Revision this chip pins (or the resolved revision). */
  version?: number | null;
  /** Current head revision, used to flag version drift. */
  headRevision?: number | null;
  /** The token did not resolve to a live term. */
  unknown?: boolean;
  /** Resolution is still in flight — a neutral, non-alarming placeholder. */
  pending?: boolean;
  /** Provided by editable fields: removes the underlying token. */
  onRemove?: () => void;
  testId?: string;
}

export function GlossaryReferenceChip({
  term,
  abbreviation,
  definition,
  version = null,
  headRevision = null,
  unknown = false,
  pending = false,
  onRemove,
  testId = "glossary-reference-chip",
}: GlossaryReferenceChipProps): JSX.Element {
  const { t } = useTranslation();
  const descriptionId = useId();

  const drift =
    !unknown &&
    !pending &&
    version !== null &&
    headRevision !== null &&
    headRevision > version;

  const visibleTerm = unknown
    ? t("markdown.reference.unknownLabel")
    : pending
      ? t("markdown.reference.loadingLabel")
      : term;

  const hasAbbreviation = !unknown && !pending && Boolean(abbreviation);
  const hasVersion = !unknown && !pending && version !== null;

  let ariaLabel: string;
  if (unknown) {
    ariaLabel = t("markdown.reference.chipAriaUnknown");
  } else if (pending) {
    ariaLabel = t("markdown.reference.chipAriaPending");
  } else if (hasAbbreviation && hasVersion) {
    ariaLabel = t("markdown.reference.chipAriaAbbrVersion", {
      term,
      abbreviation,
      version: version ?? undefined,
    });
  } else if (hasAbbreviation) {
    ariaLabel = t("markdown.reference.chipAriaAbbr", { term, abbreviation });
  } else if (hasVersion) {
    ariaLabel = t("markdown.reference.chipAriaVersion", {
      term,
      version: version ?? undefined,
    });
  } else {
    ariaLabel = t("markdown.reference.chipAria", { term });
  }

  const title = unknown
    ? t("markdown.reference.unknownHint")
    : drift
      ? t("markdown.reference.driftTooltip", {
          resolved: version ?? undefined,
          head: headRevision ?? undefined,
        })
      : definition || ariaLabel;

  const className = [
    styles.chip,
    unknown ? styles.unknown : "",
    drift ? styles.drift : "",
    pending ? styles.pending : "",
  ]
    .filter(Boolean)
    .join(" ");

  const removeLabel = unknown
    ? t("markdown.reference.removeUnknown")
    : t("markdown.reference.remove", { term });

  return (
    <span
      className={className}
      role="note"
      tabIndex={0}
      aria-label={ariaLabel}
      aria-describedby={definition ? descriptionId : undefined}
      title={title}
      data-testid={testId}
      data-version={!unknown && !pending && version !== null ? version : undefined}
      data-drift={drift ? "true" : "false"}
      data-unknown={unknown ? "true" : undefined}
    >
      <span className={styles.term}>{visibleTerm}</span>
      {hasAbbreviation ? (
        <span className={styles.abbreviation}>{abbreviation}</span>
      ) : null}
      {hasVersion ? (
        <span className={styles.version}>
          {t("markdown.reference.versionBadge", { version: version ?? undefined })}
        </span>
      ) : null}
      {definition ? (
        <span
          id={descriptionId}
          role="tooltip"
          className={styles.definition}
        >
          {definition}
        </span>
      ) : null}
      {onRemove ? (
        <button
          type="button"
          className={`btn-icon btn-sm ${styles.remove}`}
          data-testid={`${testId}-remove`}
          aria-label={removeLabel}
          title={removeLabel}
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

GlossaryReferenceChip.displayName = "GlossaryReferenceChip";
