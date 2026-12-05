/**
 * ARCH-L1-001 ReactFrontend — editor-side glossary chip strip (#2268).
 *
 * The markdown editor is a `<textarea>`: it must keep showing the canonical
 * token so editing, copying and round-trips stay exact. What was missing is a
 * readable view of the *references* in that value without switching to the
 * preview. This strip renders one chip per token occurrence — term,
 * abbreviation, pinned revision — directly under the textarea.
 *
 * Contract:
 *   - the strip is derived from `value` only; it never rewrites it on render;
 *   - a chip with `onRemove` deletes exactly its own token occurrence, so the
 *     field stays a plain token value (no format change);
 *   - unknown ids render the labelled fallback chip, never the raw UUID;
 *   - the strip is a labelled group; its chips are keyboard reachable.
 */

import { useId, useMemo } from "react";
import { useTranslation } from "react-i18next";

import type {
  GlossaryReferenceResolution,
  GlossaryReferenceResolutionPayload,
  GlossaryTerm,
} from "../../types";
import { GlossaryReferenceChip } from "./GlossaryReferenceChip";
import {
  parseGlossaryReferences,
  referenceKey,
  removeGlossaryReference,
} from "./glossary-references";
import styles from "./GlossaryEditorChips.module.css";

export interface GlossaryEditorChipsProps {
  value: string;
  onChange: (next: string) => void;
  /** Terms of the workspace — supplies the abbreviation and the name. */
  terms: readonly GlossaryTerm[];
  /** Resolver payload for the current value; `null` while none is loaded. */
  resolved: GlossaryReferenceResolutionPayload | null;
  /** Read-only fields never render a remove control. */
  disabled?: boolean;
  testId?: string;
}

export function GlossaryEditorChips({
  value,
  onChange,
  terms,
  resolved,
  disabled = false,
  testId = "glossary-editor-chips",
}: GlossaryEditorChipsProps): JSX.Element | null {
  const { t } = useTranslation();
  const labelId = useId();

  const references = useMemo(() => parseGlossaryReferences(value), [value]);

  const termsByUuid = useMemo(() => {
    const map = new Map<string, GlossaryTerm>();
    terms.forEach((term) => {
      if (term.global_uuid) map.set(term.global_uuid.toLowerCase(), term);
    });
    return map;
  }, [terms]);

  const resolutionMap = useMemo(() => {
    const map = new Map<string, GlossaryReferenceResolution>();
    resolved?.references.forEach((reference) =>
      map.set(
        referenceKey(reference.global_uuid, reference.requested_revision),
        reference
      )
    );
    return map;
  }, [resolved]);

  if (references.length === 0) return null;

  return (
    <div className={styles.strip} data-testid={testId}>
      <span id={labelId} className={styles.label}>
        {t("markdown.reference.editorChipsLabel")}
      </span>
      <ul className={styles.list} aria-labelledby={labelId}>
        {references.map((reference) => {
          const resolution = resolutionMap.get(
            referenceKey(reference.globalUuid, reference.revision)
          );
          const termData = termsByUuid.get(reference.globalUuid.toLowerCase());
          const unknown = resolution ? !resolution.resolved : false;
          const pending = !resolution && !termData;
          const term = resolution?.resolved
            ? resolution.term
            : termData?.term ?? "";
          const version =
            resolution?.resolved_revision ??
            reference.revision ??
            termData?.version ??
            null;

          return (
            <li key={`${reference.start}-${reference.raw}`} className={styles.item}>
              <GlossaryReferenceChip
                term={term}
                abbreviation={termData?.abbreviation}
                definition={resolution?.definition || termData?.definition}
                version={version}
                headRevision={resolution?.head_revision ?? null}
                unknown={unknown}
                pending={pending}
                testId="glossary-editor-chip"
                onRemove={
                  disabled
                    ? undefined
                    : () =>
                        onChange(
                          removeGlossaryReference(value, reference)
                        )
                }
              />
            </li>
          );
        })}
      </ul>
    </div>
  );
}

GlossaryEditorChips.displayName = "GlossaryEditorChips";
