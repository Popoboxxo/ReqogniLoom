/**
 * G5.2 (#1405 R1-03) — a successful ADR create confirms itself with the
 * project's shared success toast (`components/shared/Toast/useToast`).
 *
 * Before this change `handleCreateNew` navigated to the new ADR silently: the
 * row appeared with no statement that the write had landed. The test drives
 * the real create dialog through the Save button (the shortcut path is
 * covered by `AdrEditors.save-shortcut.test.tsx`) and asserts the translated
 * message is announced as a `status` live region.
 *
 * Mock setup mirrors `AdrEditors.save-shortcut.test.tsx`; only the i18n stub
 * differs — it resolves real German copy so a wrong key would fail here
 * instead of rendering the key as visible text.
 */

import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("react-i18next", () => ({
  useTranslation: () => ({
    t: (key: string, fallback?: unknown) =>
      resolveLocaleKey(key) ?? (typeof fallback === "string" ? fallback : key),
    i18n: { language: "de" },
  }),
}));

const navigateMock = vi.fn();
vi.mock("react-router-dom", () => ({
  useParams: () => ({ id: undefined }),
  useNavigate: () => navigateMock,
}));

const useWorkspaceMock = vi.fn();
vi.mock("../../context/WorkspaceContext", () => ({
  useWorkspace: () => useWorkspaceMock(),
  useOptionalWorkspace: () => useWorkspaceMock(),
}));

vi.mock("../../hooks/useHasRole", () => ({
  useHasRole: () => () => true,
}));

vi.mock("./useAdrData", () => ({
  useAdrData: () => ({
    items: [],
    item: null,
    isLoading: false,
    error: null,
    refresh: vi.fn(),
  }),
}));

const createMock = vi.fn();
vi.mock("../../api/adrs", () => ({
  adrsApi: { create: (...args: unknown[]) => createMock(...args) },
}));

vi.mock("./AdrList", () => ({ AdrList: () => null }));
vi.mock("./AdrArtifactForm", () => ({ AdrArtifactForm: () => null }));
vi.mock("./AdrSupersedePanel", () => ({ AdrSupersedePanel: () => null }));
vi.mock("../shared/ArtifactInspector", () => ({
  InspectorShell: () => null,
}));
vi.mock("../shared/TraceLinkPanel", () => ({ TraceLinkPanel: () => null }));
vi.mock("../shared/useInterviewStartCta", () => ({
  useInterviewStartCta: () => ({ label: "Interview", onClick: () => {} }),
}));
vi.mock("../shared/TraceSpine", () => ({
  TraceSpine: () => null,
  TraceSpineFooter: () => null,
  useDerivationChain: () => ({
    stations: [],
    isLoading: false,
    error: null,
    isOpenable: () => false,
    resolveEntry: () => null,
  }),
}));

import AdrEditors from "./AdrEditors";
import { resolveLocaleKey } from "../../test/i18n-test-helpers";

const WS = { id: "ws-1", name: "WS", preset: "standard" };

describe("AdrEditors create success toast (G5.2)", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    createMock.mockResolvedValue({ id: "adr-1" });
    useWorkspaceMock.mockReturnValue({ activeWorkspace: WS });
  });

  it("shows the translated success toast after a successful create", async () => {
    const user = userEvent.setup();
    render(<AdrEditors />);

    await user.click(screen.getByTestId("create-adr-btn"));
    await user.type(screen.getByTestId("adr-new-title-input"), "Neuer ADR");
    await user.click(screen.getByTestId("adr-new-save-btn"));

    await waitFor(() => expect(createMock).toHaveBeenCalledTimes(1));

    const toast = await screen.findByTestId("adr-create-toast");
    expect(toast).toHaveTextContent("ADR angelegt.");
    expect(toast).toHaveAttribute("role", "status");
    expect(navigateMock).toHaveBeenCalledWith("/adrs/adr-1");
  });

  it("does not show a success toast when the create fails", async () => {
    createMock.mockRejectedValue(new Error("rejected"));
    const user = userEvent.setup();
    render(<AdrEditors />);

    await user.click(screen.getByTestId("create-adr-btn"));
    await user.type(screen.getByTestId("adr-new-title-input"), "Neuer ADR");
    await user.click(screen.getByTestId("adr-new-save-btn"));

    await waitFor(() => expect(createMock).toHaveBeenCalledTimes(1));
    await waitFor(() => expect(navigateMock).not.toHaveBeenCalled());
    expect(screen.queryByTestId("adr-create-toast")).not.toBeInTheDocument();
  });
});
