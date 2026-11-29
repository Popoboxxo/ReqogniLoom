/**
 * Shared StatusBadge — single presentation of workflow/artifact status.
 *
 * req_id: REQ-L2-RF-030 (generic reusable frontend components)
 *
 * Consolidates three previously divergent implementations (issue #173):
 * - AdrForm.tsx used getStatusBadgeStyle directly (color-coded)
 * - RiskForm/IssueForm/TestCaseForm copy-pasted a neutral-gray inline style
 * - RequirementForm/NeedForm/ArchitectureForm showed no status badge at all
 *
 * Renders through the shared, token-based `<Badge>` (issue #675), so its
 * geometry is identical to `<VersionBadge>`/`<LevelBadge>` and its colour
 * comes from the single `getBadgeVariantStyle` variant map already relied on
 * by every List component (AdrList, IssueList, NeedList, RiskList,
 * TestCaseList) — a given status therefore renders identically in list and
 * detail views.
 */

import { useTranslation } from "react-i18next";

import { resolveBadgeVariant, type BadgeVariant } from "../../utils/statusBadge";
import { getWorkflowStatusLabel } from "../../utils/workflowStatus";
import { Badge } from "./Badge";

interface StatusBadgeProps {
  status: string;
  /**
   * Optional override for the rendered label. Without it the badge renders the
   * translated workflow-status label (#2116) — a raw machine value such as
   * `draft` must never be the visible text of a badge.
   */
  label?: string;
  /**
   * UI concept ch. 8.2.1: the semantic variant should come from the workflow
   * definition so that workspace-defined states are coloured deliberately
   * instead of by string match. No backend field carries it yet — passing
   * `undefined` keeps the name-based fallback in resolveBadgeVariant().
   */
  badgeVariant?: BadgeVariant | null;
  testId?: string;
}

export function StatusBadge({
  status,
  label,
  badgeVariant,
  testId = "status-badge",
}: StatusBadgeProps): JSX.Element {
  const { t } = useTranslation();
  // #2116 follow-up: the visible text is the translated label, so the raw
  // state is exposed separately as `data-status` — an assertion can then prove
  // which state is shown without pinning a slug into presentation text.
  return (
    <Badge
      variant={resolveBadgeVariant(status, badgeVariant)}
      testId={testId}
      dataStatus={status}
    >
      {label ?? getWorkflowStatusLabel(status, t)}
    </Badge>
  );
}
