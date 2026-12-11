/**
 * ARCH-L1-001 ReactFrontend — read-only provenance badge for one prompt slot
 * (issue #2347, source resolution from #2265).
 *
 * The slot editor only ever showed the body text, so a prompt inherited from
 * the deployment's configured source (`git-pinned` or `local`) was
 * indistinguishable from a factory default. The backend already resolves the
 * effective source and reports its provenance on every slot
 * (`source_kind`/`source_ref`/`source_sha`/`source_path`/`source_label`,
 * `PromptTemplateSlotSerializer`), so this badge is a pure projection of that
 * response — it never fetches anything itself.
 *
 * Degradation rules (the reason this is a separate component):
 *  - no `source_kind` (older server) → render nothing, never guess;
 *  - unknown kind (server added one) → neutral fallback naming the raw kind;
 *  - `git-pinned` without a resolved SHA → show the ref alone;
 *  - `local` without a path → show the plain "Local" label.
 */

import { useTranslation } from "react-i18next";
import type { PromptSlotState } from "../../api/prompt-templates";
import styles from "./PromptSourceBadge.module.css";

/** Provenance fields the badge reads from a slot's wire state. */
export type PromptSourceInfo = Pick<
  PromptSlotState,
  "source_kind" | "source_ref" | "source_sha" | "source_path" | "source_label"
>;

export interface PromptSourceBadgeProps {
  /** Slot name, used for the stable `data-testid`. */
  slotName: string;
  /** Provenance fields of the slot's effective body. */
  source: PromptSourceInfo;
}

/** Length of the abbreviated commit shown next to a git ref (git's default). */
const SHORT_SHA_LENGTH = 7;

/** Abbreviate a commit SHA for display; short or malformed values stay intact. */
export function shortCommit(sha: string): string {
  return sha.trim().slice(0, SHORT_SHA_LENGTH);
}

/** Treat blank strings as absent so an empty field never renders `@ `. */
function present(value: string | null | undefined): string | null {
  const trimmed = value?.trim();
  return trimmed ? trimmed : null;
}

/**
 * The backend normalises `git` to `git-pinned` (MODE_ALIASES in
 * prompt_source.py), but a persisted/older payload may still carry the alias.
 */
function normalizeKind(kind: string): string {
  return kind === "git" ? "git-pinned" : kind;
}

export function PromptSourceBadge({
  slotName,
  source,
}: PromptSourceBadgeProps): JSX.Element | null {
  const { t } = useTranslation();
  const rawKind = present(source.source_kind);
  // Empty state: nothing to show is better than a wrong provenance.
  if (!rawKind) return null;

  const kind = normalizeKind(rawKind);
  const ref = present(source.source_ref);
  const sha = present(source.source_sha);
  const path = present(source.source_path);
  const label = present(source.source_label);

  let body: JSX.Element;
  let unknown = false;

  switch (kind) {
    case "workspace":
    case "global":
    case "factory":
      body = <span>{t(`settings.promptTemplates.origin.${kind}`)}</span>;
      break;
    case "git-pinned":
      body = (
        <>
          <span>{t("settings.promptTemplates.source.gitPinned")}</span>
          {ref ? <code className={styles.code}>{ref}</code> : null}
          {sha ? (
            <span>
              @{" "}
              <code className={styles.code} title={sha}>
                {shortCommit(sha)}
              </code>
            </span>
          ) : null}
        </>
      );
      break;
    case "local":
      body = (
        <>
          <span>{t("settings.promptTemplates.source.local")}</span>
          {path ? <code className={styles.code}>{path}</code> : null}
        </>
      );
      break;
    default:
      unknown = true;
      body = (
        <>
          <span>{t("settings.promptTemplates.source.unknown")}</span>
          <code className={styles.code}>{rawKind}</code>
        </>
      );
  }

  return (
    <p
      className={unknown ? `${styles.provenance} ${styles.unknown}` : styles.provenance}
      data-testid={`prompt-${slotName}-provenance`}
      data-source-kind={kind}
      title={kind === "git-pinned" || kind === "local" ? (label ?? undefined) : undefined}
    >
      <span className={styles.label}>{t("settings.promptTemplates.source.label")}</span>
      <span className={styles.value}>{body}</span>
    </p>
  );
}

PromptSourceBadge.displayName = "PromptSourceBadge";
