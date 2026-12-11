/**
 * #424 / #2331 — PendingAiReviewNote unit test.
 *
 * Pins the coverage-surface read-out of `pending_ai_review` and the single
 * authorised opt-in (`include_unreviewed_ai`, spec section 7.4.1): empty states
 * render nothing, the count appears only when unreviewed AI test cases are
 * actually excluded, and toggling asks the shared summary hook for the raw view.
 *
 * Presentational since #2331: the summary is fetched once by
 * `useCoverageSummary` and passed in, so this test drives it with props.
 */

import { describe, it, expect, vi } from "vitest";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import { PendingAiReviewNote } from "../components/TraceabilityView/PendingAiReviewNote";
import type { RequirementCoverageSummary } from "../api/requirements";

vi.mock("react-i18next", () => ({
  useTranslation: () => ({ t: (key: string) => key }),
}));

function summary(pending: number): RequirementCoverageSummary {
  return {
    total: 3,
    covered: 2,
    percentage: 66.7,
    pending_ai_review: pending,
    target_ratio: 0.8,
    status_light: "warn",
    uncovered_requirement_ids: ["req-3"],
  };
}

function renderNote(pending: number, includeUnreviewedAi = false) {
  const onToggle = vi.fn();
  render(
    <PendingAiReviewNote
      summary={summary(pending)}
      includeUnreviewedAi={includeUnreviewedAi}
      onToggleIncludeUnreviewedAi={onToggle}
    />
  );
  return onToggle;
}

describe("PendingAiReviewNote (#424)", () => {
  it("renders the pending-AI-review count when unreviewed AI tests are excluded", () => {
    renderNote(2);

    const count = screen.getByTestId("coverage-pending-ai-review-count");
    expect(count).toHaveTextContent("traceability.pendingAiReview");
    expect(screen.getByTestId("coverage-include-unreviewed-ai")).toBeInTheDocument();
  });

  it("renders nothing when nothing is excluded and the raw view is off", () => {
    renderNote(0);

    expect(screen.queryByTestId("coverage-pending-ai-review")).toBeNull();
  });

  it("renders nothing without a summary (loading or fail-open error)", () => {
    render(
      <PendingAiReviewNote
        summary={null}
        includeUnreviewedAi={false}
        onToggleIncludeUnreviewedAi={vi.fn()}
      />
    );

    expect(screen.queryByTestId("coverage-pending-ai-review")).toBeNull();
  });

  it("keeps the toggle visible in the raw view even at 0 pending", () => {
    renderNote(0, true);

    // Raw view reports 0 pending but the note must stay so the toggle can be
    // switched back off.
    expect(screen.getByTestId("coverage-include-unreviewed-ai")).toBeInTheDocument();
  });

  it("asks for the raw view when the toggle is switched on", async () => {
    const onToggle = renderNote(2);

    await userEvent.click(screen.getByTestId("coverage-include-unreviewed-ai"));

    expect(onToggle).toHaveBeenCalledWith(true);
  });
});
