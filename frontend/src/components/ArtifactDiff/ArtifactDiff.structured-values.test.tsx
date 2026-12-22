/**
 * Version payloads carry objects and lists (custom_fields, stakeholder,
 * acceptance_criteria_items); the diff view must render them as text.
 */
import { render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { ArtifactDiff } from "./ArtifactDiff";

describe("ArtifactDiff with structured field values", () => {
  it("renders object and list values as JSON, also on unchanged rows", async () => {
    render(
      <ArtifactDiff
        entityId="00000000-0000-0000-0000-000000000001"
        entityType="requirement"
        currentVersion={2}
        onClose={vi.fn()}
        versionsFetcher={vi.fn().mockResolvedValue([
          { version: 1, label: "v1" },
          { version: 2, label: "v2" },
        ])}
        diffFetcher={vi.fn().mockResolvedValue({
          from_version: 1,
          to_version: 2,
          entity_type: "Requirement",
          fields: [
            { name: "custom_fields", status: "modified", from: { x: "1" }, to: { x: "2" } },
            { name: "stakeholder", status: "unchanged", from: ["ops"], to: ["ops"] },
            { name: "acceptance_criteria_items", status: "added", to: [{ text: "a" }] },
            { name: "level", status: "removed", from: 3 },
          ],
        })}
      />
    );

    expect((await screen.findByTestId("diff-field-custom_fields")).textContent).toContain(
      '{"x":"2"}'
    );
    expect(screen.getByTestId("diff-field-stakeholder").textContent).toContain('["ops"]');
    expect(screen.getByTestId("diff-field-acceptance_criteria_items").textContent).toContain(
      '[{"text":"a"}]'
    );
    expect(screen.getByTestId("diff-field-level").textContent).toContain("3");
  });
});
