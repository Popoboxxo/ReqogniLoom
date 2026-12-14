/**
 * Pure derivation of the active-filter chips for RequirementList.
 *
 * Extracted from the RequirementList function body (repowise finding:
 * the component carried one `if` per filter, all of it pure). Keeping it in
 * its own module makes the chip labels testable without mounting the list.
 *
 * Every label is byte-identical to the inline version it replaces.
 */
import type { TFunction } from "i18next";

import { enumLabel } from "../../utils/enumLabels";
import { getWorkflowStatusLabel } from "../../utils/workflowStatus";
import type {
  RequirementAllocationFilter,
  RequirementLevelFilter,
} from "./useRequirementData";

export interface ActiveChip {
  id: string;
  label: string;
  onRemove: () => void;
}

export interface ActiveChipInput {
  t: TFunction;
  listSearch: string;
  categoryFilter: string;
  statusFilter: string;
  allocation: RequirementAllocationFilter;
  level: RequirementLevelFilter;
  filterExpression: string;
  onClearSearch: () => void;
  onClearCategory: () => void;
  onClearStatus: () => void;
  onClearAllocation: () => void;
  onClearLevel: () => void;
  onClearFilterExpression: () => void;
}

/** One chip per active filter, in the historical order (search first). */
export function buildActiveChips({
  t,
  listSearch,
  categoryFilter,
  statusFilter,
  allocation,
  level,
  filterExpression,
  onClearSearch,
  onClearCategory,
  onClearStatus,
  onClearAllocation,
  onClearLevel,
  onClearFilterExpression,
}: ActiveChipInput): ActiveChip[] {
  const chips: ActiveChip[] = [];
  if (listSearch) {
    chips.push({
      id: "search",
      label: t("editor.chipSearch", { value: listSearch }),
      onRemove: onClearSearch,
    });
  }
  if (categoryFilter) {
    chips.push({
      id: "category",
      label: `${t("editor.chipCategory")}: ${enumLabel(t, "category", categoryFilter)}`,
      onRemove: onClearCategory,
    });
  }
  if (statusFilter) {
    chips.push({
      id: "status",
      label: `${t("editor.chipStatus")}: ${getWorkflowStatusLabel(statusFilter, t)}`,
      onRemove: onClearStatus,
    });
  }
  if (allocation !== "all") {
    chips.push({
      id: "allocation",
      label: `${t("editor.chipAllocation")}: ${t(
        allocation === "allocated" ? "editor.allocated" : "editor.unallocated"
      )}`,
      onRemove: onClearAllocation,
    });
  }
  if (level !== "all") {
    chips.push({
      id: "level",
      label: `${t("editor.chipLevel")}: ${t(`reqLevel.L${level}`)}`,
      onRemove: onClearLevel,
    });
  }
  if (filterExpression) {
    chips.push({
      id: "expression",
      label: `${t("editor.chipFilter")}: ${filterExpression}`,
      onRemove: onClearFilterExpression,
    });
  }
  return chips;
}
