/**
 * ChangeRequestsListPage (#2449) — the missing index over the existing detail.
 *
 * Pins two things: the generic table is mounted for `ChangeRequest`, and a row
 * opens the already existing detail route (the whole point of the page).
 */
import { describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen } from "@testing-library/react";

const navigateMock = vi.fn();

vi.mock("react-router-dom", async (importOriginal) => ({
  ...(await importOriginal<typeof import("react-router-dom")>()),
  useNavigate: () => navigateMock,
}));
vi.mock("react-i18next", () => ({
  useTranslation: () => ({ t: (key: string) => key }),
}));
vi.mock("../shared/PageHeader", () => ({
  PageHeader: ({ title }: { title: string }) => <h1>{title}</h1>,
}));
vi.mock("../shared/ArtifactTable", () => ({
  ArtifactTableView: ({
    itemType,
    onOpenRow,
  }: {
    itemType: string;
    onOpenRow?: (row: { id: string }) => void;
  }) => (
    <button data-testid="open-row" onClick={() => onOpenRow?.({ id: "cr-1" })}>
      {itemType}
    </button>
  ),
}));

import { ChangeRequestsListPage } from "./ChangeRequestsListPage";

describe("ChangeRequestsListPage", () => {
  it("mounts the ChangeRequest table and opens the detail route on a row", () => {
    navigateMock.mockClear();
    render(<ChangeRequestsListPage />);

    const row = screen.getByTestId("open-row");
    expect(row.textContent).toBe("ChangeRequest");

    fireEvent.click(row);

    expect(navigateMock).toHaveBeenCalledWith("/change-requests/cr-1");
  });
});
