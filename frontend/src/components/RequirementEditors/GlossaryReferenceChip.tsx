/**
 * ARCH-L1-001 ReactFrontend — <GlossaryReferenceChip> (#2268).
 *
 * One readable chip for a `[[glossary:<uuid>@<rev>]]` token: the term, its
 * abbreviation and the pinned revision, with the definition revealed on
 * hover/focus. The token text itself never appears — a chip that cannot be
 * resolved degrades to a labelled placeholder, never to a raw UUID and never
 * to a thrown error.
 *
 * #2269: the shell (focus stop, described-by description, remove control) moved
 * into `<ReferenceChipShell>` so glossary and artifact chips share one
 * accessibility implementation. This component now only owns *what a glossary
 * chip says*: term, abbreviation, revision, drift.
 */

import { useTranslation } from "react-i18next";

import { ReferenceChipShell } from "./ReferenceChipShell";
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

  const removeLabel = unknown
    ? t("markdown.reference.removeUnknown")
    : t("markdown.reference.remove", { term });

  // Machine-readable state for tests and for CSS-free assertions; absent when
  // the chip is a placeholder, exactly as before #2269.
  const dataAttributes: Record<string, string | undefined> = {
    "data-version":
      !unknown && !pending && version !== null ? String(version) : undefined,
    "data-drift": drift ? "true" : "false",
    "data-unknown": unknown ? "true" : undefined,
  };

  const versionClassName = [styles.version, drift ? styles.versionAttention : ""]
    .filter(Boolean)
    .join(" ");

  return (
    <ReferenceChipShell
      ariaLabel={ariaLabel}
      title={title}
      description={definition || undefined}
      tone={
        unknown ? "unknown" : pending ? "pending" : drift ? "attention" : "neutral"
      }
      onRemove={onRemove}
      removeLabel={removeLabel}
      testId={testId}
      dataAttributes={dataAttributes}
    >
      <span className={styles.term}>{visibleTerm}</span>
      {hasAbbreviation ? (
        <span className={styles.abbreviation}>{abbreviation}</span>
      ) : null}
      {hasVersion ? (
        <span className={versionClassName}>
          {t("markdown.reference.versionBadge", { version: version ?? undefined })}
        </span>
      ) : null}
    </ReferenceChipShell>
  );
}

GlossaryReferenceChip.displayName = "GlossaryReferenceChip";
