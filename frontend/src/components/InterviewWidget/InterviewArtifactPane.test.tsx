/**
 * Interview-management web widget — artifact panel pane (plan Task 7).
 */
import { beforeEach, describe, expect, it, vi } from "vitest";
import { render, screen, fireEvent, waitFor } from "@testing-library/react";
import { InterviewArtifactPane } from "./InterviewArtifactPane";
import type { InterviewState, SingleFormalizeResult } from "../../api/interviews";

// The shared i18next instance is not initialised in unit tests; resolve t()
// to the inline default (same convention as SignatureDialog.test.tsx).
vi.mock("react-i18next", () => {
  const t = (key: string, fallbackOrOptions?: string | Record<string, unknown>): string =>
    typeof fallbackOrOptions === "string" ? fallbackOrOptions : key;
  return { useTranslation: () => ({ t }) };
});

vi.mock("../../api/interviews", () => ({
  interviewsApi: { formalize: vi.fn() },
  // Pure accessor, mirrored from the real module (covered by
  // src/api/interviews.test.ts) so the pane can resolve id/session_id here.
  interviewSessionId: (state: { id?: string; session_id?: string }): string | undefined =>
    state.id ?? state.session_id,
}));
import { interviewsApi } from "../../api/interviews";

function makeInterview(overrides: Partial<InterviewState> = {}): InterviewState {
  return {
    id: "s-1",
    status: "in_progress",
    phase: "elicitation",
    collected_fields: {},
    missing_fields: [],
    grounding_snapshot: { candidates: [] },
    transcript: [],
    ...overrides,
  } as InterviewState;
}

describe("InterviewArtifactPane", () => {
  beforeEach(() => {
    vi.resetAllMocks();
  });

  it("shows grounding candidates as hints", () => {
    const interview = makeInterview({
      grounding_snapshot: {
        candidates: [{ artifact_id: "a-1", title: "Similar req", score: null }],
      },
    });
    render(<InterviewArtifactPane interview={interview} onFormalized={vi.fn()} />);

    expect(screen.getByText(/Similar req/i)).toBeInTheDocument();
  });

  it("does not crash when grounding_snapshot has no candidates yet (real shape returned by start())", () => {
    const interview = makeInterview({
      grounding_snapshot: {} as InterviewState["grounding_snapshot"],
    });

    expect(() =>
      render(<InterviewArtifactPane interview={interview} onFormalized={vi.fn()} />)
    ).not.toThrow();
    expect(screen.getByTestId("interview-artifact-formalize")).toBeInTheDocument();
  });

  it("disables Formalize while fields are missing", () => {
    const interview = makeInterview({
      missing_fields: [{ name: "title", type: "text", choices: null }],
    });
    render(<InterviewArtifactPane interview={interview} onFormalized={vi.fn()} />);

    expect(screen.getByTestId("interview-artifact-formalize")).toBeDisabled();
  });

  it("formalizes and reports the resulting artifact ids", async () => {
    vi.mocked(interviewsApi.formalize).mockResolvedValue({
      resulting_artifact_ids: ["art-1"],
      status: "completed",
    });
    const onFormalized = vi.fn();
    render(<InterviewArtifactPane interview={makeInterview()} onFormalized={onFormalized} />);

    fireEvent.click(screen.getByTestId("interview-artifact-formalize"));

    await waitFor(() =>
      expect(onFormalized).toHaveBeenCalledWith({ resulting_artifact_ids: ["art-1"] })
    );
    expect(screen.getByText(/art-1/i)).toBeInTheDocument();
  });

  // H-40: a double click used to fire two formalize POSTs (duplicate
  // artifacts) -- the button disables and the handler guards while in flight.
  it("ignores double click: formalize runs once while the first call is in flight", async () => {
    let resolveFormalize!: (value: SingleFormalizeResult) => void;
    vi.mocked(interviewsApi.formalize).mockReturnValue(
      new Promise<SingleFormalizeResult>((resolve) => {
        resolveFormalize = resolve;
      })
    );
    render(<InterviewArtifactPane interview={makeInterview()} onFormalized={vi.fn()} />);

    const button = screen.getByTestId("interview-artifact-formalize");
    fireEvent.click(button);
    fireEvent.click(button);

    expect(interviewsApi.formalize).toHaveBeenCalledTimes(1);
    expect(button).toBeDisabled();

    resolveFormalize({ resulting_artifact_ids: ["art-1"], status: "completed" });
    await waitFor(() => expect(screen.getByText(/art-1/i)).toBeInTheDocument());
  });

  // H-40: a rejected formalize used to escape as an unhandled rejection with
  // no visible feedback.
  it("surfaces a formalize failure as an alert", async () => {
    vi.mocked(interviewsApi.formalize).mockRejectedValue(new Error("provider down"));
    render(<InterviewArtifactPane interview={makeInterview()} onFormalized={vi.fn()} />);

    fireEvent.click(screen.getByTestId("interview-artifact-formalize"));

    expect(await screen.findByRole("alert")).toHaveTextContent("provider down");
  });

  // H-40: the backend only formalizes an in_progress session; a finished one
  // must not even fire the request.
  it("does not formalize a session that is no longer in progress", () => {
    render(
      <InterviewArtifactPane
        interview={makeInterview({ status: "completed" })}
        onFormalized={vi.fn()}
      />
    );

    const button = screen.getByTestId("interview-artifact-formalize");
    expect(button).toBeDisabled();
    fireEvent.click(button);
    expect(interviewsApi.formalize).not.toHaveBeenCalled();
  });
});
