/**
 * AuthGate — issue #2164, extended for issue #2345.
 *
 * The session-restore state is the app's first paint. It used to render an
 * empty `<div aria-busy="true">`: nothing was announced by assistive tech, a
 * stalled restore showed a blank page and the shell's `main` landmark was
 * missing entirely. These tests pin the replacement contract: an announced,
 * translated status region plus a `main` landmark for the state in which the
 * authenticated shell (and with it the shell's own landmark) does not exist yet.
 *
 * #2345 adds two sub-states to the same first paint: after 5 s a *slow* hint
 * with actions (still one text region), and after 8 s / on 5xx a *failed*
 * state that must not silently redirect to /login.
 */

import { fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter, Route, Routes, useLocation } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { AuthGate } from "./AuthGate";
import { useAuth, type RestoreState } from "../../context/AuthContext";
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

/** The #2345 slow-state key. */
const SLOW_HINT_KEY = "sessionRestore.slowHint";

function makeRestore(overrides: Partial<RestoreState> = {}): RestoreState {
  return { phase: "pending", failure: null, retry: vi.fn(), ...overrides };
}

function stubAuth(
  state: Pick<ReturnType<typeof useAuth>, "status" | "isAuthenticated"> &
    Partial<Pick<ReturnType<typeof useAuth>, "restore">>
): void {
  vi.mocked(useAuth).mockReturnValue({
    ...state,
    restore: state.restore ?? makeRestore(),
  } as ReturnType<typeof useAuth>);
}

/** Echoes the `from` location AuthGate hands to /login. */
function LoginProbe(): JSX.Element {
  const location = useLocation();
  const from = (
    location.state as
      { from?: { pathname: string; search?: string; hash?: string } } | null | undefined
  )?.from;
  return (
    <div data-testid="login-stub">
      {from ? `${from.pathname}${from.search ?? ""}${from.hash ?? ""}` : "no-from"}
    </div>
  );
}

function renderGate(initialEntry = "/requirements"): void {
  render(
    <MemoryRouter initialEntries={[initialEntry]}>
      <Routes>
        <Route path="/login" element={<LoginProbe />} />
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

  it("keeps the #2345 restore copy in both locales", () => {
    const read = (locale: unknown, key: string): string => {
      if (typeof locale !== "object" || locale === null) return "";
      const namespace = (locale as Record<string, unknown>).sessionRestore;
      if (typeof namespace !== "object" || namespace === null) return "";
      const value = (namespace as Record<string, unknown>)[key];
      return typeof value === "string" ? value : "";
    };

    for (const key of [
      "slowHint",
      "serverError",
      "rateLimitedError",
      "networkError",
      "retry",
      "toLogin",
    ]) {
      expect(read(de, key), `de.json sessionRestore.${key}`).not.toBe("");
      expect(read(en, key), `en.json sessionRestore.${key}`).not.toBe("");
    }
  });
});

describe("AuthGate slow restore (#2345)", () => {
  it("shows the slow hint with actions outside the single status region", () => {
    stubAuth({
      status: "restoring",
      isAuthenticated: false,
      restore: makeRestore({ phase: "slow" }),
    });
    renderGate();

    const region = screen.getByTestId("auth-restoring");
    expect(screen.getAllByRole("status")).toHaveLength(1);
    expect(region).toHaveTextContent(SLOW_HINT_KEY);
    // No longer purely busy: the UI now offers a way out.
    expect(region).toHaveAttribute("aria-busy", "false");

    const actions = screen.getByTestId("auth-restoring-slow");
    expect(region).not.toContainElement(actions);
    expect(screen.getByRole("main")).toContainElement(actions);
    expect(actions).toContainElement(screen.getByTestId("auth-restore-retry"));
    expect(actions).toContainElement(screen.getByTestId("auth-restore-login"));
  });

  it("retries through restore.retry from the slow state", () => {
    const retry = vi.fn();
    stubAuth({
      status: "restoring",
      isAuthenticated: false,
      restore: makeRestore({ phase: "slow", retry }),
    });
    renderGate();

    fireEvent.click(screen.getByTestId("auth-restore-retry"));

    expect(retry).toHaveBeenCalledTimes(1);
  });
});

describe("AuthGate failed restore (#2345)", () => {
  it.each([
    ["server", "sessionRestore.serverError"],
    ["network", "sessionRestore.networkError"],
    // #2597: a throttled probe is transient, not a logout.
    ["rate_limited", "sessionRestore.rateLimitedError"],
  ] as const)("renders a %s failure as an alert instead of redirecting", (failure, key) => {
    stubAuth({
      status: "anonymous",
      isAuthenticated: false,
      restore: makeRestore({ phase: "failed", failure }),
    });
    renderGate();

    // The whole point: no silent /login redirect on an outage.
    expect(screen.queryByTestId("login-stub")).toBeNull();

    const alert = screen.getByRole("alert");
    expect(alert).toBe(screen.getByTestId("auth-restore-failed"));
    expect(alert).toHaveTextContent(key);
    expect(screen.getByRole("main")).toContainElement(alert);
    expect(screen.getByTestId("auth-restore-retry")).toBeInTheDocument();
    expect(screen.getByTestId("auth-restore-login")).toBeInTheDocument();
  });

  it("retries through restore.retry", () => {
    const retry = vi.fn();
    stubAuth({
      status: "anonymous",
      isAuthenticated: false,
      restore: makeRestore({ phase: "failed", failure: "server", retry }),
    });
    renderGate();

    fireEvent.click(screen.getByTestId("auth-restore-retry"));

    expect(retry).toHaveBeenCalledTimes(1);
  });

  it("navigates to /login carrying the current location as state.from", () => {
    stubAuth({
      status: "anonymous",
      isAuthenticated: false,
      restore: makeRestore({ phase: "failed", failure: "network" }),
    });
    renderGate("/requirements/req-9?tab=trace#links");

    fireEvent.click(screen.getByTestId("auth-restore-login"));

    expect(screen.getByTestId("login-stub")).toHaveTextContent(
      "/requirements/req-9?tab=trace#links"
    );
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
