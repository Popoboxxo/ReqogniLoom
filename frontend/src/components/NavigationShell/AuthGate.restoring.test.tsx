/**
 * AuthGate — issue #2164.
 *
 * The session-restore state is the app's first paint. It used to render an
 * empty `<div aria-busy="true">`: nothing was announced by assistive tech, a
 * stalled restore showed a blank page and the shell's `main` landmark was
 * missing entirely. These tests pin the replacement contract: an announced,
 * translated status region plus a `main` landmark for the state in which the
 * authenticated shell (and with it the shell's own landmark) does not exist yet.
 */

import { render, screen } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { AuthGate } from "./AuthGate";
import { useAuth } from "../../context/AuthContext";
import de from "../../i18n/locales/de.json";
import en from "../../i18n/locales/en.json";

vi.mock("../../context/AuthContext", () => ({
  useAuth: vi.fn(),
}));

// The component must not hardcode copy: the stub echoes the key, so a
// non-empty status text proves which translation key was requested.
vi.mock("react-i18next", () => ({
  useTranslation: () => ({ t: (key: string) => key }),
}));

/** The key AuthGate asks for while `status === "restoring"`. */
const RESTORING_KEY = "restoringSession";

function stubAuth(state: Pick<ReturnType<typeof useAuth>, "status" | "isAuthenticated">): void {
  vi.mocked(useAuth).mockReturnValue(state as ReturnType<typeof useAuth>);
}

function renderGate(initialEntry = "/requirements"): void {
  render(
    <MemoryRouter initialEntries={[initialEntry]}>
      <Routes>
        <Route path="/login" element={<div data-testid="login-stub" />} />
        <Route
          path="*"
          element={
            <AuthGate>
              <p data-testid="protected-content" />
            </AuthGate>
          }
        />
      </Routes>
    </MemoryRouter>
  );
}

beforeEach(() => {
  vi.clearAllMocks();
});

describe("AuthGate restoring state", () => {
  it("announces the wait through a live status region", () => {
    stubAuth({ status: "restoring", isAuthenticated: false });
    renderGate();

    const region = screen.getByTestId("auth-restoring");
    // One region, both roles of the contract: `status` makes it a live region
    // (implicit aria-live=polite), the explicit attribute keeps it independent
    // of implicit-role mappings of the surrounding landmark.
    expect(screen.getByRole("status")).toBe(region);
    expect(region).toHaveAttribute("aria-live", "polite");
    expect(region).toHaveAttribute("aria-busy", "true");
  });

  it("renders a non-empty, translated message instead of an empty div", () => {
    stubAuth({ status: "restoring", isAuthenticated: false });
    renderGate();

    const region = screen.getByTestId("auth-restoring");
    expect(region.textContent?.trim()).not.toBe("");
    expect(region).toHaveTextContent(RESTORING_KEY);
  });

  it("provides the main landmark before the authenticated shell exists", () => {
    stubAuth({ status: "restoring", isAuthenticated: false });
    renderGate();

    const main = screen.getByTestId("auth-restoring-main");
    // The shell's own landmark selector (`main[role="main"]`) must already
    // match here — E2E specs gate on it right after navigation.
    expect(screen.getByRole("main")).toBe(main);
    expect(main.tagName).toBe("MAIN");
    expect(main).toHaveAttribute("role", "main");
    expect(main).toContainElement(screen.getByTestId("auth-restoring"));
  });

  it("keeps the restoring message in both locales", () => {
    const message = (locale: unknown): string => {
      if (typeof locale !== "object" || locale === null) return "";
      const value = (locale as Record<string, unknown>)[RESTORING_KEY];
      return typeof value === "string" ? value : "";
    };

    expect(message(de)).not.toBe("");
    expect(message(en)).not.toBe("");
  });
});

describe("AuthGate other states", () => {
  it("renders the protected content without a status region when authenticated", () => {
    stubAuth({ status: "authenticated", isAuthenticated: true });
    renderGate();

    expect(screen.getByTestId("protected-content")).toBeInTheDocument();
    expect(screen.queryByRole("status")).toBeNull();
    // The shell owns the landmark in this state; the gate adds none.
    expect(screen.queryByRole("main")).toBeNull();
  });

  it("redirects to /login without rendering a main landmark when unauthenticated", () => {
    stubAuth({ status: "anonymous", isAuthenticated: false });
    renderGate();

    expect(screen.getByTestId("login-stub")).toBeInTheDocument();
    expect(screen.queryByRole("main")).toBeNull();
  });
});
