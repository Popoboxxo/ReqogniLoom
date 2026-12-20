/**
 * GlossaryTermList — #M-396: the selectable region is a role="button" region
 * that must NOT contain the row action buttons (a button role makes its
 * descendants presentational).
 */
import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import type { GlossaryTerm } from "../../types";
import { GlossaryTermList } from "./GlossaryTermList";

vi.mock("react-i18next", () => ({
  useTranslation: () => ({
    t: (key: string, second?: unknown): string =>
      typeof second === "string" ? second : key,
  }),
}));

const TERM: GlossaryTerm = {
  id: "term-1",
  global_uuid: "artifact-term-1",
  workspace_id: "ws-1",
  term: "Requirement",
  definition: "A documented need.",
  synonyms: [],
};

function renderList(selectedId: string | null = null) {
  const onSelect = vi.fn();
  const onEdit = vi.fn();
  const onDelete = vi.fn();
  render(
    <GlossaryTermList
      terms={[TERM]}
      selectedId={selectedId}
      onSelect={onSelect}
      onEdit={onEdit}
      onDelete={onDelete}
    />
  );
  return { onSelect, onEdit, onDelete };
}

describe("GlossaryTermList", () => {
  it("keeps the row actions outside the selectable button region (#M-396)", () => {
    renderList();

    const edit = screen.getByTestId("glossary-edit-term-1");
    const remove = screen.getByTestId("glossary-delete-term-1");
    expect(edit.closest('[role="button"]')).toBeNull();
    expect(remove.closest('[role="button"]')).toBeNull();
  });

  it("selects the term from the keyboard-operable region and announces the selection (#M-396)", () => {
    const { onSelect } = renderList("term-1");

    const select = screen.getByTestId("glossary-row-term-1");
    expect(select).toHaveAttribute("role", "button");
    expect(select).toHaveAttribute("aria-pressed", "true");

    fireEvent.click(select);
    expect(onSelect).toHaveBeenCalledWith(TERM);

    fireEvent.keyDown(select, { key: "Enter" });
    expect(onSelect).toHaveBeenCalledTimes(2);
  });
});
