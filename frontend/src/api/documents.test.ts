/**
 * Documents API — inline single-field write (R5).
 *
 * `updateField` is the smallest possible write: exactly one allowlisted field
 * plus the strong If-Match precondition. These tests pin the allowlist (a
 * field the backend cannot edit must be refused before any request) and the
 * request shape.
 */

import { beforeEach, describe, expect, it, vi } from "vitest";

const mockPatch = vi.fn();

vi.mock("./client", () => ({
  apiClient: {
    get: vi.fn(),
    post: vi.fn(),
    patch: (...args: unknown[]) => mockPatch(...args),
    delete: vi.fn(),
  },
  getAllPages: vi.fn(),
}));

import { documentsApi } from "./documents";

describe("documentsApi.updateField", () => {
  beforeEach(() => mockPatch.mockReset());

  it("sends exactly the edited field with the If-Match precondition", async () => {
    mockPatch.mockResolvedValue({ id: "d1", version: 8 });

    await documentsApi.updateField("d1", "title", "Neuer Titel", 7);

    expect(mockPatch).toHaveBeenCalledWith("/documents/d1/", { title: "Neuer Titel" }, undefined, {
      "If-Match": '"7"',
    });
  });

  it("accepts the custom_fields map", async () => {
    mockPatch.mockResolvedValue({ id: "d1", version: 8 });

    await documentsApi.updateField("d1", "custom_fields", { team: "SE" }, 7);

    expect(mockPatch).toHaveBeenCalledWith(
      "/documents/d1/",
      { custom_fields: { team: "SE" } },
      undefined,
      { "If-Match": '"7"' }
    );
  });

  it("refuses a field outside the inline allowlist before any request", () => {
    expect(() => documentsApi.updateField("d1", "workspace_id", "w2", 7)).toThrow(
      /not an editable document field/
    );
    expect(mockPatch).not.toHaveBeenCalled();
  });

  it("refuses a value that does not match the field type", () => {
    expect(() => documentsApi.updateField("d1", "title", 42, 7)).toThrow(/expects a string/);
    expect(() => documentsApi.updateField("d1", "kind", "Nope", 7)).toThrow(/expects one of/);
    expect(() => documentsApi.updateField("d1", "doc_date", 12, 7)).toThrow(
      /ISO date string or null/
    );
    expect(mockPatch).not.toHaveBeenCalled();
  });
});
