/**
 * TestPlansView (#2448) — the page is the route header plus the generic table.
 *
 * The table itself is covered by the ArtifactTable suite; what this pins is
 * that the page mounts it for the right item type (the union member that did
 * not exist before) instead of silently rendering nothing.
 */
import { describe, expect, it, vi } from "vitest";
import { render, screen } from "@testing-library/react";

vi.mock("react-i18next", () => ({
  useTranslation: () => ({ t: (key: string) => key }),
}));
vi.mock("../shared/PageHeader", () => ({
  PageHeader: ({ title }: { title: string }) => <h1>{title}</h1>,
}));
vi.mock("../shared/ArtifactTable", () => ({
  ArtifactTableView: ({ itemType }: { itemType: string }) => (
    <div data-testid="artifact-table">{itemType}</div>
  ),
}));

import TestPlansView from "./TestPlansView";

describe("TestPlansView", () => {
  it("mounts the generic artifact table for TestPlan", () => {
    render(<TestPlansView />);

    expect(screen.getByTestId("artifact-table").textContent).toBe("TestPlan");
    expect(screen.getByRole("heading", { level: 1 })).toBeTruthy();
  });
});
