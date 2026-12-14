/**
 * Pure helpers shared by RequirementList and its extracted row component.
 *
 * Extracted from RequirementList.tsx (repowise finding: the component mixed
 * mapping, sorting and rendering). Nothing here changed behaviourally --
 * every function is a verbatim move, kept in one module so the list and the
 * row cannot drift apart.
 */
import type { TFunction } from "i18next";

import type { WorkspaceTreeNode } from "../shared/WorkspaceTree";
import { getTypeBadgeAbbreviation } from "../shared/WorkspaceTree";
import { compareWorkflowStatus } from "../../utils/workflowStatus";
import type { Requirement, RequirementType } from "../../types";

export function getTypeColor(type?: RequirementType): string {
  switch (type) {
    case "SyReq":
      return "var(--color-reqtype-syreq)";
    case "UseCase":
      return "var(--color-reqtype-usecase)";
    case "FeatureReq":
      return "var(--color-reqtype-featurereq)";
    default:
      return "var(--color-reqtype-default)";
  }
}

/**
 * Contrast-audit follow-up (#140/#161 blast-radius analysis): the badge below
 * used a single hardcoded `color: 'white'` for all 4 background variants
 * above. Recomputed WCAG contrast for the frozen (theme-independent) reqtype
 * palette found white only clears AA on `-default` (gray-600, 7.53:1) --
 * `-syreq`/`-usecase`/`-featurereq` measure 2.54:1/3.96:1/2.15:1 with white,
 * all under the 4.5:1 floor, but clear it with black (8.29:1/5.31:1/9.78:1).
 * Hence a companion text-color lookup instead of a static value.
 */
export function getTypeTextColor(type?: RequirementType): string {
  switch (type) {
    case "SyReq":
      return "var(--color-reqtype-syreq-text)";
    case "UseCase":
      return "var(--color-reqtype-usecase-text)";
    case "FeatureReq":
      return "var(--color-reqtype-featurereq-text)";
    default:
      return "var(--color-reqtype-default-text)";
  }
}

/**
 * P2.7 -- the requirement's tier display name.
 *
 * `tier_name` is the resolved label of the workspace ladder and is preferred
 * whenever present; `L${level}` stays the permanent fallback alias for rows
 * whose ladder lookup was unavailable (`tier_name: null`).
 */
export function reqTierFull(req: Requirement, t: TFunction): string | undefined {
  if (req.tier_name) return req.tier_name;
  return req.level != null ? t(`reqLevel.L${req.level}`) : undefined;
}

/**
 * Short form used inside the type badge ("<tier> <type>"): the ladder name when
 * available, otherwise the compact `L{n}` alias. No `t()` call is needed for
 * the fallback -- the alias is language-independent.
 */
export function reqTierPrefix(req: Requirement): string {
  const short = req.tier_name ?? (req.level != null ? `L${req.level}` : "");
  return short ? `${short} ` : "";
}

/**
 * Provenance label for the tier (P2.7 / V6). The backend's `level_source`
 * distinguishes manual overrides from the three derivation rules; a legacy
 * `derived` keeps the pre-P2 wording and an unknown/absent value falls back to
 * "derived" exactly as before.
 */
export function reqLevelSourceLabel(source: Requirement["level_source"], t: TFunction): string {
  switch (source) {
    case "manual":
      return t("reqLevel.manual");
    case "derived_allocation":
      return t("reqLevel.derivedAllocation");
    case "derived_hierarchy":
      return t("reqLevel.derivedHierarchy");
    case "derived_type":
      return t("reqLevel.derivedType");
    case "unresolved":
      return t("reqLevel.unresolved");
    case "derived":
    default:
      return t("reqLevel.derived");
  }
}

/**
 * Map a Requirement to a WorkspaceTreeNode with optional parent hierarchy.
 */
export function reqToNode(
  req: Requirement,
  typeLabel?: string,
  levelLabel?: string,
  typeShort?: string
): WorkspaceTreeNode {
  const badge = req.type
    ? {
        text: reqTierPrefix(req) + (typeShort ?? getTypeBadgeAbbreviation(req.type)),
        bg: getTypeColor(req.type),
        color: getTypeTextColor(req.type),
        title: levelLabel ? `${levelLabel} · ${typeLabel ?? ""}` : typeLabel,
      }
    : undefined;
  return {
    id: req.id,
    // The suspect flag is not part of the tree-label contract: this tree is
    // always rendered through `renderRow` (see below), so `name` is used only
    // for search matching. The visible suspect marker lives on the row itself
    // (<ArtifactRow suspect>, #1092), never as an emoji in this string.
    name: req.title || "Untitled",
    parentId: req.parent_id ?? null,
    badge,
  };
}

/** Local date (no time) for the row's "Last updated" attribute (issue #804). */
export function formatUpdatedAt(iso: string): string {
  const date = new Date(iso);
  return Number.isNaN(date.getTime()) ? iso : date.toLocaleDateString();
}

export type ReqSortKey = "default" | "title" | "status" | "updated";

/**
 * Persistence guard for the session-stored sort key (`usePersistedListState`'s
 * `options.validate`): a stored JSON string passes the hook's derived `typeof`
 * shape check no matter its value, so a foreign string (e.g. left over from an
 * older build with a renamed sort option) would be adopted as the active sort
 * key -- matching no option in the sort select. The union above is the domain
 * contract; anything outside it falls back to the "default" initial value.
 */
export function isReqSortKey(value: unknown): value is ReqSortKey {
  return value === "default" || value === "title" || value === "status" || value === "updated";
}

export function sortRequirements(list: Requirement[], sortKey: ReqSortKey): Requirement[] {
  const sorted = [...list];
  switch (sortKey) {
    case "title":
      sorted.sort((a, b) => a.title.localeCompare(b.title));
      break;
    case "status":
      sorted.sort(
        (a, b) => compareWorkflowStatus(a.status, b.status) || a.title.localeCompare(b.title)
      );
      break;
    case "updated":
      sorted.sort((a, b) => b.updated_at.localeCompare(a.updated_at));
      break;
    default:
      break;
  }
  return sorted;
}
