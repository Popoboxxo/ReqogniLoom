/**
 * buildActiveChips (#repowise split) -- pure derivation, tested without mounting
 * RequirementList.
 */
import { describe, expect, it, vi } from "vitest";
import type { TFunction } from "i18next";

import { buildActiveChips, type ActiveChipInput } from "./requirement-list-chips";

const t = ((key: string, options?: Record<string, unknown>) =>
  options?.value ? `${key}:${String(options.value)}` : key) as unknown as TFunction;

function input(overrides: Partial<ActiveChipInput> = {}): ActiveChipInput {
  return {
    t,
    listSearch: "",
    categoryFilter: "",
    statusFilter: "",
    allocation: "all",
    level: "all",
    filterExpression: "",
    onClearSearch: vi.fn(),
    onClearCategory: vi.fn(),
    onClearStatus: vi.fn(),
    onClearAllocation: vi.fn(),
    onClearLevel: vi.fn(),
    onClearFilterExpression: vi.fn(),
    ...overrides,
  };
}

describe("buildActiveChips", () => {
  it("returns no chip when nothing is filtered", () => {
    expect(buildActiveChips(input())).toEqual([]);
  });

  it("keeps the historical chip order and one chip per filter", () => {
    const chips = buildActiveChips(
      input({
        listSearch: "abc",
        categoryFilter: "functional",
        statusFilter: "draft",
        allocation: "allocated",
        level: "2",
        filterExpression: "title=abc",
      })
    );

    expect(chips.map((chip) => chip.id)).toEqual([
      "search",
      "category",
      "status",
      "allocation",
      "level",
      "expression",
    ]);
  });

  it("removes exactly the filter its chip belongs to", () => {
    const onClearStatus = vi.fn();
    const chips = buildActiveChips(input({ statusFilter: "draft", onClearStatus }));

    chips[0].onRemove();

    expect(onClearStatus).toHaveBeenCalledTimes(1);
  });
});
