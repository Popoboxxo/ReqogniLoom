/**
 * ARCH-L1-001 ReactFrontend — editor-side reference chip strip (#2268, #2269).
 *
 * The markdown editor is a `<textarea>`: it must keep showing the canonical
 * token so editing, copying and round-trips stay exact. What was missing is a
 * readable view of the *references* in that value without switching to the
 * preview. This strip renders one chip per token occurrence — in document order,
 * across both reference kinds — directly under the textarea.
 *
 * Contract:
 *   - the strip is derived from `value` only; it never rewrites it on render;
 *   - a chip with `onRemove` deletes exactly its own token occurrence (one
 *     shared `removeReference`), so the field stays a plain token value;
 *   - unknown ids render the labelled fallback chip, never the raw UUID;
 *   - the strip is a labelled group; its chips are keyboard reachable.
 *
 * #2269: the strip is kind-agnostic — `parseInlineReferences` returns glossary
 * and artifact tokens in one ordered list, and each entry renders through its
 * own chip on top of the shared `<ReferenceChipShell>`. A field mixing both
 * kinds therefore gets one labelled strip, not two parallel ones.
 */

import { useId, useMemo } from "react";
import { useTranslation } from "react-i18next";

import type {
  GlossaryReferenceResolution,
  GlossaryReferenceResolutionPayload,
  GlossaryTerm,
} from "../../types";
import type { ResolvedArtifactReference } from "../../api/artifact-reference-resolve";
import { ArtifactReferenceChip } from "./ArtifactReferenceChip";
import { GlossaryReferenceChip } from "./GlossaryReferenceChip";
import { parseInlineReferences, referenceKey, removeReference } from "./reference-tokens";
import styles from "./EditorReferenceChips.module.css";

export interface EditorReferenceChipsProps {
  value: string;
  onChange: (next: string) => void;
  /** Terms of the workspace — supplies the abbreviation and the name. */
  terms: readonly GlossaryTerm[];
  /** Glossary resolver payload for the current value; `null` while none is loaded. */
  glossaryResolved: GlossaryReferenceResolutionPayload | null;
  /**
   * Resolved artifact references keyed by **lower-cased** artifact id. An id
   * missing from the map is still being resolved (neutral chip).
   */
  artifacts?: Readonly<Record<string, ResolvedArtifactReference>>;
  /** Active workspace id; a differing artifact workspace is marked as foreign. */
  activeWorkspaceId?: string;
  /** Display name of a workspace, for the foreign-reference badge. */
  workspaceName?: (workspaceId: string) => string | undefined;
  /** Read-only fields never render a remove control. */
  disabled?: boolean;
  testId?: string;
}

export function EditorReferenceChips({
  value,
  onChange,
  terms,
  glossaryResolved,
  artifacts,
  activeWorkspaceId,
  workspaceName,
  disabled = false,
  testId = "reference-editor-chips",
}: EditorReferenceChipsProps): JSX.Element | null {
  const { t } = useTranslation();
  const labelId = useId();

  const references = useMemo(() => parseInlineReferences(value), [value]);

  const termsByUuid = useMemo(() => {
    const map = new Map<string, GlossaryTerm>();
    terms.forEach((term) => {
      if (term.global_uuid) map.set(term.global_uuid.toLowerCase(), term);
    });
    return map;
  }, [terms]);

  const resolutionMap = useMemo(() => {
    const map = new Map<string, GlossaryReferenceResolution>();
    glossaryResolved?.references.forEach((reference) =>
      map.set(
        referenceKey(reference.global_uuid, reference.requested_revision),
        reference
      )
    );
    return map;
  }, [glossaryResolved]);

  if (references.length === 0) return null;

  return (
    <div className={styles.strip} data-testid={testId}>
      <span id={labelId} className={styles.label}>
        {t("markdown.reference.editorChipsLabel")}
      </span>
      <ul className={styles.list} aria-labelledby={labelId}>
        {references.map((reference) => {
          const key = `${reference.start}-${reference.raw}`;
          const removeToken = (): void =>
            onChange(removeReference(value, reference));

          if (reference.kind === "glossary") {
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
              <li key={key} className={styles.item}>
                <GlossaryReferenceChip
                  term={term}
                  abbreviation={termData?.abbreviation}
                  definition={resolution?.definition || termData?.definition}
                  version={version}
                  headRevision={resolution?.head_revision ?? null}
                  unknown={unknown}
                  pending={pending}
                  testId="glossary-editor-chip"
                  onRemove={disabled ? undefined : removeToken}
                />
              </li>
            );
          }

          const artifact =
            artifacts?.[reference.artifactId.trim().toLowerCase()];
          const foreignWorkspaceId =
            artifact?.resolved &&
            artifact.workspaceId &&
            activeWorkspaceId &&
            artifact.workspaceId !== activeWorkspaceId
              ? artifact.workspaceId
              : "";

          return (
            <li key={key} className={styles.item}>
              <ArtifactReferenceChip
                artifactKey={artifact?.key}
                title={artifact?.title}
                entityType={artifact?.entityType}
                status={artifact?.status}
                foreignWorkspace={
                  foreignWorkspaceId
                    ? (workspaceName?.(foreignWorkspaceId) ??
                      t("markdown.artifactReference.foreignWorkspace"))
                    : ""
                }
                unknown={Boolean(artifact) && !artifact?.resolved}
                pending={!artifact}
                testId="artifact-editor-chip"
                onRemove={disabled ? undefined : removeToken}
              />
            </li>
          );
        })}
      </ul>
    </div>
  );
}

EditorReferenceChips.displayName = "EditorReferenceChips";
