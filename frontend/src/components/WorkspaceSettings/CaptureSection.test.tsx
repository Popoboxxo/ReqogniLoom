/**
 * CaptureSection (#2498) — the workspace half of the listening switch.
 *
 * Pins that the checkbox reflects the stored workspace value (falling back to
 * the effective one) and that a change PATCHes exactly `capture.enabled`.
 */
import { describe, expect, it, vi, beforeEach } from "vitest";
import { fireEvent, render, screen } from "@testing-library/react";

import {
  useEffectivePreferences,
  usePatchPreferenceLevel,
  usePreferenceLevel,
} from "../../queries/preferences";
import { CaptureSection } from "./CaptureSection";

vi.mock("../../queries/preferences", () => ({
  usePreferenceLevel: vi.fn(),
  useEffectivePreferences: vi.fn(),
  usePatchPreferenceLevel: vi.fn(),
}));

vi.mock("react-i18next", () => ({
  useTranslation: () => ({
    t: (key: string, fallback?: unknown) => (typeof fallback === "string" ? fallback : key),
  }),
}));

const mutate = vi.fn();

function mockState(options: {
  stored?: Record<string, unknown>;
  effective?: Record<string, { value: unknown; source: string }>;
}): void {
  vi.mocked(usePreferenceLevel).mockReturnValue({
    data: { scope: "workspace", workspace_id: "ws-1", values: options.stored ?? {} },
    isLoading: false,
    error: null,
  } as never);
  vi.mocked(useEffectivePreferences).mockReturnValue({
    data: { workspace_id: "ws-1", values: options.effective ?? {} },
    error: null,
  } as never);
  vi.mocked(usePatchPreferenceLevel).mockReturnValue({
    mutate,
    isPending: false,
    error: null,
  } as never);
}

describe("CaptureSection", () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it("reflects the effective value when the workspace inherits", () => {
    mockState({ effective: { "capture.enabled": { value: true, source: "global" } } });
    render(<CaptureSection workspaceId="ws-1" />);

    expect(screen.getByTestId("capture-enabled-toggle")).toBeChecked();
  });

  it("prefers the value stored at the workspace level", () => {
    mockState({
      stored: { "capture.enabled": false },
      effective: { "capture.enabled": { value: true, source: "global" } },
    });
    render(<CaptureSection workspaceId="ws-1" />);

    expect(screen.getByTestId("capture-enabled-toggle")).not.toBeChecked();
  });

  it("PATCHes capture.enabled on toggle", () => {
    mockState({ stored: { "capture.enabled": true } });
    render(<CaptureSection workspaceId="ws-1" />);

    fireEvent.click(screen.getByTestId("capture-enabled-toggle"));

    expect(mutate).toHaveBeenCalledWith({ "capture.enabled": false });
  });
});
