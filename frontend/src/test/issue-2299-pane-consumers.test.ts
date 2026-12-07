/**
 * Issue #2299 — guard for the six pane-level <ArtifactNotFound> consumers.
 *
 * <ArtifactNotFound> gained an opt-in page variant (`level="h1"`) for routes
 * that ARE the whole screen. The six editors below are panes: their page owns
 * the single <h1>, so their not-found state must stay on the default level
 * (h2). Behavioural proof of the default lives in ArtifactNotFound.test.tsx
 * (`test_2299_pane_variant_keeps_h2`); this test pins the *call sites* against
 * a future "just make it h1 everywhere" refactor, which would produce two h1s
 * per page.
 *
 * Source-level on purpose: rendering six full editors to read one heading
 * level each would need their whole provider/API fixture stack, and the
 * regression this guards is literally a prop at the call site.
 */

import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";

const PANE_CONSUMERS = [
  "../components/RequirementEditors/RequirementEditors.tsx",
  "../components/AdrEditors/AdrEditors.tsx",
  "../components/RiskEditors/RiskEditors.tsx",
  "../components/IssueEditors/IssueEditors.tsx",
  "../components/TestCaseEditors/TestCaseEditors.tsx",
  "../components/InterviewEditors/InterviewEditors.tsx",
] as const;

function read(relativePath: string): string {
  return readFileSync(new URL(relativePath, import.meta.url), "utf8");
}

describe("issue #2299 — pane consumers keep the h2 not-found state", () => {
  it("test_2299_pane_consumers_never_request_the_page_level_h1_variant", () => {
    for (const file of PANE_CONSUMERS) {
      const source = read(file);
      const usages = source.split("<ArtifactNotFound").slice(1);

      expect(usages.length, `${file} should render <ArtifactNotFound>`).toBeGreaterThan(0);
      for (const usage of usages) {
        // Only the opening tag of this usage, not the whole rest of the file.
        const openingTag = usage.slice(0, usage.indexOf("/>"));
        expect(openingTag, `${file} must not switch its pane state to h1`).not.toContain(
          'level="h1"'
        );
      }
    }
  });
});
