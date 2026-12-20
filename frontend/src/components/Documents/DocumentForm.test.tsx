/**
 * DocumentForm regressions for the MEDIUM audit sweep (#2519).
 *
 * M-337: the form must re-seed its state when the `document` prop changes.
 * M-342: a change reason alone must not enable Save / produce a reason-only
 * PATCH.
 */

import { describe, it, expect, vi } from "vitest";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import "../../i18n/index";

// The form only needs the body control's value/onChange contract here.
vi.mock("../shared/MarkdownField/MarkdownField", () => ({
  MarkdownField: ({
    value,
    onChange,
  }: {
    value: string;
    onChange: (next: string) => void;
  }): JSX.Element => (
    <textarea
      data-testid="markdown-field"
      value={value}
      onChange={(event) => onChange(event.target.value)}
    />
  ),
}));

import { DocumentForm } from "./DocumentForm";
import type { Document } from "../../types";

function makeDocument(overrides: Partial<Document> = {}): Document {
  return {
    id: "doc-1",
    workspace_id: "ws-1",
    artifact_id: "art-1",
    uid: "DOC-001",
    title: "Architecture guide",
    kind: "Guide",
    description: "How the system is put together.",
    body: "First chapter.",
    doc_date: "2026-11-02",
    frozen_at: null,
    frozen_fields: [],
    status: "Entwurf",
    version: 4,
    created_at: "2026-11-02T00:00:00Z",
    updated_at: "2026-11-02T00:00:00Z",
    ...overrides,
  };
}

function renderForm(document: Document, onSave = vi.fn()): ReturnType<typeof render> {
  return render(
    <DocumentForm
      document={document}
      isSaving={false}
      error={null}
      onSave={onSave}
      onCancel={() => {}}
    />
  );
}

describe("DocumentForm", () => {
  it("M-337: re-seeds the fields when the document prop changes", () => {
    const { rerender } = renderForm(makeDocument());
    expect(screen.getByTestId("document-edit-title")).toHaveValue("Architecture guide");

    rerender(
      <DocumentForm
        document={makeDocument({ title: "Renamed guide", description: "New purpose." })}
        isSaving={false}
        error={null}
        onSave={() => {}}
        onCancel={() => {}}
      />
    );

    expect(screen.getByTestId("document-edit-title")).toHaveValue("Renamed guide");
    expect(screen.getByTestId("document-edit-description")).toHaveValue("New purpose.");
  });

  it("M-342: a change reason alone does not enable Save", async () => {
    const user = userEvent.setup();
    const onSave = vi.fn();
    renderForm(makeDocument(), onSave);

    const save = screen.getByTestId("document-save");
    expect(save).toBeDisabled();

    await user.type(screen.getByTestId("document-edit-change-reason"), "Needs review");

    expect(save).toBeDisabled();
    expect(onSave).not.toHaveBeenCalled();
  });

  it("M-342: a field change plus reason is saved together", async () => {
    const user = userEvent.setup();
    const onSave = vi.fn();
    renderForm(makeDocument(), onSave);

    await user.type(screen.getByTestId("document-edit-change-reason"), "Needs review");
    await user.clear(screen.getByTestId("document-edit-title"));
    await user.type(screen.getByTestId("document-edit-title"), "Better title");

    const save = screen.getByTestId("document-save");
    expect(save).toBeEnabled();
    await user.click(save);

    expect(onSave).toHaveBeenCalledWith({
      title: "Better title",
      change_reason: "Needs review",
    });
  });
});
