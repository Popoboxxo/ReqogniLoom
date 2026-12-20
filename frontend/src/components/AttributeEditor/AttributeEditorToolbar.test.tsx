/**
 * AttributeEditorToolbar.test.tsx — accessible names of the toolbar controls
 * (M-692: the view-mode group was labelled with one of its options, M-693: the
 * new-section input had no accessible name).
 */

import { describe, it, expect, vi } from "vitest";
import { render, screen } from "@testing-library/react";

import { AttributeEditorToolbar, type AttributeEditorToolbarProps } from "./AttributeEditorToolbar";
import type { UseAttributeDefinitionDraftResult } from "./use-attribute-definition-draft";

vi.mock("react-i18next", () => ({
  useTranslation: () => ({ t: (key: string) => key }),
}));

// The toolbar reads only these three fields from the draft.
const DRAFT = {
  isDirty: false,
  saving: false,
  isCustomized: false,
} as unknown as UseAttributeDefinitionDraftResult;

function renderToolbar(overrides: Partial<AttributeEditorToolbarProps> = {}): void {
  render(
    <AttributeEditorToolbar
      draft={DRAFT}
      isGlobal={false}
      isAdmin
      itemType="Requirement"
      onSelectItemType={vi.fn()}
      preset="standard"
      onPresetChange={vi.fn()}
      viewMode="list"
      onViewMode={vi.fn()}
      showLayout={false}
      onToggleLayout={vi.fn()}
      onExport={vi.fn()}
      onImportFileSelected={vi.fn()}
      onAddFromCatalog={vi.fn()}
      newSection={null}
      onNewSectionChange={vi.fn()}
      onStartNewSection={vi.fn()}
      onSectionNameKeyDown={vi.fn()}
      onReset={vi.fn()}
      onSave={vi.fn()}
      {...overrides}
    />
  );
}

describe("AttributeEditorToolbar accessible names", () => {
  it("labels the view-mode toggle group with a group name, not one of its options", () => {
    renderToolbar();
    expect(screen.getByRole("group", { name: "attributes.viewMode.group" })).toBeTruthy();
  });

  it("gives the new-section input an accessible name", () => {
    renderToolbar({ newSection: "" });
    expect(screen.getByTestId("attribute-editor-new-section-name")).toHaveAccessibleName(
      "attributes.newSectionName"
    );
  });
});
