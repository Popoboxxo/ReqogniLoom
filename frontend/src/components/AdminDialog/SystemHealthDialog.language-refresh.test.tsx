/**
 * Audit M-479: `load()` closes over `t`, so its `useCallback` must list `t`
 * as a dependency. With an empty dependency array the callback kept the
 * FIRST render's `t`, and a language change (react-i18next hands out a new
 * `t`) never produced a re-fetch of the snapshot in the new language.
 *
 * The other dialog tests mock a constant `t`, which hides exactly that bug;
 * this file swaps `t` between renders the way a language switch does.
 */

import { describe, expect, it, vi, beforeEach } from "vitest";
import { render, waitFor } from "@testing-library/react";

const i18n = vi.hoisted(() => ({
  t: (key: string, fallbackOrOptions?: string | Record<string, unknown>): string =>
    typeof fallbackOrOptions === "string" ? fallbackOrOptions : key,
}));

vi.mock("react-i18next", () => ({ useTranslation: () => ({ t: i18n.t }) }));
vi.mock("../../api/admin-ops");
vi.mock("../../api/version");

import * as adminOpsModule from "../../api/admin-ops";
import * as versionModule from "../../api/version";
import { SystemHealthDialog } from "./SystemHealthDialog";

describe("SystemHealthDialog language refresh (audit M-479)", () => {
  beforeEach(() => {
    i18n.t = (key, fallbackOrOptions) =>
      typeof fallbackOrOptions === "string" ? fallbackOrOptions : key;
    vi.mocked(adminOpsModule.adminOpsApi.getSystemHealth).mockResolvedValue({
      components: [],
      recent_events: [],
    });
    vi.mocked(versionModule.versionApi.getVersion).mockResolvedValue({
      app_version: "1.0.0",
      commit_short: "abc1234",
    });
  });

  it("re-fetches the snapshot when t changes identity", async () => {
    const { rerender } = render(<SystemHealthDialog isOpen onClose={vi.fn()} />);
    await waitFor(() =>
      expect(adminOpsModule.adminOpsApi.getSystemHealth).toHaveBeenCalledTimes(1)
    );

    // What react-i18next does on a language change: a new t function.
    i18n.t = (key, fallbackOrOptions) =>
      typeof fallbackOrOptions === "string" ? fallbackOrOptions : `[de] ${key}`;
    rerender(<SystemHealthDialog isOpen onClose={vi.fn()} />);

    await waitFor(() =>
      expect(adminOpsModule.adminOpsApi.getSystemHealth).toHaveBeenCalledTimes(2)
    );
  });
});
