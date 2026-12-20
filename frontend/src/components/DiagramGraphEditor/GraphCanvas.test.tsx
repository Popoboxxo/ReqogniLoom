/**
 * M-661 / M-931 (audit) — GraphCanvas keyboard shortcuts.
 *
 * The global Escape handler used to deselect unconditionally, so pressing
 * Escape while typing in an inspector field (or in any other input on the
 * page) threw the selection away mid-edit. Escape must only clear the canvas
 * selection when the event does not originate from a form field; the
 * Delete/Backspace handler already had that typing guard.
 *
 * React Flow is replaced by the shared xyflow stub (jsdom cannot measure a
 * real viewport) so the window-level handler is exercised for real.
 */

import { describe, expect, it, vi } from "vitest";
import { fireEvent, render } from "@testing-library/react";

vi.mock("react-i18next", () => {
  const t = (key: string, fallbackOrOptions?: string | Record<string, unknown>): string =>
    typeof fallbackOrOptions === "string" ? fallbackOrOptions : key;
  return { useTranslation: () => ({ t }) };
});

vi.mock("@xyflow/react", async () => (await import("../../test/xyflow-stub")).createXyflowStub());

import { GraphCanvas } from "./GraphCanvas";
import type { Selection } from "./constants";

function renderCanvas(selection: Selection = { kind: "node", id: "n1" }): {
  onSelect: ReturnType<typeof vi.fn>;
  onDeleteSelection: ReturnType<typeof vi.fn>;
} {
  const onSelect = vi.fn();
  const onDeleteSelection = vi.fn();
  render(
    <GraphCanvas
      nodes={[]}
      edges={[]}
      isLoading={false}
      error={null}
      selection={selection}
      onSelect={onSelect}
      editMode
      onConnectNodes={vi.fn()}
      onRenameNode={vi.fn()}
      onNodeDragStop={vi.fn()}
      onDeleteSelection={onDeleteSelection}
      onAddNode={vi.fn()}
      onAutoLayout={vi.fn()}
    />
  );
  return { onSelect, onDeleteSelection };
}

/** Run `fn` with an element of `tag` attached to the document, then clean up. */
function withAttachedElement(tag: "input" | "textarea", fn: (el: HTMLElement) => void): void {
  const el = document.createElement(tag);
  document.body.appendChild(el);
  try {
    fn(el);
  } finally {
    el.remove();
  }
}

describe("GraphCanvas keyboard shortcuts (M-661/M-931)", () => {
  it("Escape inside a form field does not drop the selection", () => {
    const { onSelect } = renderCanvas();

    withAttachedElement("input", (el) => {
      fireEvent.keyDown(el, { key: "Escape" });
    });

    expect(onSelect).not.toHaveBeenCalled();
  });

  it("Escape outside a form field clears the selection", () => {
    const { onSelect } = renderCanvas();

    fireEvent.keyDown(document.body, { key: "Escape" });

    expect(onSelect).toHaveBeenCalledWith({ kind: "none" });
  });

  it("Delete/Backspace inside a form field never deletes the selection", () => {
    const { onDeleteSelection } = renderCanvas();

    withAttachedElement("textarea", (el) => {
      fireEvent.keyDown(el, { key: "Backspace" });
    });

    expect(onDeleteSelection).not.toHaveBeenCalled();
  });
});
