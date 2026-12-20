/**
 * DocumentLifecycle regression for the MEDIUM audit sweep (#2519).
 *
 * M-341: `expected_version` must be the live Document revision from the
 * transitions response, not the possibly stale `document` prop.
 */

import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import "../../i18n/index";

vi.mock("../../queries/documents", () => ({
  useDocumentTransitions: vi.fn(),
  useTransitionDocument: vi.fn(),
}));

import { useDocumentTransitions, useTransitionDocument } from "../../queries/documents";
import { DocumentLifecycle } from "./DocumentLifecycle";
import type { Document } from "../../types";

const DOCUMENT: Document = {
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
};

describe("DocumentLifecycle", () => {
  const mutate = vi.fn();

  beforeEach(() => {
    mutate.mockReset();
    vi.mocked(useDocumentTransitions).mockReturnValue({
      data: {
        current_state: "Entwurf",
        version: 9,
        states: ["Entwurf", "In Prüfung"],
        allowed_transitions: [
          { target_state: "In Prüfung", requires_change_reason: false, signature_gate: false },
        ],
      },
      isLoading: false,
      error: null,
      refetch: vi.fn(),
    } as never);
    vi.mocked(useTransitionDocument).mockReturnValue({
      mutate,
      isPending: false,
      error: null,
    } as never);
  });

  it("M-341: echoes the transitions response version, not the stale prop", async () => {
    const user = userEvent.setup();
    render(
      <DocumentLifecycle
        document={DOCUMENT}
        canWrite
        onTransitionComplete={() => {}}
      />
    );

    await user.selectOptions(screen.getByTestId("document-transition-select"), "In Prüfung");
    await user.click(screen.getByTestId("document-transition-execute"));

    expect(mutate).toHaveBeenCalledTimes(1);
    const [variables] = mutate.mock.calls[0] as [
      { id: string; targetState: string; options: { expectedVersion: number } },
    ];
    expect(variables.options.expectedVersion).toBe(9);
  });
});
