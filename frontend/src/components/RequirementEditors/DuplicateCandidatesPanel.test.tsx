import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { searchApi } from "../../api/search";
import { DuplicateCandidatesPanel } from "./DuplicateCandidatesPanel";

vi.mock("react-i18next", () => ({
  useTranslation: () => ({
    t: (key: string, opts?: unknown) => (typeof opts === "string" ? opts : key),
  }),
}));
vi.mock("../../api/search", () => ({
  searchApi: { similar: vi.fn() },
}));

const hit = {
  id: "r1",
  artifact_type: "Requirement" as const,
  title: "Login requirement",
  description: "",
  relevance_score: 0.91,
  workspace_id: "ws-1",
};

describe("DuplicateCandidatesPanel", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(searchApi.similar).mockResolvedValue({
      results: [hit],
      total_count: 1,
      page: 1,
      limit: 5,
      query: "Login",
      no_reliable_match: false,
    });
  });

  it("shows candidates with link, merge and ignore actions", async () => {
    const user = userEvent.setup();
    render(
      <DuplicateCandidatesPanel
        workspaceId="ws-1"
        title="Login requirement"
        description="User logs in"
      />
    );
    expect(await screen.findByTestId("duplicate-candidates-list")).toBeInTheDocument();
    expect(screen.getByTestId("duplicate-link-r1")).toHaveAttribute("href", "/requirements/r1");
    expect(screen.getByTestId("duplicate-merge-r1")).toHaveAttribute("href", "/requirements/r1");
    await user.click(screen.getByTestId("duplicate-ignore-r1"));
    await waitFor(() => {
      expect(screen.queryByTestId("duplicate-candidates-list")).not.toBeInTheDocument();
    });
  });

  it("shows no reliable match state", async () => {
    vi.mocked(searchApi.similar).mockResolvedValue({
      results: [],
      total_count: 0,
      page: 1,
      limit: 5,
      query: "zzzz",
      no_reliable_match: true,
    });
    render(<DuplicateCandidatesPanel workspaceId="ws-1" title="zzzz qqqq" />);
    expect(await screen.findByTestId("duplicate-candidates-empty")).toHaveTextContent(
      "requirements.duplicates.noneReliable"
    );
  });
});
