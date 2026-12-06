/**
 * ARCH-L1-001 ReactFrontend — <ArtifactReferenceChip> (#2269).
 *
 * One readable chip for an `[[art:<uuid>]]` token: type badge, the artifact's
 * key (`REQ-L1-007`) and title, plus its workflow state. The token text itself
 * never appears — a chip that cannot be resolved degrades to a labelled
 * placeholder, never to a raw UUID and never to a thrown error.
 *
 * Identity vs readability: the stored token holds the UUID (globally unique,
 * stable across renames and workspace copies); this chip only *displays* the
 * key. Two workspaces may both show "REQ-042" and still point at different
 * objects — that is the intended outcome, not an ambiguity to paper over. A
 * reference that crosses the workspace boundary says so on the chip.
 *
 * Behaviour rules from the issue:
 *   - the state is part of the chip, not only of the tooltip (`approved` /
 *     `draft` / `outdated` must be distinguishable at a glance);
 *   - an `outdated`/`archived` reference is `attention`-toned with a dashed
 *     border and a `!` marker;
 *   - a broken id is a red placeholder with no UUID anywhere.
 *
 * The accessibility contract (focus stop, described-by description, real remove
 * button) lives in `<ReferenceChipShell>` and is therefore identical to the
 * glossary chip.
 */

import { useTranslation } from "react-i18next";

import { Badge } from "../shared/Badge";
import { resolveBadgeVariant } from "../../utils/statusBadge";
import { getWorkflowStatusLabel } from "../../utils/workflowStatus";
import { ReferenceChipShell } from "./ReferenceChipShell";
import styles from "./ArtifactReferenceChip.module.css";

export interface ArtifactReferenceChipProps {
  /** Artifact key (`uid`), e.g. `REQ-L1-007`. Empty when the type has no detail fetcher. */
  artifactKey?: string;
  /** Artifact title. Ignored while `unknown`/`pending` is set. */
  title?: string;
  /** Raw entity type from the resolver (`Requirement`, `ArchitectureElement`, …). */
  entityType?: string | null;
  /** Workflow state at read time (`draft`, `approved`, `outdated`, …). */
  status?: string | null;
  /**
   * Name of the workspace the reference points at, when it differs from the
   * active one. Empty when the reference is local.
   */
  foreignWorkspace?: string;
  /** The token did not resolve to a live artifact. */
  unknown?: boolean;
  /** Resolution is still in flight — a neutral, non-alarming placeholder. */
  pending?: boolean;
  /** Provided by editable fields: removes the underlying token. */
  onRemove?: () => void;
  testId?: string;
}

/** Short, translated type label; an unknown type degrades to "Artifact". */
function typeKey(entityType: string | null | undefined): string {
  const known = [
    "Requirement",
    "ArchitectureElement",
    "StakeholderNeed",
    "TestCase",
    "Adr",
    "Risk",
    "Issue",
  ];
  return entityType && known.includes(entityType)
    ? `markdown.artifactReference.type.${entityType}`
    : "markdown.artifactReference.type.unknown";
}

export function ArtifactReferenceChip({
  artifactKey = "",
  title = "",
  entityType = null,
  status = null,
  foreignWorkspace = "",
  unknown = false,
  pending = false,
  onRemove,
  testId = "artifact-reference-chip",
}: ArtifactReferenceChipProps): JSX.Element {
  const { t } = useTranslation();

  const typeLabel = unknown
    ? ""
    : pending
      ? ""
      : t(typeKey(entityType));

  const statusLabel =
    !unknown && !pending && status
      ? getWorkflowStatusLabel(status, t)
      : "";

  const outdated = /^(outdated|archived|archiviert)$/i.test(status ?? "");

  const visibleKey = unknown
    ? t("markdown.artifactReference.unknownLabel")
    : pending
      ? t("markdown.artifactReference.loadingLabel")
      : artifactKey || t("markdown.artifactReference.keyMissing");

  let ariaLabel: string;
  if (unknown) {
    ariaLabel = t("markdown.artifactReference.chipAriaUnknown");
  } else if (pending) {
    ariaLabel = t("markdown.artifactReference.chipAriaPending");
  } else if (title) {
    ariaLabel = t("markdown.artifactReference.chipAria", {
      key: artifactKey || typeLabel,
      title,
    });
  } else {
    ariaLabel = t("markdown.artifactReference.chipAriaKeyOnly", {
      key: artifactKey || typeLabel,
    });
  }

  const description = unknown
    ? ""
    : [
        title,
        statusLabel
          ? t("markdown.artifactReference.statusLabel", { status: statusLabel })
          : "",
        foreignWorkspace
          ? t("markdown.artifactReference.foreignWorkspaceTooltip", {
              workspace: foreignWorkspace,
            })
          : "",
      ]
        .filter(Boolean)
        .join(" — ");

  const dataAttributes: Record<string, string | undefined> = {
    "data-entity-type": unknown || pending ? undefined : entityType ?? undefined,
    "data-status": unknown || pending ? undefined : status ?? undefined,
    "data-unknown": unknown ? "true" : undefined,
    "data-foreign-workspace": foreignWorkspace ? "true" : undefined,
  };

  return (
    <ReferenceChipShell
      ariaLabel={ariaLabel}
      title={
        unknown
          ? t("markdown.artifactReference.unknownHint")
          : description || ariaLabel
      }
      description={description || undefined}
      tone={
        unknown
          ? "unknown"
          : pending
            ? "pending"
            : outdated
              ? "attention"
              : "neutral"
      }
      onRemove={onRemove}
      removeLabel={
        unknown
          ? t("markdown.artifactReference.removeUnknown")
          : t("markdown.artifactReference.remove", {
              key: artifactKey || typeLabel,
            })
      }
      testId={testId}
      dataAttributes={dataAttributes}
    >
      {typeLabel ? (
        <Badge
          variant="neutral"
          className={styles.type}
          testId={`${testId}-type`}
        >
          {typeLabel}
        </Badge>
      ) : null}
      <span className={styles.key}>
        {outdated ? (
          <span className={styles.outdatedMarker} aria-hidden="true">
            !
          </span>
        ) : null}
        {visibleKey}
      </span>
      {!unknown && !pending && title ? (
        <span className={styles.title}>{title}</span>
      ) : null}
      {!unknown && !pending && status && statusLabel ? (
        <span className={styles.status}>
          <Badge
            variant={resolveBadgeVariant(status)}
            dataStatus={status}
            testId={`${testId}-status`}
          >
            {statusLabel}
          </Badge>
        </span>
      ) : null}
      {!unknown && !pending && foreignWorkspace ? (
        <span className={styles.foreign}>{foreignWorkspace}</span>
      ) : null}
    </ReferenceChipShell>
  );
}

ArtifactReferenceChip.displayName = "ArtifactReferenceChip";
