import { describe, expect, it, vi } from "vitest";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import { FilterExpressionField } from "./FilterExpressionField";

const validate = vi.fn();
const capabilities = vi.fn();

vi.mock("../../../api/filters", () => ({
  filtersApi: {
    validate: (...args: unknown[]) => validate(...args),
    capabilities: (...args: unknown[]) => capabilities(...args),
  },
}));

vi.mock("react-i18next", () => ({
  useTranslation: () => ({
    t: (key: string, options?: { position?: number }) =>
      options?.position !== undefined ? `${key} ${options.position}` : key,
  }),
}));

const CAPABILITIES = {
  item_type: "Requirement",
  dialect: "cel@1",
  dialects: [],
  limits: { max_expression_length: 512, max_depth: 8, max_terms: 50 },
  fields: [
    { name: "title", type: "text", kind: "core", operators: ["==", "contains"], values: [] },
    {
      name: "status",
      type: "enum",
      kind: "core",
      operators: ["==", "!=", "in"],
      values: [
        { value: "draft", label: "draft" },
        { value: "proposed", label: "proposed" },
      ],
    },
    {
      name: "owner",
      type: "actor",
      kind: "core",
      operators: ["==", "!=", "in"],
      values: [
        { value: "me", label: "me", id: "a-1" },
        { value: "Alice Anderson", label: "Alice Anderson", id: "a-1" },
      ],
    },
  ],
};

function setup(onCommit = vi.fn()) {
  validate.mockResolvedValue({ valid: true, issues: [] });
  capabilities.mockResolvedValue(CAPABILITIES);
  render(
    <FilterExpressionField
      workspaceId="ws-1"
      value=""
      onCommit={onCommit}
      testIdPrefix="req-list"
      itemType="Requirement"
    />
  );
  return { input: screen.getByTestId("req-list-filter-expression"), onCommit };
}

describe("FilterExpressionField (#2224)", () => {
  it("shows the server's typed issue at its position and blocks the commit", async () => {
    capabilities.mockResolvedValue(CAPABILITIES);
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
        itemType="Requirement"
      />
    );
    const input = screen.getByTestId("req-list-filter-expression");
    await userEvent.type(input, 'nope == "x"');
    const error = await screen.findByTestId("req-list-filter-error");
    expect(error).toHaveTextContent("Unknown field 'nope'");
    // 0-based position 4 -> character 5 for humans.
    expect(error).toHaveTextContent("editor.filterErrorPosition 5");
    expect(input).toHaveAttribute("aria-invalid", "true");

    await userEvent.type(input, "{Enter}");
    expect(onCommit).not.toHaveBeenCalled();
  });

  it("commits a valid expression on Enter", async () => {
    const { input, onCommit } = setup();
    await userEvent.type(input, 'title == "x"');
    await waitFor(() => expect(validate).toHaveBeenCalled());
    // A finished comparison leaves no completion context, so the popup is
    // already closed and Enter means "commit" rather than "accept".
    expect(screen.queryByRole("listbox")).not.toBeInTheDocument();
    await userEvent.type(input, "{Enter}");
    expect(onCommit).toHaveBeenCalledWith('title == "x"');
  });

  it("does not call the server for an empty expression", async () => {
    validate.mockClear();
    capabilities.mockResolvedValue(CAPABILITIES);
    render(
      <FilterExpressionField
        workspaceId="ws-1"
        value=""
        onCommit={() => undefined}
        testIdPrefix="req-list"
        itemType="Requirement"
      />
    );
    await new Promise((resolve) => window.setTimeout(resolve, 500));
    expect(validate).not.toHaveBeenCalled();
  });
});

describe("FilterExpressionField completion (#2477)", () => {
  it("is an ARIA combobox that is collapsed until something is typed", async () => {
    const { input } = setup();
    await waitFor(() => expect(capabilities).toHaveBeenCalledWith("ws-1", "Requirement"));
    expect(input).toHaveAttribute("role", "combobox");
    expect(input).toHaveAttribute("aria-expanded", "false");
    expect(input).toHaveAttribute("aria-autocomplete", "list");
    expect(screen.queryByRole("listbox")).not.toBeInTheDocument();
  });

  it("suggests field names while typing, without any trigger character", async () => {
    const { input } = setup();
    await waitFor(() => expect(capabilities).toHaveBeenCalled());
    await userEvent.type(input, "ow");
    const listbox = await screen.findByTestId("req-list-filter-suggestions");
    expect(listbox).toHaveAttribute("role", "listbox");
    expect(
      screen.getByTestId("req-list-filter-suggestion-owner")
    ).toBeInTheDocument();
    expect(input).toHaveAttribute("aria-expanded", "true");
    expect(input).toHaveAttribute("aria-activedescendant");
  });

  it("inserts the highlighted field with Enter and then offers its operators", async () => {
    const { input } = setup();
    await waitFor(() => expect(capabilities).toHaveBeenCalled());
    await userEvent.type(input, "stat");
    await screen.findByTestId("req-list-filter-suggestion-status");
    await userEvent.keyboard("{Enter}");
    await waitFor(() => expect(input).toHaveValue("status "));
    expect(
      await screen.findByTestId("req-list-filter-suggestion-==")
    ).toBeInTheDocument();
  });

  it("suggests the workspace actor set including 'me' for a user field", async () => {
    const { input } = setup();
    await waitFor(() => expect(capabilities).toHaveBeenCalled());
    await userEvent.type(input, 'owner == "');
    expect(await screen.findByTestId("req-list-filter-suggestion-me")).toBeInTheDocument();
    expect(
      screen.getByTestId("req-list-filter-suggestion-Alice Anderson")
    ).toBeInTheDocument();
  });

  it("moves the active option with the arrow keys", async () => {
    const { input } = setup();
    await waitFor(() => expect(capabilities).toHaveBeenCalled());
    await userEvent.type(input, 'status == "');
    const first = await screen.findByTestId("req-list-filter-suggestion-draft");
    expect(first).toHaveAttribute("aria-selected", "true");
    await userEvent.keyboard("{ArrowDown}");
    expect(
      screen.getByTestId("req-list-filter-suggestion-proposed")
    ).toHaveAttribute("aria-selected", "true");
    expect(first).toHaveAttribute("aria-selected", "false");
  });

  it("closes the popup on Escape without clearing the draft", async () => {
    const { input } = setup();
    await waitFor(() => expect(capabilities).toHaveBeenCalled());
    await userEvent.type(input, "stat");
    await screen.findByTestId("req-list-filter-suggestions");
    await userEvent.keyboard("{Escape}");
    await waitFor(() =>
      expect(screen.queryByRole("listbox")).not.toBeInTheDocument()
    );
    expect(input).toHaveValue("stat");
  });

  it("stays usable when the capability request fails", async () => {
    validate.mockResolvedValue({ valid: true, issues: [] });
    capabilities.mockRejectedValue(new Error("boom"));
    const onCommit = vi.fn();
    render(
      <FilterExpressionField
        workspaceId="ws-1"
        value=""
        onCommit={onCommit}
        testIdPrefix="req-list"
        itemType="Requirement"
      />
    );
    const input = screen.getByTestId("req-list-filter-expression");
    await userEvent.type(input, 'title == "x"');
    await waitFor(() => expect(validate).toHaveBeenCalled());
    expect(screen.queryByRole("listbox")).not.toBeInTheDocument();
    await userEvent.type(input, "{Enter}");
    expect(onCommit).toHaveBeenCalledWith('title == "x"');
  });
});
