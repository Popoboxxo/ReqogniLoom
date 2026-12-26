import { describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen } from "@testing-library/react";

vi.mock("react-i18next", () => ({
  useTranslation: () => ({ t: (key: string, fallback?: string) => fallback ?? key }),
}));

import { IncludeDeletedToggle } from "./IncludeDeletedToggle";

describe("IncludeDeletedToggle", () => {
  it("M-1661: uses the include-deleted wording instead of the lifecycle term", () => {
    const onChange = vi.fn();
    render(<IncludeDeletedToggle checked={false} onChange={onChange} testIdPrefix="req-list" />);

    const input = screen.getByTestId("req-list-include-deleted");
    expect(input.closest("label")).toHaveTextContent("Show deleted");
    fireEvent.click(input);
    expect(onChange).toHaveBeenCalledWith(true);
  });
});
