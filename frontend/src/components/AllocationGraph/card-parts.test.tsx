/**
 * P5 Task 5.2 — card actions render only when they can act.
 *
 * The collapse/allocate buttons are driven by optional callbacks injected by
 * `AllocationGraph`; rendering them without the callback produced a dead
 * control. These tests pin that an absent callback hides its button and that a
 * present one is wired through.
 */

import { describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen } from "@testing-library/react";

import type { AllocationCardData } from "./types";
import { CardActions } from "./card-parts";
import { defaultCardFieldConfig } from "./cardFields";

vi.mock("react-i18next", () => ({
  useTranslation: () => ({ t: (key: string) => key }),
}));

function data(overrides: Partial<AllocationCardData> = {}): AllocationCardData {
  return {
    row: {
      kind: "requirement",
      id: "r1",
      artifact_id: "art-r1",
      parent_id: null,
      sort_key: null,
      title: "Bremsdruck regeln",
      allocated_to: null,
    },
    kind: "requirement",
    dimmed: false,
    unallocated: true,
    frozen: false,
    collapsed: false,
    descendantCount: 0,
    hiddenDescendantCount: 0,
    depth: 0,
    editMode: false,
    cardFields: defaultCardFieldConfig("requirement"),
    allocationCount: 0,
    selected: false,
    ...overrides,
  };
}

describe("CardActions", () => {
  it("renders no collapse button when the collapse callback is missing", () => {
    render(<CardActions nodeId="r1" data={data({ descendantCount: 3 })} />);

    expect(screen.queryByTestId("card-collapse-r1")).not.toBeInTheDocument();
  });

  it("renders no allocate button when the allocator callback is missing", () => {
    render(<CardActions nodeId="r1" data={data({ editMode: true })} />);

    expect(screen.queryByTestId("card-allocate-r1")).not.toBeInTheDocument();
  });

  it("wires both callbacks when they are provided", () => {
    const onToggleCollapse = vi.fn();
    const onOpenAllocator = vi.fn();
    const cardData = data({
      descendantCount: 2,
      editMode: true,
      onToggleCollapse,
      onOpenAllocator,
    });
    render(<CardActions nodeId="r1" data={cardData} />);

    fireEvent.click(screen.getByTestId("card-collapse-r1"));
    fireEvent.click(screen.getByTestId("card-allocate-r1"));

    expect(onToggleCollapse).toHaveBeenCalledWith("r1");
    expect(onOpenAllocator).toHaveBeenCalledWith(cardData.row);
  });
});
