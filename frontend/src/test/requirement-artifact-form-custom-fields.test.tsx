/**
 * Requirement adapter (SPEC-reaction-rules 6.4): the sibling
 * `CustomFieldsEditor` draft is written into the PATCH after the shared form
 * stripped its own payload, so the adapter must filter it against the resolved
 * attribute definition itself.
 *
 * `ArtifactForm` is replaced by a probe that invokes the adapter's `onSave`
 * with a controlled value bag, definition and draft: the assertion is about the
 * PATCH the adapter builds, not about form rendering (that is covered by
 * `artifact-form-reaction-rules.test.tsx`).
 */

import { describe, expect, it, vi, beforeEach } from "vitest";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

vi.mock("../context/WorkspaceContext", () => ({
  useWorkspace: () => ({ activeWorkspace: { id: "ws-1", preset: "standard" } }),
  useOptionalWorkspace: () => ({ activeWorkspace: { id: "ws-1", preset: "standard" } }),
}));

vi.mock("../queries/quality", () => ({
  useQualityBadge: () => ({ latest: null, stale: false, open: false, toggle: vi.fn() }),
}));

vi.mock("../api/requirements", () => ({
  requirementsApi: { update: vi.fn() },
}));

const { SAVE_ATTRIBUTES } = vi.hoisted(() => ({
  SAVE_ATTRIBUTES: [
    // Extended, server-derived: must never reach the payload.
    { name: "severity_ext", kind: "extended", editable: "automation", type: "text" },
    // Ordinary custom field: must survive.
    { name: "note", kind: "extended", editable: true, type: "text" },
  ],
}));

vi.mock("../components/shared/ArtifactForm", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../components/shared/ArtifactForm")>();
  return {
    ...actual,
    ArtifactForm: (props: {
      onSave: (
        values: Record<string, unknown>,
        context: { attributes: Array<Record<string, unknown>> }
      ) => Promise<unknown>;
    }) => (
      <button
        type="button"
        data-testid="invoke-save"
        onClick={() =>
          void props.onSave(
            { title: "T", custom_fields: { severity_ext: "auto", note: "kept" } },
            { attributes: SAVE_ATTRIBUTES }
          )
        }
      >
        save
      </button>
    ),
  };
});

import { requirementsApi } from "../api/requirements";
import { RequirementArtifactForm } from "../components/RequirementEditors/RequirementArtifactForm";
import type { Requirement } from "../types";

const requirement = {
  id: "req-1",
  workspace_id: "ws-1",
  title: "T",
  description: "",
  category: "functional",
  status: "draft",
  version: 1,
  created_at: "2026-01-01T00:00:00Z",
  updated_at: "2026-01-01T00:00:00Z",
  custom_fields: {},
} as Requirement;

describe("RequirementArtifactForm custom-fields payload", () => {
  beforeEach(() => {
    vi.mocked(requirementsApi.update).mockReset();
  });

  it("drops an extended automation value from the draft but keeps ordinary custom fields", async () => {
    vi.mocked(requirementsApi.update).mockResolvedValue(requirement);
    render(
      <RequirementArtifactForm
        requirement={requirement}
        onSaved={vi.fn()}
        onDeleted={vi.fn()}
        customFields={{ severity_ext: "auto", note: "kept" }}
      />
    );

    await userEvent.click(screen.getByTestId("invoke-save"));
    await waitFor(() => expect(requirementsApi.update).toHaveBeenCalled());
    const patch = vi.mocked(requirementsApi.update).mock.calls[0][1] as Record<string, unknown>;
    expect(patch.custom_fields).toEqual({ note: "kept" });
  });
});
