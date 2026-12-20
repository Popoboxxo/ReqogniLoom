/**
 * ImpactRunPanel (H-144) — the analyze and force controls are two actions.
 *
 * Both start an impact analysis, but with different payloads (`force: true`
 * bypasses the graph fingerprint) and different role gates (editor vs
 * approver). The force button used to call the plain `onAnalyze` handler, so
 * `force` was never actually sent while the UI claimed it was. These tests pin
 * the handler split and the disabled contract that keeps an unwired control
 * disabled instead of silently doing the wrong thing.
 *
 * i18n is stubbed with the key echo, matching the sibling ChangeRequest tests.
 */

import { describe, expect, it, vi } from "vitest";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

vi.mock("react-i18next", () => ({
  useTranslation: () => ({
    t: (key: string): string => key,
    i18n: { language: "de" },
  }),
}));

import { ImpactRunPanel, type ImpactRunPanelProps } from "./ImpactRunPanel";

function makeProps(overrides: Partial<ImpactRunPanelProps> = {}): ImpactRunPanelProps {
  return {
    analysis: null,
    policy: { effective: {}, source: {} },
    stats: {
      count_by_type: {},
      blocking_count: 0,
      max_weight: 0,
      fan_out_max: 0,
      unlinked_change_set_items: 0,
    },
    findingsCount: 0,
    graphTruncated: false,
    truncatedReason: null,
    failedReason: null,
    canAnalyze: true,
    canForce: true,
    analyzeUnavailableReason: null,
    forceUnavailableReason: null,
    isBusy: false,
    onRefresh: vi.fn(),
    ...overrides,
  };
}

describe("ImpactRunPanel analyze/force controls (H-144)", () => {
  it("sends the forced analysis through its own handler, never the plain analyze one", async () => {
    const user = userEvent.setup();
    const onAnalyze = vi.fn();
    const onForceAnalyze = vi.fn();
    render(<ImpactRunPanel {...makeProps({ onAnalyze, onForceAnalyze })} />);

    await user.click(screen.getByTestId("cr-impact-force"));

    expect(onForceAnalyze).toHaveBeenCalledTimes(1);
    expect(onAnalyze).not.toHaveBeenCalled();
  });

  it("keeps the analyze control on the analyze handler", async () => {
    const user = userEvent.setup();
    const onAnalyze = vi.fn();
    const onForceAnalyze = vi.fn();
    render(<ImpactRunPanel {...makeProps({ onAnalyze, onForceAnalyze })} />);

    await user.click(screen.getByTestId("cr-impact-analyze"));

    expect(onAnalyze).toHaveBeenCalledTimes(1);
    expect(onForceAnalyze).not.toHaveBeenCalled();
  });

  it("keeps force disabled when only the plain analyze handler is wired", () => {
    // Regression: the force control used to be enabled by `onAnalyze` and then
    // send a non-forced request. A missing force handler must leave it disabled.
    render(<ImpactRunPanel {...makeProps({ onAnalyze: vi.fn() })} />);

    expect(screen.getByTestId("cr-impact-force")).toBeDisabled();
    expect(screen.getByTestId("cr-impact-analyze")).toBeEnabled();
  });

  it("keeps force disabled without the approver role even when a handler exists", () => {
    render(<ImpactRunPanel {...makeProps({ canForce: false, onForceAnalyze: vi.fn() })} />);

    expect(screen.getByTestId("cr-impact-force")).toBeDisabled();
    expect(screen.getByTestId("cr-impact-force-reason")).toHaveTextContent(
      "changeRequests.gate.force"
    );
  });

  it("disables refresh, analyze and force while a request is in flight (M-1250)", () => {
    render(
      <ImpactRunPanel
        {...makeProps({ isBusy: true, onAnalyze: vi.fn(), onForceAnalyze: vi.fn() })}
      />
    );

    expect(screen.getByTestId("cr-impact-refresh")).toBeDisabled();
    expect(screen.getByTestId("cr-impact-analyze")).toBeDisabled();
    expect(screen.getByTestId("cr-impact-force")).toBeDisabled();
  });
});
