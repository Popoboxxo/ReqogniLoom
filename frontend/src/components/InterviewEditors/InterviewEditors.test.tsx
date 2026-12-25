/**
 * ARCH-L1-001 ReactFrontend — InterviewEditors (plan Task 6).
 *
 * Acceptance criteria this suite checks:
 *   - the page renders like every other artifact editor (PageHeader with one
 *     <h1> + always-visible summary + primary "New Interview" action),
 *   - the list shows sessions as rows with a status badge, same as
 *     AdrList/RiskList,
 *   - selecting a row renders the detail panel (status badge, missing
 *     fields, chat + formalize panes),
 *   - starting a new interview from the header dialog calls
 *     `interviewsApi.start` and navigates to the new session,
 *   - the new `interview.abandon` action (no prior UI consumer) is wired up
 *     and only offered while `status === "in_progress"`.
 */
import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { i18n } from "../../i18n/index";

vi.mock("../../api/client", () => ({
  extractErrorMessage: vi.fn().mockReturnValue("Error"),
  apiClient: {
    get: vi.fn().mockResolvedValue({}),
    post: vi.fn().mockResolvedValue({}),
    patch: vi.fn().mockResolvedValue({}),
    delete: vi.fn().mockResolvedValue({}),
  },
  getList: vi.fn().mockResolvedValue({ results: [], count: 0 }),
  getAllPages: vi.fn().mockResolvedValue([]),
}));

const { SESSION_A } = vi.hoisted(() => ({
  SESSION_A: {
    id: "s-1",
    workspace_id: "ws-001",
    artifact_type: "Requirement",
    status: "in_progress",
  },
}));

vi.mock("../../api/interviews", () => ({
  interviewsApi: {
    listAll: vi.fn().mockResolvedValue([SESSION_A]),
    getState: vi.fn().mockResolvedValue({
      id: SESSION_A.id,
      status: SESSION_A.status,
      session_kind: "single",
      phase: "elicitation",
      collected_fields: {},
      missing_fields: [{ name: "title", type: "text", choices: null }],
      grounding_snapshot: {},
      transcript: [],
    }),
    start: vi.fn(),
    abandon: vi.fn(),
    chat: vi.fn(),
    formalize: vi.fn(),
  },
  // Pure accessor, mirrored from the real module (covered by
  // src/api/interviews.test.ts) so the detail pane can resolve id/session_id.
  interviewSessionId: (state: { id?: string; session_id?: string }): string | undefined =>
    state.id ?? state.session_id,
}));

vi.mock("../../context/WorkspaceContext", () => ({
  useWorkspace: () => ({
    activeWorkspace: { id: "ws-001", name: "WS" },
    isLoadingWorkspace: false,
  }),
  useOptionalWorkspace: () => ({
    activeWorkspace: { id: "ws-001", name: "WS" },
    isLoadingWorkspace: false,
  }),
}));

// Isolated from these two panes' own coverage (InterviewChatPane.test.tsx /
// InterviewArtifactPane.test.tsx) — they only need to not crash here.
import InterviewEditors from "./InterviewEditors";
import { interviewsApi } from "../../api/interviews";

function renderPage(initialPath = "/interviews"): ReturnType<typeof render> {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={queryClient}>
      <MemoryRouter initialEntries={[initialPath]}>
        <Routes>
          <Route path="/interviews" element={<InterviewEditors />} />
          <Route path="/interviews/:id" element={<InterviewEditors />} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>
  );
}

describe("InterviewEditors", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(interviewsApi.listAll).mockResolvedValue([SESSION_A] as any);
    vi.mocked(interviewsApi.getState).mockResolvedValue({
      id: SESSION_A.id,
      status: SESSION_A.status,
      session_kind: "single",
      phase: "elicitation",
      collected_fields: {},
      missing_fields: [{ name: "title", type: "text", choices: null }],
      grounding_snapshot: {},
      transcript: [],
    } as any);
  });

  it("renders one <h1> and an always-visible summary", async () => {
    renderPage();
    await waitFor(() => expect(screen.getByTestId("page-header-count")).toHaveTextContent("1"));
    expect(screen.getAllByRole("heading", { level: 1 })).toHaveLength(1);
    expect(screen.getByRole("heading", { level: 1 })).toHaveTextContent("Interviews");
  });

  // -------------------------------------------------------------------------
  // Issue #2124 — the route keeps its single <h1> in every state, and the
  // "New Interview" dialog exposes a proper role/name/heading level.
  // -------------------------------------------------------------------------

  it("keeps exactly one <h1> while the initial list load is in flight", () => {
    vi.mocked(interviewsApi.listAll).mockReturnValue(new Promise<never>(() => {}));
    renderPage();

    const headings = screen.getAllByRole("heading", { level: 1 });
    expect(headings).toHaveLength(1);
    expect(headings[0]).toHaveTextContent("Interviews");
  });

  it("keeps exactly one <h1> when the list request failed", async () => {
    vi.mocked(interviewsApi.listAll).mockRejectedValue({ error: { message: "boom" } });
    renderPage();

    await screen.findByTestId("interview-reload-btn");
    const headings = screen.getAllByRole("heading", { level: 1 });
    expect(headings).toHaveLength(1);
    expect(headings[0]).toHaveTextContent("Interviews");
  });

  it("opens the picker as a labelled modal dialog whose title is the page's h2", async () => {
    renderPage();
    const user = userEvent.setup();
    await user.click(await screen.findByTestId("create-interview-btn"));

    const dialog = await screen.findByRole("dialog");
    // Accessible name comes from the dialog's own title element
    // (`aria-labelledby`), not from a duplicated string.
    expect(dialog).toHaveAccessibleName("New Interview");
    expect(dialog).toHaveAttribute("aria-modal", "true");

    // Heading order: page h1 -> dialog h2 (no skipped level, no second h1).
    const h1s = screen.getAllByRole("heading", { level: 1 });
    expect(h1s).toHaveLength(1);
    const dialogHeading = within(dialog).getByRole("heading", { level: 2 });
    expect(dialogHeading).toHaveTextContent("New Interview");
    expect(dialogHeading.id).not.toBe("");

    // The choice set is a named group, so the eight type buttons are not
    // announced as an unlabelled run of buttons.
    const group = within(dialog).getByRole("group", { name: /interview type|interviewtyp/i });
    expect(within(group).getAllByRole("button").length).toBeGreaterThanOrEqual(8);
  });

  it("renders a session as a row with its status", async () => {
    renderPage();
    const row = await screen.findByTestId(`interview-row-${SESSION_A.id}`);
    expect(row).toHaveTextContent("In Progress");
  });

  it("shows the empty state when there are no interviews at all", async () => {
    vi.mocked(interviewsApi.listAll).mockResolvedValue([]);
    renderPage();
    await waitFor(() => expect(screen.getByTestId("interview-list-empty")).toBeInTheDocument());
  });

  it("selecting a row renders the detail panel with status and missing fields", async () => {
    renderPage(`/interviews/${SESSION_A.id}`);

    await waitFor(() => expect(screen.getByTestId("interview-detail")).toBeInTheDocument());
    expect(screen.getByTestId("interview-detail-status")).toHaveTextContent("In Progress");
    expect(screen.getByTestId("interview-missing-fields")).toHaveTextContent("title");
    // Abandon is offered while in_progress.
    expect(screen.getByTestId("interview-abandon-btn")).toBeInTheDocument();
  });

  it("starts a new interview from the header dialog and navigates to it", async () => {
    vi.mocked(interviewsApi.start).mockResolvedValue({
      id: "s-new",
      status: "in_progress",
      session_kind: "single",
      phase: "elicitation",
      collected_fields: {},
      missing_fields: [],
      grounding_snapshot: {},
      transcript: [],
    } as any);
    renderPage();

    const user = userEvent.setup();
    await user.click(await screen.findByTestId("create-interview-btn"));
    await screen.findByTestId("interview-start-dialog");

    await user.click(screen.getByTestId("interview-start-Requirement"));

    await waitFor(() => expect(interviewsApi.start).toHaveBeenCalledWith("ws-001", "Requirement"));
  });

  it("M-257: renders localized artifact type labels in the start picker", async () => {
    const previousLanguage = i18n.language;
    await i18n.changeLanguage("de");
    try {
      renderPage();
      const user = userEvent.setup();
      await user.click(await screen.findByTestId("create-interview-btn"));
      await screen.findByTestId("interview-start-dialog");

      expect(screen.getByTestId("interview-start-Requirement")).toHaveTextContent("Anforderung");
      expect(screen.getByTestId("interview-start-StakeholderNeed")).toHaveTextContent(
        "Stakeholder-Bedarf"
      );
      expect(screen.getByTestId("interview-start-ArchitectureElement")).toHaveTextContent(
        "Architekturelement"
      );
    } finally {
      await i18n.changeLanguage(previousLanguage);
    }
  });

  it("abandons an in-progress session after confirmation", async () => {
    vi.mocked(interviewsApi.abandon).mockResolvedValue({ status: "abandoned" });
    renderPage(`/interviews/${SESSION_A.id}`);

    const user = userEvent.setup();
    await user.click(await screen.findByTestId("interview-abandon-btn"));
    await user.click(screen.getByTestId("interview-abandon-confirm"));

    await waitFor(() => expect(interviewsApi.abandon).toHaveBeenCalledWith(SESSION_A.id));
  });

  it("auto-starts an interview for a `?start=<Type>` CTA link from another artifact page", async () => {
    vi.mocked(interviewsApi.start).mockResolvedValue({
      id: "s-cta",
      status: "in_progress",
      session_kind: "single",
      phase: "elicitation",
      collected_fields: {},
      missing_fields: [],
      grounding_snapshot: {},
      transcript: [],
    } as any);
    renderPage("/interviews?start=Risk");

    await waitFor(() => expect(interviewsApi.start).toHaveBeenCalledWith("ws-001", "Risk"));
    // No picker dialog -- the type is already known from the query param.
    expect(screen.queryByTestId("interview-start-dialog")).not.toBeInTheDocument();
  });

  it("auto-starts a multi-kind discovery session for `?start=multi`", async () => {
    // Real multi-mode start payload (backend interview_views.
    // _started_session_state): no phase / no missing_fields -- those are
    // single-mode protocol concepts -- plus the session_kind discriminator.
    vi.mocked(interviewsApi.start).mockResolvedValue({
      id: "s-multi",
      status: "in_progress",
      session_kind: "multi",
      collected_fields: {},
      grounding_snapshot: {},
      transcript: [],
    } as any);
    renderPage("/interviews?start=multi");

    // A multi-kind session is bound to no protocol: artifact_type=null,
    // session_kind="multi".
    await waitFor(() => expect(interviewsApi.start).toHaveBeenCalledWith("ws-001", null, "multi"));
    expect(screen.queryByTestId("interview-start-dialog")).not.toBeInTheDocument();
  });

  it("offers the multi-kind discovery option in the picker dialog", async () => {
    // Real multi-mode start payload (backend interview_views.
    // _started_session_state): no phase / no missing_fields -- those are
    // single-mode protocol concepts -- plus the session_kind discriminator.
    vi.mocked(interviewsApi.start).mockResolvedValue({
      id: "s-multi",
      status: "in_progress",
      session_kind: "multi",
      collected_fields: {},
      grounding_snapshot: {},
      transcript: [],
    } as any);
    renderPage();

    const user = userEvent.setup();
    await user.click(await screen.findByTestId("create-interview-btn"));
    await user.click(await screen.findByTestId("interview-start-multi"));

    await waitFor(() => expect(interviewsApi.start).toHaveBeenCalledWith("ws-001", null, "multi"));
  });

  it("ignores an unknown `?start=` type instead of calling the API", async () => {
    renderPage("/interviews?start=NotARealType");

    await screen.findByTestId("page-header-count");
    expect(interviewsApi.start).not.toHaveBeenCalled();
  });

  it("does not offer Abandon once a session is no longer in_progress", async () => {
    vi.mocked(interviewsApi.getState).mockResolvedValue({
      id: SESSION_A.id,
      status: "completed",
      session_kind: "single",
      phase: "done",
      collected_fields: {},
      missing_fields: [],
      grounding_snapshot: {},
      transcript: [],
    } as any);
    renderPage(`/interviews/${SESSION_A.id}`);

    await waitFor(() => expect(screen.getByTestId("interview-detail")).toBeInTheDocument());
    expect(screen.queryByTestId("interview-abandon-btn")).not.toBeInTheDocument();
  });
});
