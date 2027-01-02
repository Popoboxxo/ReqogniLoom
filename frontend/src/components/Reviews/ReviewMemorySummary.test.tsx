import { render, screen } from "@testing-library/react";
import React from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { WorkspaceContext } from "../../context/WorkspaceContext";
import { ReviewMemorySummary } from "./ReviewMemorySummary";

vi.mock("react-i18next", () => ({
  useTranslation: () => ({ t: (k: string) => k }),
}));
vi.mock("../../api/memory", () => ({
  memoryApi: { workspaceSessionSummaries: vi.fn() },
}));
import { memoryApi } from "../../api/memory";

describe("ReviewMemorySummary (#2749)", () => {
  beforeEach(() => vi.clearAllMocks());

  it("shows workspace session summary text", async () => {
    vi.mocked(memoryApi.workspaceSessionSummaries).mockResolvedValue({
      summaries: [{ kind: "short", text: "Remember login discussion.", created_at: "2026-05-20T10:00:00Z" }],
      backend: "honcho",
      degraded: false,
      detail: "",
    } as never);

    render(
      <WorkspaceContext.Provider value={{ activeWorkspace: { id: "ws-1", name: "W" } } as never}>
        <ReviewMemorySummary />
      </WorkspaceContext.Provider>
    );

    expect(await screen.findByTestId("review-memory-summary-text")).toHaveTextContent(
      "Remember login discussion."
    );
  });

  it("shows empty state when no summary exists", async () => {
    vi.mocked(memoryApi.workspaceSessionSummaries).mockResolvedValue({
      summaries: [],
      backend: "pgvector",
      degraded: false,
      detail: "",
    } as never);

    render(
      <WorkspaceContext.Provider value={{ activeWorkspace: { id: "ws-1", name: "W" } } as never}>
        <ReviewMemorySummary />
      </WorkspaceContext.Provider>
    );

    expect(await screen.findByTestId("review-memory-summary-text")).toHaveTextContent(
      "reviews.memorySummaryEmpty"
    );
  });
});
