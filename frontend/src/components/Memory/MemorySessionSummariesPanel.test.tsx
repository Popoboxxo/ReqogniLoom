import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { memoryApi } from "../../api/memory";
import { MemorySessionSummariesPanel } from "./MemorySessionSummariesPanel";

vi.mock("../../api/memory", () => ({
  memoryApi: {
    getWorkspaceSessionSummaries: vi.fn(),
  },
}));

vi.mock("react-i18next", () => {
  const t = (key: string, fallback?: string): string => fallback ?? key;
  return { useTranslation: () => ({ t }) };
});

describe("MemorySessionSummariesPanel (#2736)", () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it("renders short and long summaries after loading a session", async () => {
    const user = userEvent.setup();
    vi.mocked(memoryApi.getWorkspaceSessionSummaries).mockResolvedValue({
      backend: "honcho",
      degraded: false,
      summaries: [
        { kind: "short", text: "Kurzfassung", created_at: "2027-01-01T10:00:00Z" },
        { kind: "long", text: "Langfassung", created_at: "2027-01-01T10:01:00Z" },
      ],
    });
    render(<MemorySessionSummariesPanel workspaceId="ws-1" />);

    await user.type(screen.getByTestId("memory-session-summaries-input"), "sess-1");
    await user.click(screen.getByTestId("memory-session-summaries-submit"));

    expect(await screen.findByTestId("memory-session-summary-short")).toHaveTextContent(
      "Kurzfassung"
    );
    expect(screen.getByTestId("memory-session-summary-long")).toHaveTextContent("Langfassung");
    expect(memoryApi.getWorkspaceSessionSummaries).toHaveBeenCalledWith("ws-1", "sess-1");
  });

  it("shows the degraded state instead of empty", async () => {
    const user = userEvent.setup();
    vi.mocked(memoryApi.getWorkspaceSessionSummaries).mockResolvedValue({
      backend: "honcho",
      degraded: true,
      summaries: [],
      detail: "engine_error:Timeout",
    });
    render(<MemorySessionSummariesPanel workspaceId="ws-1" />);

    await user.type(screen.getByTestId("memory-session-summaries-input"), "sess-1");
    await user.click(screen.getByTestId("memory-session-summaries-submit"));

    expect(await screen.findByTestId("memory-session-summaries-degraded")).toBeInTheDocument();
    expect(screen.queryByTestId("memory-session-summaries-empty")).not.toBeInTheDocument();
  });
});
