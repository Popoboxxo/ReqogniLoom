/**
 * One requirement row inside the WorkspaceTree (extracted from RequirementList).
 *
 * Repowise finding: RequirementList's CCN came mostly from this render closure,
 * which mixes row derivation (badges, attributes) with two role-gated actions.
 * Extracting it keeps the list's job to filtering/selection; the DOM, the
 * class names and every `data-testid` are unchanged.
 */
import { useTranslation } from "react-i18next";
import { FolderPlus, X } from "lucide-react";

import { ArtifactRow } from "../shared/ArtifactRow";
import type { ArtifactRowAttribute } from "../shared/ArtifactRow";
import { getTypeBadgeAbbreviation } from "../shared/WorkspaceTree";
import { enumLabel } from "../../utils/enumLabels";
import { getWorkflowStatusLabel } from "../../utils/workflowStatus";
import { isOutdatedState } from "../../utils/outdatedStates";
import type { Requirement, UUID } from "../../types";
import styles from "./RequirementList.module.css";
import {
  formatUpdatedAt,
  reqLevelSourceLabel,
  reqTierFull,
  reqTierPrefix,
} from "./requirement-list-shared";

export interface RequirementTreeRowProps {
  req: Requirement;
  isSelected: boolean;
  /** `hasRole("editor")` resolved by the caller -- a viewer sees no actions. */
  canEdit: boolean;
  onAddToGroup?: (requirementId: string) => void;
  onRequestDelete: (id: UUID) => void;
}

export function RequirementTreeRow({
  req,
  isSelected,
  canEdit,
  onAddToGroup,
  onRequestDelete,
}: RequirementTreeRowProps): JSX.Element {
  const { t } = useTranslation();
  // Issue #807: a concise, self-explaining type label ("System") instead of
  // the cryptic abbreviation ("SR"); the spelled-out `reqType.*` text stays
  // the tooltip/aria-label.
  const typeShort = req.type ? t(`reqTypeShort.${req.type}`) : undefined;
  // P2.7: ladder display name with the `L${level}` alias as fallback.
  const tier = reqTierFull(req, t);
  // Issue #804: the SE classification a reviewer compares at a glance. Built
  // from fields the list payload already carries -- trace-link counts are not
  // part of it, so they are not shown rather than faked.
  const attributes: ArtifactRowAttribute[] = [
    {
      label: t("editor.category"),
      // #2116: `Requirement.category` is a free CharField and older rows carry
      // "Functional" while the vocabulary emits "functional"; the shared
      // registry is case-insensitive, so both resolve to the translated label
      // instead of leaking the raw value (and its `categories.Functional`
      // missing key).
      value: req.category ? enumLabel(t, "category", req.category) : null,
    },
    {
      label: t("editor.level"),
      // P2.7: prefer the workspace ladder's display name (`tier_name`); the
      // old `L${level}` alias stays the fallback. #1289: provenance is spelled
      // out so a manual override is distinguishable from every derived rule.
      value: tier ? `${tier} · ${reqLevelSourceLabel(req.level_source, t)}` : null,
    },
    {
      label: t("editor.verificationMethod"),
      // #2116: the shared registry (case-insensitive) instead of a dynamic
      // `verificationMethod.${value}` key -- a definition that emits the
      // lowercase wire value ("analysis") would otherwise miss its key and
      // print the raw token.
      value: req.verification_method
        ? enumLabel(t, "verification_method", req.verification_method)
        : null,
    },
    {
      label: t("editor.complexityFibonacci"),
      value: req.complexity_fibonacci ?? null,
    },
    {
      label: t("editor.sortUpdatedDesc"),
      value: req.updated_at ? formatUpdatedAt(req.updated_at) : null,
    },
  ];
  return (
    <div className={styles.rowWrap}>
      <div className={styles.rowMain}>
        <ArtifactRow
          id={req.uid}
          idFallback={req.id.slice(0, 8)}
          levelLabel={
            req.type
              ? reqTierPrefix(req) + (typeShort ?? getTypeBadgeAbbreviation(req.type))
              : undefined
          }
          levelTitle={
            req.type
              ? tier
                ? `${tier} · ${t(`reqType.${req.type}`)}`
                : t(`reqType.${req.type}`)
              : undefined
          }
          title={req.title || t("editor.untitled")}
          suspect={req.suspect}
          status={req.status}
          statusLabel={getWorkflowStatusLabel(req.status, t)}
          version={req.version}
          outdated={isOutdatedState(req.status)}
          attributes={attributes}
          selected={isSelected}
          testId={`req-row-${req.id}`}
        />
      </div>
      {/* Issue-#-tracked gap (RequirementEditors.test.tsx): the confirm overlay
          already exists, but nothing ever called the delete request with a
          real id -- this button is that missing trigger. stopPropagation keeps
          the click from also selecting the row (the <li> above owns
          onSelect). R2/T1: rendered conditionally, not just disabled -- a
          viewer must not find this trigger in the DOM at all. */}
      {/* G2 (spec §4.5.3): assign this row to a group without leaving the
          list. Same role gate and same stopPropagation rule as the delete
          trigger next to it -- a viewer must not find it in the DOM at all,
          and the click must not also select the row. The dialog opens on page
          level, so `aria-haspopup="dialog"` is literally true. */}
      {canEdit && onAddToGroup && (
        <button
          type="button"
          data-testid={`req-row-group-${req.id}`}
          aria-label={t("groups.addAction")}
          title={t("groups.addAction")}
          aria-haspopup="dialog"
          onClick={(e) => {
            e.stopPropagation();
            onAddToGroup(req.id);
          }}
          className={styles.groupButton}
        >
          <FolderPlus aria-hidden="true" size={14} />
        </button>
      )}
      {canEdit && (
        <button
          type="button"
          data-testid={`req-row-delete-${req.id}`}
          aria-label={t("actions.delete")}
          title={t("actions.delete")}
          onClick={(e) => {
            e.stopPropagation();
            onRequestDelete(req.id);
          }}
          className={styles.deleteButton}
        >
          <X aria-hidden="true" size={14} />
        </button>
      )}
    </div>
  );
}
