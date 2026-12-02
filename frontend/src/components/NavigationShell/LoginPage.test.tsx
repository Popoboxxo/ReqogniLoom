import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes, useLocation } from "react-router-dom";
import { describe, it, expect, vi, beforeEach } from "vitest";
import { LoginPage } from "./LoginPage";
import { bannersApi, type LoginBanner } from "../../api/banners";
import { versionApi } from "../../api/version";
import { useAuth, type LoginOutcome } from "../../context/AuthContext";
import { MfaLoginError } from "../../api/mfa";
import deLocale from "../../i18n/locales/de.json";
import enLocale from "../../i18n/locales/en.json";

vi.mock("../../api/banners", () => ({
  bannersApi: { getLoginBanner: vi.fn() },
}));

vi.mock("../../api/version", () => ({
  versionApi: { getVersion: vi.fn() },
}));

vi.mock("../../context/AuthContext", () => ({
  useAuth: vi.fn(),
}));

vi.mock("react-i18next", () => ({
  useTranslation: () => ({
    t: (key: string, options?: string | Record<string, unknown>) =>
      typeof options === "string"
        ? options
        : `${key}${options ? `:${JSON.stringify(options)}` : ""}`,
  }),
}));

const DISMISSIBLE_BANNER: LoginBanner = {
  id: "banner-1",
  level: "warning",
  message: "Maintenance tonight",
  dismissible: true,
  updated_at: "2026-08-23T10:00:00Z",
};

/** The key LoginPage writes on dismiss — spec: `scope=global-login`. */
const DISMISS_KEY = `banner-dismissed-global-login-${DISMISSIBLE_BANNER.id}-${DISMISSIBLE_BANNER.updated_at}`;

function renderLoginPage(): void {
  render(
    <MemoryRouter>
      <LoginPage />
    </MemoryRouter>
  );
}

/**
 * Render and let the two non-blocking public fetches (version, login banner)
 * settle inside `act`.
 *
 * The #2119 blocks assert synchronously right after mount; without this drain
 * their post-render state updates land after the test body and React logs an
 * `act(...)` console warning. A macrotask inside `act` is the deterministic
 * way to flush those promise chains — asserting on a rendered marker instead
 * would only settle whichever fetch happens to render something.
 */
async function renderLoginPageSettled(): Promise<void> {
  renderLoginPage();
  await act(async () => {
    await new Promise((resolve) => setTimeout(resolve, 0));
  });
}

/**
 * Mount-time stubs shared by the #2119 blocks: the version and login-banner
 * endpoints are public and optional, and `useAuth` must exist before render.
 */
function stubPublicEndpoints(login: ReturnType<typeof vi.fn> = vi.fn()): void {
  vi.clearAllMocks();
  window.sessionStorage.clear();
  vi.mocked(versionApi.getVersion).mockResolvedValue({
    app_version: "1.0.0",
    commit_short: "abc1234",
  });
  vi.mocked(bannersApi.getLoginBanner).mockResolvedValue(null);
  vi.mocked(useAuth).mockReturnValue({
    login,
    completeMfaLogin: vi.fn(),
  } as unknown as ReturnType<typeof useAuth>);
}

/**
 * Read one `login.*` string out of a locale bundle.
 *
 * Narrowed explicitly rather than cast to `any` (the repo's explicit-any
 * ratchet is one-way): a missing or non-string leaf yields `""` so the
 * assertion message names the gap instead of throwing on property access.
 */
function readLoginString(locale: unknown, key: string): string {
  if (typeof locale !== "object" || locale === null) return "";
  const login = (locale as { login?: unknown }).login;
  if (typeof login !== "object" || login === null) return "";
  const value = (login as Record<string, unknown>)[key];
  return typeof value === "string" ? value : "";
}

describe("LoginPage banner", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    window.sessionStorage.clear();
    vi.mocked(versionApi.getVersion).mockResolvedValue({
      app_version: "1.0.0",
      commit_short: "abc1234",
    });
    vi.mocked(useAuth).mockReturnValue({
      login: vi.fn(),
      completeMfaLogin: vi.fn(),
    } as unknown as ReturnType<typeof useAuth>);
  });

  it("renders nothing when no login banner is configured", async () => {
    vi.mocked(bannersApi.getLoginBanner).mockResolvedValue(null);
    render(
      <MemoryRouter>
        <LoginPage />
      </MemoryRouter>
    );
    await waitFor(() => expect(bannersApi.getLoginBanner).toHaveBeenCalled());
    expect(screen.queryByTestId("login-page-banner")).toBeNull();
  });

  it("renders the banner message when configured", async () => {
    vi.mocked(bannersApi.getLoginBanner).mockResolvedValue(DISMISSIBLE_BANNER);
    renderLoginPage();
    expect(await screen.findByTestId("login-page-banner")).toHaveTextContent(
      "Maintenance tonight"
    );
  });

  it("shows a dismiss button when the banner is dismissible", async () => {
    vi.mocked(bannersApi.getLoginBanner).mockResolvedValue(DISMISSIBLE_BANNER);
    renderLoginPage();
    expect(await screen.findByTestId("login-page-banner-dismiss")).toHaveAttribute(
      "aria-label",
      "Dismiss"
    );
  });

  it("hides the dismiss button when the banner is not dismissible", async () => {
    vi.mocked(bannersApi.getLoginBanner).mockResolvedValue({
      ...DISMISSIBLE_BANNER,
      dismissible: false,
    });
    renderLoginPage();
    await screen.findByTestId("login-page-banner");
    expect(screen.queryByTestId("login-page-banner-dismiss")).toBeNull();
  });

  it("hides the banner and records the dismissal on click", async () => {
    vi.mocked(bannersApi.getLoginBanner).mockResolvedValue(DISMISSIBLE_BANNER);
    renderLoginPage();

    fireEvent.click(await screen.findByTestId("login-page-banner-dismiss"));

    expect(screen.queryByTestId("login-page-banner")).toBeNull();
    expect(window.sessionStorage.getItem(DISMISS_KEY)).toBe("1");
  });

  it("stays hidden on a fresh render when the dismissal is already stored", async () => {
    window.sessionStorage.setItem(DISMISS_KEY, "1");
    vi.mocked(bannersApi.getLoginBanner).mockResolvedValue(DISMISSIBLE_BANNER);
    renderLoginPage();

    await waitFor(() => expect(bannersApi.getLoginBanner).toHaveBeenCalled());
    await waitFor(() =>
      expect(screen.queryByTestId("login-page-banner")).toBeNull()
    );
  });

  it("reappears when the admin edits the banner (updated_at changes)", async () => {
    // The dismiss key embeds updated_at, so a stale dismissal must not
    // suppress a newly edited announcement.
    window.sessionStorage.setItem(DISMISS_KEY, "1");
    vi.mocked(bannersApi.getLoginBanner).mockResolvedValue({
      ...DISMISSIBLE_BANNER,
      message: "Maintenance moved to Friday",
      updated_at: "2026-08-24T09:00:00Z",
    });
    renderLoginPage();

    expect(await screen.findByTestId("login-page-banner")).toHaveTextContent(
      "Maintenance moved to Friday"
    );
  });

  it("renders the message as plain text, never as markup", async () => {
    // Deliberate security divergence from BannerStack: this endpoint is
    // unauthenticated, so its content must never render links or HTML.
    vi.mocked(bannersApi.getLoginBanner).mockResolvedValue({
      ...DISMISSIBLE_BANNER,
      message: "[click](https://evil.example) <b>bold</b>",
    });
    renderLoginPage();

    const banner = await screen.findByTestId("login-page-banner");
    expect(banner).toHaveTextContent("[click](https://evil.example) <b>bold</b>");
    expect(banner.querySelector("a")).toBeNull();
    expect(banner.querySelector("b")).toBeNull();
  });
});

describe("LoginPage password visibility toggle (#2119)", () => {
  beforeEach(() => stubPublicEndpoints());

  it("starts masked and keeps autoComplete=current-password", async () => {
    await renderLoginPageSettled();

    const field = screen.getByTestId("login-password-input");
    expect(field).toHaveAttribute("type", "password");
    // Regression guard: the reveal toggle must never cost the password
    // manager its ability to recognise this as the existing credential field.
    expect(field).toHaveAttribute("autoComplete", "current-password");
  });

  it("switches the field type password -> text -> password", async () => {
    await renderLoginPageSettled();
    const toggle = screen.getByTestId("login-password-visibility-toggle");

    fireEvent.click(toggle);
    expect(screen.getByTestId("login-password-input")).toHaveAttribute(
      "type",
      "text"
    );

    fireEvent.click(toggle);
    expect(screen.getByTestId("login-password-input")).toHaveAttribute(
      "type",
      "password"
    );
  });

  it("keeps the typed value and autoComplete while revealing", async () => {
    await renderLoginPageSettled();
    fireEvent.change(screen.getByTestId("login-password-input"), {
      target: { value: "s3cret-typo" },
    });

    fireEvent.click(screen.getByTestId("login-password-visibility-toggle"));

    const field = screen.getByTestId("login-password-input");
    expect(field).toHaveValue("s3cret-typo");
    expect(field).toHaveAttribute("autoComplete", "current-password");
  });

  it("describes the current state to assistive technology", async () => {
    await renderLoginPageSettled();
    const toggle = (): HTMLElement =>
      screen.getByTestId("login-password-visibility-toggle");

    expect(toggle()).toHaveAttribute("aria-pressed", "false");
    expect(toggle()).toHaveAttribute("aria-label", "login.passwordShow");

    fireEvent.click(toggle());

    // Both cues flip together: `aria-pressed` for AT that announces the toggle
    // state, the accessible name for the state itself ("Passwort verbergen").
    expect(toggle()).toHaveAttribute("aria-pressed", "true");
    expect(toggle()).toHaveAttribute("aria-label", "login.passwordHide");
  });

  it("is a plain button, never a submit control", async () => {
    await renderLoginPageSettled();
    expect(
      screen.getByTestId("login-password-visibility-toggle")
    ).toHaveAttribute("type", "button");
  });

  it.each([
    ["Enter", "{Enter}"],
    ["Space", " "],
  ])(
    "does not submit the form when %s activates the toggle",
    async (_label, keys) => {
      const login = vi.fn();
      stubPublicEndpoints(login);

      const user = userEvent.setup();
      await renderLoginPageSettled();
      // Filled in on purpose: with empty credentials a stray submit would only
      // fail validation, which would make the assertion below vacuous.
      fireEvent.change(screen.getByTestId("login-username-input"), {
        target: { value: "somebody" },
      });
      fireEvent.change(screen.getByTestId("login-password-input"), {
        target: { value: "secret-password" },
      });

      const toggle = screen.getByTestId("login-password-visibility-toggle");
      toggle.focus();
      expect(toggle).toHaveFocus();

      await user.keyboard(keys);

      expect(login).not.toHaveBeenCalled();
      expect(screen.queryByRole("alert")).toBeNull();
      // Proof the keystroke really activated the control — otherwise this test
      // would pass just as well as if the keypress had been swallowed.
      expect(
        screen.getByTestId("login-password-visibility-toggle")
      ).toHaveAttribute("aria-pressed", "true");
      expect(screen.getByTestId("login-password-input")).toHaveAttribute(
        "type",
        "text"
      );
    }
  );

  it("does not exist on the MFA step", async () => {
    stubPublicEndpoints(
      vi.fn().mockResolvedValue({
        kind: "mfa",
        challenge: "signed-challenge",
        methods: ["totp"],
      } satisfies LoginOutcome)
    );
    await renderLoginPageSettled();

    fireEvent.change(screen.getByTestId("login-username-input"), {
      target: { value: "mfa-user" },
    });
    fireEvent.change(screen.getByTestId("login-password-input"), {
      target: { value: "secret-password" },
    });
    fireEvent.click(screen.getByTestId("login-submit-button"));

    await screen.findByTestId("login-mfa-step");
    expect(screen.queryByTestId("login-password-input")).toBeNull();
    expect(screen.queryByTestId("login-password-visibility-toggle")).toBeNull();
  });
});

describe("LoginPage sign-in help (#2119)", () => {
  beforeEach(() => stubPublicEndpoints());

  it("points to the administration without rendering as an error", async () => {
    await renderLoginPageSettled();

    const hint = screen.getByTestId("login-help-hint");
    expect(hint).toHaveTextContent("login.helpHint");
    // Informational, not a failure: no alert/status role, so it is neither
    // announced as an error nor competing with a real login error message.
    expect(hint).not.toHaveAttribute("role");
    expect(hint.closest('[role="alert"]')).toBeNull();
  });

  it("renders no password-recovery link (there is no reset endpoint)", async () => {
    // Guards against re-introducing a dead-end "forgot password" affordance:
    // `/api/v1/auth/` exposes no reset route, so such a link could only lead
    // nowhere.
    await renderLoginPageSettled();

    const form = screen.getByTestId("login-username-input").closest("form");
    expect(form).not.toBeNull();
    expect(form?.querySelectorAll("a")).toHaveLength(0);
    expect(screen.queryByText(/forgot/i)).toBeNull();
    expect(screen.queryByText(/vergessen/i)).toBeNull();
    expect(
      screen.queryByRole("link", { name: /reset|zurücksetzen/i })
    ).toBeNull();
  });
});

describe("LoginPage login strings (#2119)", () => {
  it.each(["passwordShow", "passwordHide", "helpHint"])(
    "translates login.%s in both DE and EN",
    (key) => {
      const deValue = readLoginString(deLocale, key);
      const enValue = readLoginString(enLocale, key);

      expect(deValue, `de.json is missing login.${key}`).not.toBe("");
      expect(enValue, `en.json is missing login.${key}`).not.toBe("");
      // A copied-over German string would satisfy "present" but not
      // "translated", so the two values must differ.
      expect(deValue).not.toBe(enValue);
    }
  );
});

describe("LoginPage MFA second step", () => {
  const challenge = "signed-challenge";

  function setupAuth(outcome: LoginOutcome, complete = vi.fn()): void {
    vi.mocked(useAuth).mockReturnValue({
      login: vi.fn().mockResolvedValue(outcome),
      completeMfaLogin: complete,
    } as unknown as ReturnType<typeof useAuth>);
  }

  async function submitCredentials(): Promise<HTMLElement> {
    fireEvent.change(screen.getByTestId("login-username-input"), {
      target: { value: "e2e-mfa" },
    });
    fireEvent.change(screen.getByTestId("login-password-input"), {
      target: { value: "secret-password" },
    });
    fireEvent.click(screen.getByTestId("login-submit-button"));
    return screen.findByTestId("login-mfa-step");
  }

  beforeEach(() => {
    vi.clearAllMocks();
    window.sessionStorage.clear();
    vi.mocked(versionApi.getVersion).mockResolvedValue({
      app_version: "1.0.0",
      commit_short: "abc1234",
    });
    vi.mocked(bannersApi.getLoginBanner).mockResolvedValue(null);
  });

  it("renders the code step when the password needs a second factor", async () => {
    setupAuth({ kind: "mfa", challenge, methods: ["totp", "recovery_code"] });
    renderLoginPage();

    await submitCredentials();

    expect(screen.getByTestId("login-mfa-code-input")).toBeInTheDocument();
    expect(screen.queryByTestId("login-password-input")).toBeNull();
  });

  it("submits a TOTP code against the challenge", async () => {
    const complete = vi.fn().mockResolvedValue(undefined);
    setupAuth({ kind: "mfa", challenge, methods: ["totp"] }, complete);
    renderLoginPage();

    await submitCredentials();
    fireEvent.change(screen.getByTestId("login-mfa-code-input"), {
      target: { value: "123456" },
    });
    fireEvent.click(screen.getByTestId("login-mfa-submit"));

    await waitFor(() =>
      expect(complete).toHaveBeenCalledWith(challenge, { code: "123456" })
    );
  });

  it("switches to a recovery code and submits it", async () => {
    const complete = vi.fn().mockResolvedValue(undefined);
    setupAuth({ kind: "mfa", challenge, methods: ["totp", "recovery_code"] }, complete);
    renderLoginPage();

    await submitCredentials();
    fireEvent.click(screen.getByTestId("login-mfa-recovery-toggle"));
    fireEvent.change(screen.getByTestId("login-mfa-recovery-input"), {
      target: { value: "AAAA-BBBB-CCCC-DDDD" },
    });
    fireEvent.click(screen.getByTestId("login-mfa-submit"));

    await waitFor(() =>
      expect(complete).toHaveBeenCalledWith(challenge, {
        recoveryCode: "AAAA-BBBB-CCCC-DDDD",
      })
    );
  });

  it("shows an invalid-code error without losing the step", async () => {
    const complete = vi
      .fn()
      .mockRejectedValue(new MfaLoginError("MFA_INVALID_CODE", 401));
    setupAuth({ kind: "mfa", challenge, methods: ["totp"] }, complete);
    renderLoginPage();

    await submitCredentials();
    fireEvent.change(screen.getByTestId("login-mfa-code-input"), {
      target: { value: "000000" },
    });
    fireEvent.click(screen.getByTestId("login-mfa-submit"));

    expect(await screen.findByTestId("login-mfa-error")).toHaveTextContent(
      "login.mfa.invalidCode"
    );
    expect(screen.getByTestId("login-mfa-step")).toBeInTheDocument();
  });

  it("shows the lockout minutes from Retry-After", async () => {
    const complete = vi
      .fn()
      .mockRejectedValue(new MfaLoginError("MFA_LOCKED", 429, 120));
    setupAuth({ kind: "mfa", challenge, methods: ["totp"] }, complete);
    renderLoginPage();

    await submitCredentials();
    fireEvent.change(screen.getByTestId("login-mfa-code-input"), {
      target: { value: "000000" },
    });
    fireEvent.click(screen.getByTestId("login-mfa-submit"));

    expect(await screen.findByTestId("login-mfa-error")).toHaveTextContent(
      'login.mfa.locked:{"minutes":2}'
    );
  });

  it("returns to step one when the challenge expired", async () => {
    const complete = vi
      .fn()
      .mockRejectedValue(new MfaLoginError("MFA_CHALLENGE_INVALID", 401));
    setupAuth({ kind: "mfa", challenge, methods: ["totp"] }, complete);
    renderLoginPage();

    await submitCredentials();
    fireEvent.change(screen.getByTestId("login-mfa-code-input"), {
      target: { value: "000000" },
    });
    fireEvent.click(screen.getByTestId("login-mfa-submit"));

    await waitFor(() =>
      expect(screen.queryByTestId("login-mfa-step")).toBeNull()
    );
    expect(screen.getByTestId("login-password-input")).toBeInTheDocument();
  });

  it("shows the enrollment-required notice", async () => {
    setupAuth({ kind: "enroll", challenge });
    renderLoginPage();

    await submitCredentials();

    expect(screen.getByTestId("login-mfa-step")).toHaveTextContent(
      "login.mfa.enrollRequired"
    );
  });
});

describe("#2142 — the login redirect resumes the full intended location", () => {
  function LocationProbe(): JSX.Element {
    const location = useLocation();
    return (
      <div data-testid="location-probe">
        {location.pathname}
        {location.search}
        {location.hash}
      </div>
    );
  }

  it("returns to the deep link after login, including search and hash", async () => {
    // A mid-session 401 used to redirect with `{ sessionExpired: true }` only,
    // so LoginPage fell back to "/" and a /requirements/<id> deep link was lost
    // (#2142). AuthGate already passed the whole Location; onUnauthorized now
    // does too, and this pins that the full target is used.
    stubPublicEndpoints(vi.fn().mockResolvedValue({ kind: "authenticated" }));

    render(
      <MemoryRouter
        initialEntries={[
          {
            pathname: "/login",
            state: {
              sessionExpired: true,
              from: {
                pathname: "/requirements/req-42",
                search: "?tab=trace",
                hash: "#links",
              },
            },
          },
        ]}
      >
        <Routes>
          <Route path="/login" element={<LoginPage />} />
          <Route path="*" element={<LocationProbe />} />
        </Routes>
      </MemoryRouter>
    );

    fireEvent.change(screen.getByTestId("login-username-input"), {
      target: { value: "admin" },
    });
    fireEvent.change(screen.getByTestId("login-password-input"), {
      target: { value: "pw" },
    });
    fireEvent.click(screen.getByTestId("login-submit-button"));

    expect(await screen.findByTestId("location-probe")).toHaveTextContent(
      "/requirements/req-42?tab=trace#links"
    );
  });
});
