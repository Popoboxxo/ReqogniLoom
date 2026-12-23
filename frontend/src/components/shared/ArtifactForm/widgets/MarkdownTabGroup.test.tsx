/**
 * MarkdownTabGroup: the E2E selector contract of the description editor.
 *
 * The editor inside is a CodeMirror `contenteditable` with no form value
 * (#2267), so reaction-rules.spec.ts scopes by the widget's stable testid and
 * reads the value from its single `role=textbox`. This pins that contract: one
 * textbox per active field, always showing that field's bound value.
 */
import { fireEvent, render, screen, within } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import type { AttributeSpec } from "../../../../api/attribute-definitions";
import { MarkdownTabGroup } from "./MarkdownTabGroup";

vi.mock("react-i18next", () => ({
  useTranslation: () => ({
    t: (key: string) => key,
    i18n: { language: "de" },
  }),
}));

// MarkdownPreview calls `useWorkspace()` unconditionally (same mock as
// src/test/ArtifactFormWidgets.test.tsx).
vi.mock("../../../../context/WorkspaceContext", () => ({
  useWorkspace: () => ({ activeWorkspace: { id: "ws-001", name: "WS" }, workspaces: [] }),
  useOptionalWorkspace: () => ({ activeWorkspace: { id: "ws-001", name: "WS" }, workspaces: [] }),
}));

function widgetSpec(over: Partial<AttributeSpec>): AttributeSpec {
  return {
    name: "w",
    kind: "core",
    type: "widget",
    widget_key: null,
    fields: [],
    options: [],
    required: false,
    visible: true,
    locked: false,
    editable: true,
    section: "general",
    order: 0,
    label: { de: "W", en: "W" },
    help_text: { de: "", en: "" },
    default: null,
    validation: {},
    ai_elicit: false,
    export: false,
    audience: "basic",
    ...over,
  };
}

function renderWidget(fields: string[], values: Record<string, unknown>): void {
  render(
    <MarkdownTabGroup
      attribute={widgetSpec({
        name: "description_editor",
        widget_key: "markdown_tab_group",
        fields,
      })}
      values={values}
      onChange={vi.fn()}
      disabled={false}
      testId="artifact-widget-description_editor"
    />
  );
}

describe("MarkdownTabGroup editor contract", () => {
  it("renders the bound value in a single textbox inside the widget testid", () => {
    renderWidget(["description"], { description: "computed-by-reaction-rule" });

    const widget = screen.getByTestId("artifact-widget-description_editor");
    const textboxes = within(widget).getAllByRole("textbox");
    expect(textboxes).toHaveLength(1);
    expect(textboxes[0].textContent).toBe("computed-by-reaction-rule");
  });

  it("shows the active tab's value", () => {
    renderWidget(["description", "context"], { description: "d", context: "c" });

    const widget = screen.getByTestId("artifact-widget-description_editor");
    expect(within(widget).getByRole("textbox").textContent).toBe("d");

    fireEvent.click(screen.getByTestId("artifact-widget-description_editor-tab-context"));

    expect(within(widget).getByRole("textbox").textContent).toBe("c");
  });
});
