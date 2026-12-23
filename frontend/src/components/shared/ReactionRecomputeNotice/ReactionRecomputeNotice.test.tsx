/**
 * <ReactionRecomputeNotice> (SPEC-reaction-rules AC-17): import result panels
 * announce that imports do not execute reaction rules and offer a recompute.
 */

import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { resolveLocaleKey } from "../../../test/i18n-test-helpers";

vi.mock("react-i18next", () => ({
  useTranslation: () => ({
    t: (key: string, options?: Record<string, unknown>) => {
      const { defaultValue, ...interpolation } = options ?? {};
      const resolved =
        resolveLocaleKey(key) ?? (typeof defaultValue === "string" ? defaultValue : key);
      return Object.entries(interpolation).reduce(
        (acc, [name, value]) => acc.replace(`{{${name}}}`, String(value)),
        resolved
      );
    },
    i18n: { language: "de" },
  }),
}));

const { hasRoleMock } = vi.hoisted(() => ({ hasRoleMock: vi.fn() }));

vi.mock("../../../hooks/useHasRole", () => ({ useHasRole: () => hasRoleMock }));

vi.mock("../../../api/reaction-rules", () => ({
  reactionRulesApi: { recompute: vi.fn() },
}));

import { reactionRulesApi, type ReactionJob } from "../../../api/reaction-rules";
import { ReactionRecomputeNotice } from "./ReactionRecomputeNotice";

const queuedJob = { id: "job-1", status: "queued" } as ReactionJob;

describe("ReactionRecomputeNotice", () => {
  beforeEach(() => {
    hasRoleMock.mockReset();
    vi.mocked(reactionRulesApi.recompute).mockReset();
  });

  it("tells the user that rules were not executed and recomputes for an admin", async () => {
    hasRoleMock.mockReturnValue(true);
    vi.mocked(reactionRulesApi.recompute).mockResolvedValue(queuedJob);
    render(
      <ReactionRecomputeNotice workspaceId="ws-1" itemType="Requirement" testIdPrefix="csv" />
    );

    expect(screen.getByTestId("csv-reaction-notice")).toHaveTextContent("Regeln nicht ausgeführt");
    await userEvent.click(screen.getByTestId("csv-reaction-recompute"));
    expect(reactionRulesApi.recompute).toHaveBeenCalledWith({
      workspace_id: "ws-1",
      item_type: "Requirement",
    });
    const feedback = await screen.findByTestId("csv-reaction-job");
    expect(feedback).toHaveAttribute("data-status", "queued");
    expect(feedback).toHaveTextContent("job-1");
  });

  it("shows the notice text without the admin-only action to non-admins", () => {
    hasRoleMock.mockReturnValue(false);
    render(
      <ReactionRecomputeNotice workspaceId="ws-1" itemType="Requirement" testIdPrefix="csv" />
    );

    expect(screen.getByTestId("csv-reaction-notice")).toHaveTextContent("Regeln nicht ausgeführt");
    expect(screen.queryByTestId("csv-reaction-recompute")).not.toBeInTheDocument();
  });

  it("surfaces a failed dispatch inline", async () => {
    hasRoleMock.mockReturnValue(true);
    vi.mocked(reactionRulesApi.recompute).mockRejectedValue(new Error("boom"));
    render(
      <ReactionRecomputeNotice workspaceId="ws-1" itemType="Requirement" testIdPrefix="reqif" />
    );

    await userEvent.click(screen.getByTestId("reqif-reaction-recompute"));
    await waitFor(() => expect(screen.getByTestId("reqif-reaction-error")).toBeInTheDocument());
    expect(screen.getByTestId("reqif-reaction-error")).toHaveTextContent("boom");
    expect(screen.getByTestId("reqif-reaction-error")).toHaveAttribute("role", "alert");
  });

  it("drops the job feedback of the previous workspace and starts the new one fresh", async () => {
    hasRoleMock.mockReturnValue(true);
    vi.mocked(reactionRulesApi.recompute).mockResolvedValue(queuedJob);
    const { rerender } = render(
      <ReactionRecomputeNotice workspaceId="ws-1" itemType="Requirement" testIdPrefix="csv" />
    );

    await userEvent.click(screen.getByTestId("csv-reaction-recompute"));
    expect(await screen.findByTestId("csv-reaction-job")).toHaveTextContent("job-1");

    rerender(
      <ReactionRecomputeNotice workspaceId="ws-2" itemType="Requirement" testIdPrefix="csv" />
    );

    expect(screen.queryByTestId("csv-reaction-job")).not.toBeInTheDocument();
    expect(screen.queryByTestId("csv-reaction-error")).not.toBeInTheDocument();
    expect(screen.getByTestId("csv-reaction-recompute")).toBeEnabled();

    vi.mocked(reactionRulesApi.recompute).mockResolvedValue({
      ...queuedJob,
      id: "job-2",
    } as ReactionJob);
    await userEvent.click(screen.getByTestId("csv-reaction-recompute"));
    expect(reactionRulesApi.recompute).toHaveBeenLastCalledWith({
      workspace_id: "ws-2",
      item_type: "Requirement",
    });
    expect(await screen.findByTestId("csv-reaction-job")).toHaveTextContent("job-2");
  });

  it("clears a stale error when the item type changes", async () => {
    hasRoleMock.mockReturnValue(true);
    vi.mocked(reactionRulesApi.recompute).mockRejectedValue(new Error("boom"));
    const { rerender } = render(
      <ReactionRecomputeNotice workspaceId="ws-1" itemType="Requirement" testIdPrefix="reqif" />
    );

    await userEvent.click(screen.getByTestId("reqif-reaction-recompute"));
    expect(await screen.findByTestId("reqif-reaction-error")).toHaveTextContent("boom");

    rerender(
      <ReactionRecomputeNotice workspaceId="ws-1" itemType="TestCase" testIdPrefix="reqif" />
    );

    expect(screen.queryByTestId("reqif-reaction-error")).not.toBeInTheDocument();
    expect(screen.getByTestId("reqif-reaction-recompute")).toBeEnabled();
  });

  it("ignores an in-flight dispatch that resolves after the context switched", async () => {
    hasRoleMock.mockReturnValue(true);
    let resolveRecompute: (job: ReactionJob) => void = () => {};
    vi.mocked(reactionRulesApi.recompute).mockImplementation(
      () =>
        new Promise<ReactionJob>((resolve) => {
          resolveRecompute = resolve;
        })
    );
    const { rerender } = render(
      <ReactionRecomputeNotice workspaceId="ws-1" itemType="Requirement" testIdPrefix="csv" />
    );

    await userEvent.click(screen.getByTestId("csv-reaction-recompute"));
    expect(screen.getByTestId("csv-reaction-recompute")).toBeDisabled();

    rerender(
      <ReactionRecomputeNotice workspaceId="ws-2" itemType="Requirement" testIdPrefix="csv" />
    );
    expect(screen.getByTestId("csv-reaction-recompute")).toBeEnabled();

    await act(async () => resolveRecompute(queuedJob));

    expect(screen.queryByTestId("csv-reaction-job")).not.toBeInTheDocument();
    expect(screen.queryByTestId("csv-reaction-error")).not.toBeInTheDocument();
    expect(screen.getByTestId("csv-reaction-recompute")).toBeEnabled();
  });
});
