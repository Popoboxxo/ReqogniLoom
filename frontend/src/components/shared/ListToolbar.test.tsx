import { describe, expect, it, vi } from "vitest";
import { render, screen } from "@testing-library/react";

vi.mock("react-i18next", () => ({
  useTranslation: () => ({ t: (key: string) => key }),
}));

import { ListToolbar } from "./ListToolbar";

describe("ListToolbar", () => {
  it("M-1658: falls back to a translation key when no placeholder is passed", () => {
    render(<ListToolbar testIdPrefix="items" searchValue="" onSearchChange={vi.fn()} />);
    expect(screen.getByTestId("items-search-input")).toHaveAttribute(
      "aria-label",
      "listToolbar.searchLabel"
    );
  });
});
