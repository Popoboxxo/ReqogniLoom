import { describe, expect, it, vi } from "vitest";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import { FilterExpressionField } from "./FilterExpressionField";

const validate = vi.fn();

vi.mock("../../../api/filters", () => ({
  filtersApi: {
    validate: (...args: unknown[]) => validate(...args),
  },
}));

vi.mock("react-i18next", () => ({
  useTranslation: () => ({
    t: (key: string, options?: { position?: number }) =>
      options?.position !== undefined ? `${key} ${options.position}` : key,
  }),
}));

describe("FilterExpressionField (#2224)", () => {
  it("shows the server's typed issue at its position and blocks the commit", async () => {
    validate.mockResolvedValue({
      valid: false,
      issues: [
        {
          code: "FILTER_UNKNOWN_FIELD",
          message: "Unknown field 'nope'",
          position: 4,
          length: 4,
        },
      ],
    });
    const onCommit = vi.fn();
    render(
      <FilterExpressionField
        workspaceId="ws-1"
        value=""
        onCommit={onCommit}
        testIdPrefix="req-list"
      />,
    );
    const input = screen.getByTestId("req-list-filter-expression");
    await userEvent.type(input, 'nope == "x"');
    const error = await screen.findByTestId("req-list-filter-error");
    expect(error).toHaveTextContent("Unknown field 'nope'");
    // 0-based position 4 -> character 5 for humans.
    expect(error).toHaveTextContent("editor.filterErrorPosition 5");
    expect(input).toHaveAttribute("aria-invalid", "true");

    await userEvent.keyboard("{Enter}");
    expect(onCommit).not.toHaveBeenCalled();
  });

  it("commits a valid expression on Enter", async () => {
    validate.mockResolvedValue({ valid: true, issues: [] });
    const onCommit = vi.fn();
    render(
      <FilterExpressionField
        workspaceId="ws-1"
        value=""
        onCommit={onCommit}
        testIdPrefix="req-list"
      />,
    );
    const input = screen.getByTestId("req-list-filter-expression");
    await userEvent.type(input, 'title == "x"');
    await waitFor(() => expect(validate).toHaveBeenCalled());
    await userEvent.keyboard("{Enter}");
    expect(onCommit).toHaveBeenCalledWith('title == "x"');
  });

  it("does not call the server for an empty expression", async () => {
    validate.mockClear();
    render(
      <FilterExpressionField
        workspaceId="ws-1"
        value=""
        onCommit={() => undefined}
        testIdPrefix="req-list"
      />,
    );
    await new Promise((resolve) => window.setTimeout(resolve, 500));
    expect(validate).not.toHaveBeenCalled();
  });
});
