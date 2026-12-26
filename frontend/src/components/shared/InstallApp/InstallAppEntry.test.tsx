import { describe, expect, it, vi, beforeEach } from "vitest";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import type { InstallPromptState } from "../../../hooks/useInstallPrompt";

vi.mock("../../../hooks/useInstallPrompt", () => ({
  useInstallPrompt: vi.fn(),
}));

vi.mock("../../../api/preference-values", () => ({
  preferenceValuesApi: {
    getLevel: vi.fn().mockResolvedValue({ values: {} }),
    patchLevel: vi.fn().mockResolvedValue({}),
  },
}));

vi.mock("react-i18next", () => ({
  useTranslation: () => ({ t: (_key: string, fallback?: string) => fallback ?? _key }),
}));

import { useInstallPrompt } from "../../../hooks/useInstallPrompt";
import { InstallAppEntry } from "./InstallAppEntry";

function mockPrompt(overrides: Partial<InstallPromptState> = {}): InstallPromptState {
  return {
    canInstall: false,
    platform: "other",
    standalone: false,
    promptInstall: vi.fn().mockResolvedValue("unavailable"),
    ...overrides,
  };
}

describe("InstallAppEntry", () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it("M-1660: shows the iOS share hint only on iOS", async () => {
    vi.mocked(useInstallPrompt).mockReturnValue(mockPrompt({ platform: "ios" }));
    const user = userEvent.setup();
    render(<InstallAppEntry />);

    await user.click(await screen.findByTestId("install-app"));
    expect(screen.getByTestId("install-hint")).toBeInTheDocument();
  });

  it("M-1660: does not show the iOS share hint on other platforms without a prompt", async () => {
    vi.mocked(useInstallPrompt).mockReturnValue(mockPrompt({ platform: "other" }));
    const user = userEvent.setup();
    render(<InstallAppEntry />);

    await user.click(await screen.findByTestId("install-app"));
    await waitFor(() => expect(screen.queryByTestId("install-hint")).not.toBeInTheDocument());
  });

  it("M-1660: uses the real install prompt on desktop Chromium when available", async () => {
    const promptInstall = vi.fn().mockResolvedValue("accepted");
    vi.mocked(useInstallPrompt).mockReturnValue(
      mockPrompt({ platform: "other", canInstall: true, promptInstall })
    );
    const user = userEvent.setup();
    render(<InstallAppEntry />);

    await user.click(await screen.findByTestId("install-app"));
    expect(promptInstall).toHaveBeenCalled();
    expect(screen.queryByTestId("install-hint")).not.toBeInTheDocument();
  });
});
