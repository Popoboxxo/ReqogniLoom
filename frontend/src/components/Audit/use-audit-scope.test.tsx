/**
 * M-1934: the document-scope <select> is a controlled input, so its value must
 * always be one of its options. A selection that no longer matches any artifact
 * (deleted document, workspace switch) is replaced instead of lingering as a
 * value with no matching <option>.
 */
import { act, renderHook } from "@testing-library/react";
import type { Artifact } from "../../types";
import { useAuditScope } from "./use-audit-scope";

function artifact(id: string): Artifact {
  return {
    id,
    workspace_id: "ws-001",
    artifact_type: "Requirement",
    parent_id: null,
    version: 1,
    created_at: "",
    updated_at: "",
  } as Artifact;
}

describe("useAuditScope", () => {
  it("replaces a document selection that no longer matches an artifact (M-1934)", () => {
    const { result, rerender } = renderHook(
      ({ artifacts }: { artifacts: Artifact[] }) => useAuditScope({ artifacts }),
      { initialProps: { artifacts: [artifact("a1")] } }
    );

    act(() => result.current.setScope("document"));
    expect(result.current.scopeArtifactId).toBe("a1");

    // Still present: the explicit selection is kept.
    rerender({ artifacts: [artifact("a1"), artifact("a2")] });
    expect(result.current.scopeArtifactId).toBe("a1");

    // Gone: falls back to a value that has a matching option.
    rerender({ artifacts: [artifact("a2")] });
    expect(result.current.scopeArtifactId).toBe("a2");
  });
});
