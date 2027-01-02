import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactElement } from "react";
import { MemoryRouter } from "react-router-dom";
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

function renderPanel(ui: ReactElement) {
  return render(<MemoryRouter>{ui}</MemoryRouter>);
}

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
    renderPanel(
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
    renderPanel(<DuplicateCandidatesPanel workspaceId="ws-1" title="zzzz qqqq" />);
    expect(await screen.findByTestId("duplicate-candidates-empty")).toHaveTextContent(
      "requirements.duplicates.noneReliable"
    );
  });

  it("shows possible duplicate warning when score is above threshold", async () => {
    vi.mocked(searchApi.similar).mockResolvedValue({
      results: [{ ...hit, relevance_score: 0.93, is_possible_duplicate: true }],
      total_count: 1,
      page: 1,
      limit: 5,
      query: "Login",
      no_reliable_match: false,
    });
    renderPanel(
      <DuplicateCandidatesPanel
        workspaceId="ws-1"
        title="Login requirement"
        artifactType="Requirement"
      />
    );
    expect(await screen.findByTestId("duplicate-candidates-warning")).toBeInTheDocument();
  });

  it("passes artifactId and excludeArtifactId in edit flow to exclude self", async () => {
    renderPanel(
      <DuplicateCandidatesPanel
        workspaceId="ws-1"
        title="Login requirement"
        description="User logs in"
        artifactType="Requirement"
        artifactId="req-123"
        excludeArtifactId="req-123"
      />
    );
    await screen.findByTestId("duplicate-candidates-list");
    expect(searchApi.similar).toHaveBeenCalledWith(
      expect.objectContaining({
        workspace_id: "ws-1",
        title: "Login requirement",
        description: "User logs in",
        artifact_type: "Requirement",
        artifact_id: "req-123",
        exclude_artifact_id: "req-123",
      })
    );
  });

  it("shows explicit error state on API failure and retries", async () => {
    const user = userEvent.setup();
    vi.mocked(searchApi.similar).mockRejectedValueOnce(new Error("boom"));
    renderPanel(
      <DuplicateCandidatesPanel
        workspaceId="ws-1"
        title="Login requirement"
        description="User logs in"
      />
    );

    expect(await screen.findByTestId("duplicate-candidates-error")).toHaveTextContent(
      "requirements.duplicates.loadError"
    );
    expect(screen.queryByTestId("duplicate-candidates-empty")).not.toBeInTheDocument();

    vi.mocked(searchApi.similar).mockResolvedValueOnce({
      results: [hit],
      total_count: 1,
      page: 1,
      limit: 5,
      query: "Login",
      no_reliable_match: false,
    });
    await user.click(screen.getByTestId("duplicate-candidates-retry"));

    expect(await screen.findByTestId("duplicate-candidates-list")).toBeInTheDocument();
    expect(screen.queryByTestId("duplicate-candidates-error")).not.toBeInTheDocument();
  });
});
