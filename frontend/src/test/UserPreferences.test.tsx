/**
 * ARCH-L1-001 ReactFrontend — User-preference override tests (REQ-L1-027).
 *
 * leaf_id: COMP-RF-001 (NavigationShell — WorkspaceContext)
 * req_id:  REQ-L1-027 (Per-user visibility overrides)
 *
 * Verifies that:
 *   - When no preference row exists (404) → preset defaults apply.
 *   - When a user override exists → it beats the preset for the same key.
 *   - setFeatureVisible persists the change via preferencesApi.update.
 *   - The master "hide all optional" toggle wins over per-feature overrides.
 */

import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, screen, waitFor, act, renderHook } from "@testing-library/react";
import { I18nextProvider, initReactI18next } from "react-i18next";
import i18next from "i18next";
import de from "../i18n/locales/de.json";
import en from "../i18n/locales/en.json";
import { AuthProvider } from "../context/AuthContext";
import { WorkspaceProvider, useWorkspace } from "../context/WorkspaceContext";
import { ThemeProvider } from "../context/ThemeContext";
import { useWorkspacePreferences } from "../hooks/useWorkspacePreferences";
import type { Workspace } from "../types";
import UserProfileSettings from "../components/UserProfileSettings/UserProfileSettings";

// Plan C / T-C4-2: the visibility rows' artifact-type names must come from the
// locale bundle. This file mounts the page directly, so stub its heavy child
// sections (each owns its own API/Token/memory wiring and has its own tests).
vi.mock("../components/UserProfileSettings/ApiKeysSection", () => ({
  ApiKeysSection: () => null,
}));
vi.mock("../components/UserProfileSettings/IdentifiersSection", () => ({
  IdentifiersSection: () => null,
}));
vi.mock("../components/UserProfileSettings/MemorySection", () => ({
  MemorySection: () => null,
}));
vi.mock("../components/UserProfileSettings/NotificationsSection", () => ({
  NotificationsSection: () => null,
}));
vi.mock("../components/UserProfileSettings/ProfileSection", () => ({
  ProfileSection: () => null,
}));
vi.mock("../components/UserProfileSettings/TreeDisplaySection", () => ({
  TreeDisplaySection: () => null,
}));
vi.mock("../components/shared/PreferenceLevelSection/PreferenceLevelSection", () => ({
  PreferenceLevelSection: () => null,
}));

// Real i18next instance with the shipped locale bundles: a fallback-only mock
// would render whatever the `t()` call's own default is and pass regardless of
// what the locale files actually contain.
const profileI18n = i18next.createInstance();
void profileI18n.use(initReactI18next).init({
  resources: {
    de: { translation: de },
    en: { translation: en },
  },
  lng: "de",
  fallbackLng: "en",
  interpolation: { escapeValue: false },
});

// jsdom in this test runtime does not provide window.localStorage (Node's
// --localstorage-file experimental flag is not set), which ThemeProvider
// (now a WorkspaceProvider dependency, #568 phase 1) reads synchronously on
// mount. Polyfill a minimal in-memory implementation so it does not throw.
function installLocalStorageStub(): void {
  const store = new Map<string, string>();
  Object.defineProperty(window, "localStorage", {
    configurable: true,
    value: {
      getItem: (key: string) => store.get(key) ?? null,
      setItem: (key: string, value: string) => void store.set(key, value),
      removeItem: (key: string) => void store.delete(key),
      clear: () => store.clear(),
    },
  });
}

// ---------------------------------------------------------------------------
// Mock preferences API
// ---------------------------------------------------------------------------

type RawKey = "adr" | "risk" | "issue" | "diagrams" | "icds" | "metrics" | "_hide_all_optional";

type Wrapped = {
  overrides: Partial<Record<"adr" | "risk" | "issue" | "diagrams" | "icds" | "metrics", boolean>>;
  hideAllOptional: boolean;
};

function wrapPref(raw: Partial<Record<RawKey, boolean>>): Wrapped {
  const overrides: Wrapped["overrides"] = {};
  for (const f of ["adr", "risk", "issue", "diagrams", "icds", "metrics"] as const) {
    const val = raw[f];
    if (typeof val === "boolean") overrides[f] = val;
  }
  return { overrides, hideAllOptional: raw._hide_all_optional === true };
}

// Single-value mock: the test sets the "next return" before the test
// runs.  Every .get() call resolves to that same payload (the test does
// not distinguish between the DEFAULT_WORKSPACE fetch and the real
// workspace fetch — both should return the same preference).
let nextGetReturn: Wrapped | null = wrapPref({});
let nextUpdateReturn: Wrapped | null = null;

// Issue #2156: the client must survive a GET that resolves AFTER a local
// mutation. When `holdGets` is set, `.get()` returns a promise the test
// resolves by hand, so a read can be issued first and settled last.
let holdGets = false;
const pendingGetResolvers: Array<(value: Wrapped | null) => void> = [];

// The workspace id is recorded but not used to vary the answer (see above);
// declaring it keeps `mock.calls` typed as `[string][]`, which is what lets a
// test inspect WHICH workspace a read was issued for.
const mockGet = vi.fn(async (_workspaceId: string) => {
  if (!holdGets) return nextGetReturn;
  return new Promise<Wrapped | null>((resolve) => {
    pendingGetResolvers.push(resolve);
  });
});
const mockUpdate = vi.fn(async (_ws: string, payload: Partial<Record<RawKey, boolean>>) => {
  if (nextUpdateReturn) return nextUpdateReturn;
  return wrapPref(payload);
});

vi.mock("../api/preferences", () => ({
  preferencesApi: {
    // Mirror the real signatures (preferencesApi.get/update) instead of
    // spreading an `unknown[]`: a signature-less spread cannot be checked
    // against the zero-parameter `vi.fn` above.
    get: (workspaceId: string) => mockGet(workspaceId),
    update: (workspaceId: string, visibility: Partial<Record<RawKey, boolean>>) =>
      mockUpdate(workspaceId, visibility),
  },
  OPTIONAL_FEATURES: ["adr", "risk", "issue", "diagrams", "icds", "metrics"] as const,
}));

// workspacesApi.list is called by the WorkspaceContext bootstrap effect
// after auth.  Mock it so we don't hit the network, AND so it returns the
// same workspace the test's ControlledWorkspace would set — otherwise the
// bootstrap effect (which sets activeWorkspace from the API result) would
// overwrite the test's setActiveWorkspace call.
let nextListResult: unknown = { count: 0, next: null, previous: null, results: [] };
vi.mock("../api/workspaces", () => ({
  workspacesApi: {
    list: vi.fn(async () => nextListResult),
    // reloadWorkspaces (Task 1 fix) now calls listAll() instead of list() to
    // avoid silently truncating the workspace switcher to page 1 — mirror
    // the same single-page `nextListResult.results` here for these tests.
    listAll: vi.fn(async () => (nextListResult as { results?: unknown[] }).results ?? []),
    create: vi.fn(),
    update: vi.fn(),
    setPreset: vi.fn(),
    closeWorkspace: vi.fn(),
    reactivateWorkspace: vi.fn(),
    deleteWorkspace: vi.fn(),
  },
}));

// ---------------------------------------------------------------------------
// Test components
// ---------------------------------------------------------------------------

function VisibilityDisplay({ feature }: { feature: string }): JSX.Element {
  const { isFeatureVisible } = useWorkspace();
  return (
    <span data-testid={`visible-${feature}`}>
      {isFeatureVisible(feature) ? "visible" : "hidden"}
    </span>
  );
}

function AllOptionalDisplay(): JSX.Element {
  const { isFeatureVisible } = useWorkspace();
  return (
    <div>
      <span data-testid="visible-adr">{isFeatureVisible("adr") ? "visible" : "hidden"}</span>
      <span data-testid="visible-risk">{isFeatureVisible("risk") ? "visible" : "hidden"}</span>
      <span data-testid="visible-issue">{isFeatureVisible("issue") ? "visible" : "hidden"}</span>
      <span data-testid="visible-diagrams">
        {isFeatureVisible("diagrams") ? "visible" : "hidden"}
      </span>
      <span data-testid="visible-icds">{isFeatureVisible("icds") ? "visible" : "hidden"}</span>
      <span data-testid="visible-metrics">
        {isFeatureVisible("metrics") ? "visible" : "hidden"}
      </span>
    </div>
  );
}

function SetterButton({
  feature,
  value,
}: {
  feature: "adr" | "risk" | "issue" | "diagrams" | "icds" | "metrics";
  value: boolean;
}): JSX.Element {
  const { setFeatureVisible } = useWorkspace();
  return (
    <button
      data-testid={`set-${feature}-${String(value)}`}
      onClick={() => void setFeatureVisible(feature, value)}
    >
      set
    </button>
  );
}

function OverrideHarness({
  feature,
}: {
  feature: "adr" | "risk" | "issue" | "diagrams" | "icds" | "metrics";
}): JSX.Element {
  const { setFeatureVisible, resetFeatureOverride, isFeatureOverridden } = useWorkspace();
  return (
    <div>
      <span data-testid={`overridden-${feature}`}>
        {isFeatureOverridden(feature) ? "overridden" : "from-preset"}
      </span>
      <button
        data-testid={`toggle-${feature}`}
        onClick={() => void setFeatureVisible(feature, false)}
      >
        toggle
      </button>
      <button data-testid={`reset-${feature}`} onClick={() => void resetFeatureOverride(feature)}>
        reset
      </button>
    </div>
  );
}

function MasterToggle(): JSX.Element {
  const { hideAllOptional, setHideAllOptional } = useWorkspace();
  return (
    <div>
      <span data-testid="hide-all-state">{hideAllOptional ? "hidden" : "shown"}</span>
      <button
        data-testid="toggle-hide-all"
        onClick={() => void setHideAllOptional(!hideAllOptional)}
      >
        toggle
      </button>
    </div>
  );
}

function ControlledWorkspace({ preset: _preset }: { preset: Workspace["preset"] }): JSX.Element {
  // The active workspace is driven by the workspacesApi.list mock.
  // Tests set ``nextListResult`` before render to inject the desired
  // workspace (id="ws-test") with the target preset.
  return <AllOptionalDisplay />;
}

function setListWorkspace(preset: Workspace["preset"]): void {
  nextListResult = {
    count: 1,
    next: null,
    previous: null,
    results: [
      {
        id: "ws-test",
        name: "Test",
        preset,
        terminology_profile: "se_mode",
        language: "en",
        is_active: true,
        closed_at: null,
        closed_by: null,
        created_at: "2026-01-01T00:00:00Z",
        updated_at: "2026-01-01T00:00:00Z",
      },
    ],
  };
}

// ---------------------------------------------------------------------------
// Tests
// ---------------------------------------------------------------------------

describe("WorkspaceContext / User-preference overrides (REQ-L1-027)", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    nextGetReturn = wrapPref({}); // default: no overrides
    nextUpdateReturn = null;
    holdGets = false;
    pendingGetResolvers.length = 0;
    sessionStorage.clear();
    installLocalStorageStub();
    // AuthProvider restores the session via GET /auth/me/ (httpOnly cookie,
    // REQ-052). Return a user so isAuthenticated becomes true and the
    // WorkspaceContext bootstrap/preference effects run. Non-auth API calls in
    // these tests go through mocked api modules, not fetch.
    vi.stubGlobal(
      "fetch",
      vi.fn(
        async () =>
          ({
            ok: true,
            status: 200,
            json: async () => ({
              user: {
                id: "u-1",
                username: "tester",
                email: "t@x",
                first_name: "",
                last_name: "",
                is_active: true,
                tenant_id: null,
                roles: ["admin"],
              },
              tenant_id: null,
              roles: ["admin"],
            }),
          }) as unknown as Response
      )
    );
  });

  it("falls back to preset when no preference exists (404 → null)", async () => {
    nextGetReturn = null; // 404 → null
    setListWorkspace("standard");

    render(
      <AuthProvider>
        <ThemeProvider>
          <WorkspaceProvider>
            <ControlledWorkspace preset="standard" />
          </WorkspaceProvider>
        </ThemeProvider>
      </AuthProvider>
    );

    // standard preset → all 6 visible
    await waitFor(() => {
      expect(mockGet).toHaveBeenCalled();
    });
    expect(screen.getByTestId("visible-adr").textContent).toBe("visible");
    expect(screen.getByTestId("visible-risk").textContent).toBe("visible");
    expect(screen.getByTestId("visible-issue").textContent).toBe("visible");
    expect(screen.getByTestId("visible-diagrams").textContent).toBe("visible");
    expect(screen.getByTestId("visible-icds").textContent).toBe("visible");
    expect(screen.getByTestId("visible-metrics").textContent).toBe("visible");
  });

  it("user override beats preset: standard preset + adr=false override → adr hidden", async () => {
    nextGetReturn = wrapPref({ adr: false });
    setListWorkspace("standard");

    render(
      <AuthProvider>
        <ThemeProvider>
          <WorkspaceProvider>
            <ControlledWorkspace preset="standard" />
          </WorkspaceProvider>
        </ThemeProvider>
      </AuthProvider>
    );

    await waitFor(() => {
      expect(screen.getByTestId("visible-adr").textContent).toBe("hidden");
    });
    // other features still come from preset (standard → visible)
    expect(screen.getByTestId("visible-risk").textContent).toBe("visible");
    expect(screen.getByTestId("visible-diagrams").textContent).toBe("visible");
  });

  it("user override beats preset: minimal preset + risk=true override → risk visible", async () => {
    nextGetReturn = wrapPref({ risk: true });
    setListWorkspace("minimal");

    render(
      <AuthProvider>
        <ThemeProvider>
          <WorkspaceProvider>
            <ControlledWorkspace preset="minimal" />
          </WorkspaceProvider>
        </ThemeProvider>
      </AuthProvider>
    );

    // Wait for the minimal preset to take effect (adr must be hidden).
    await waitFor(() => {
      expect(screen.getByTestId("visible-adr").textContent).toBe("hidden");
    });
    // risk override beats the minimal preset default (risk=false).
    // Issue #789: `adr` above settles via the workspace-bootstrap effect
    // (activeWorkspace.preset), while `risk` here settles via the
    // INDEPENDENT user-preference-fetch effect (preferencesApi.get). The
    // two async chains are not ordered relative to each other, so waiting
    // for `adr` does not guarantee the override for `risk` has already
    // landed — this needs its own waitFor instead of a synchronous
    // assertion right after the one above.
    await waitFor(() => {
      expect(screen.getByTestId("visible-risk").textContent).toBe("visible");
    });
    // other features still follow the minimal preset (all false).
    expect(screen.getByTestId("visible-issue").textContent).toBe("hidden");
    expect(screen.getByTestId("visible-diagrams").textContent).toBe("hidden");
    expect(screen.getByTestId("visible-icds").textContent).toBe("hidden");
    expect(screen.getByTestId("visible-metrics").textContent).toBe("hidden");
  });

  it("setFeatureVisible updates local state and calls preferencesApi.update", async () => {
    nextGetReturn = null;
    setListWorkspace("standard");

    function Harness(): JSX.Element {
      return (
        <>
          <VisibilityDisplay feature="adr" />
          <SetterButton feature="adr" value={false} />
        </>
      );
    }

    render(
      <AuthProvider>
        <ThemeProvider>
          <WorkspaceProvider>
            <Harness />
          </WorkspaceProvider>
        </ThemeProvider>
      </AuthProvider>
    );

    // initial: standard preset → adr visible
    await waitFor(() => {
      expect(screen.getByTestId("visible-adr").textContent).toBe("visible");
    });
    // Wait until the real workspace (ws-test) is active — the preference effect
    // only queries once the workspace list has loaded post-auth. Otherwise the
    // click would run against the DEFAULT_WORKSPACE placeholder.
    await waitFor(() => {
      expect(mockGet).toHaveBeenCalledWith("ws-test");
    });

    // click → calls setFeatureVisible("adr", false)
    await act(async () => {
      screen.getByTestId("set-adr-false").click();
    });

    await waitFor(() => {
      expect(mockUpdate).toHaveBeenCalledWith("ws-test", {
        adr: false,
      });
    });
    // Optimistic local update
    expect(screen.getByTestId("visible-adr").textContent).toBe("hidden");
  });

  it("hideAllOptional master toggle hides all 6 optional features regardless of preset", async () => {
    nextGetReturn = wrapPref({ _hide_all_optional: true });
    setListWorkspace("standard");

    function Harness(): JSX.Element {
      return (
        <>
          <ControlledWorkspace preset="standard" />
          <MasterToggle />
        </>
      );
    }

    render(
      <AuthProvider>
        <ThemeProvider>
          <WorkspaceProvider>
            <Harness />
          </WorkspaceProvider>
        </ThemeProvider>
      </AuthProvider>
    );

    await waitFor(() => {
      expect(screen.getByTestId("hide-all-state").textContent).toBe("hidden");
    });
    // all 6 must be hidden even though standard preset says true
    expect(screen.getByTestId("visible-adr").textContent).toBe("hidden");
    expect(screen.getByTestId("visible-risk").textContent).toBe("hidden");
    expect(screen.getByTestId("visible-issue").textContent).toBe("hidden");
    expect(screen.getByTestId("visible-diagrams").textContent).toBe("hidden");
    expect(screen.getByTestId("visible-icds").textContent).toBe("hidden");
    expect(screen.getByTestId("visible-metrics").textContent).toBe("hidden");
  });

  it("setHideAllOptional persists via preferencesApi.update", async () => {
    nextGetReturn = null;
    setListWorkspace("standard");

    render(
      <AuthProvider>
        <ThemeProvider>
          <WorkspaceProvider>
            <MasterToggle />
          </WorkspaceProvider>
        </ThemeProvider>
      </AuthProvider>
    );

    await waitFor(() => {
      expect(mockGet).toHaveBeenCalled();
    });

    await act(async () => {
      screen.getByTestId("toggle-hide-all").click();
    });

    await waitFor(() => {
      expect(mockUpdate).toHaveBeenCalledWith("ws-test", {
        _hide_all_optional: true,
      });
    });
    expect(screen.getByTestId("hide-all-state").textContent).toBe("hidden");
  });

  // BUG-16 regression (docs/SYSTEMAUDIT_2026-08-18.md §4): resetFeatureOverride
  // used to call setFeatureVisible(feature, presetValue), which unconditionally
  // re-marked the feature as overridden — so isFeatureOverridden() stayed
  // true forever and the "reset" UI control could never become inactive
  // again. Verifies the override flag is actually cleared once the
  // effective value matches the preset again.
  it("resetFeatureOverride clears isFeatureOverridden (BUG-16)", async () => {
    nextGetReturn = null; // no pre-existing overrides
    setListWorkspace("standard"); // adr defaults to true under "standard"

    render(
      <AuthProvider>
        <ThemeProvider>
          <WorkspaceProvider>
            <OverrideHarness feature="adr" />
          </WorkspaceProvider>
        </ThemeProvider>
      </AuthProvider>
    );

    await waitFor(() => {
      expect(mockGet).toHaveBeenCalledWith("ws-test");
    });
    expect(screen.getByTestId("overridden-adr").textContent).toBe("from-preset");

    // Toggle away from the preset default → must become overridden.
    await act(async () => {
      screen.getByTestId("toggle-adr").click();
    });
    await waitFor(() => {
      expect(screen.getByTestId("overridden-adr").textContent).toBe("overridden");
    });

    // Reset back to the preset default → override flag must clear, not
    // just re-persist the same value while staying "overridden".
    await act(async () => {
      screen.getByTestId("reset-adr").click();
    });
    await waitFor(() => {
      expect(mockUpdate).toHaveBeenLastCalledWith("ws-test", { adr: true });
    });
    await waitFor(() => {
      expect(screen.getByTestId("overridden-adr").textContent).toBe("from-preset");
    });
  });

  // BUG-16 review finding F-01: the initial-load computation compared the
  // preset default against ``pref.overrides[f]`` without checking whether
  // the key was actually present. ``pref.overrides`` is sparse (only
  // explicitly-set keys), so an untouched feature is ``undefined`` — and
  // e.g. ``true !== undefined`` is true, wrongly marking every untouched
  // feature as "overridden" on every page load/reload. Verifies that only
  // the feature actually present in the stored overrides is marked
  // overridden; a sibling feature absent from the stored row must read as
  // "from-preset" even though its preset value is also `true`.
  it("only marks features present in the stored overrides row as overridden on load (F-01)", async () => {
    // adr is explicitly stored as false (standard preset default: true) →
    // overridden. risk is NOT present in the stored row at all, even
    // though the standard preset default for risk is also `true` — it
    // must NOT be marked overridden merely because it differs from
    // `undefined`.
    nextGetReturn = wrapPref({ adr: false });
    setListWorkspace("standard");

    render(
      <AuthProvider>
        <ThemeProvider>
          <WorkspaceProvider>
            <OverrideHarness feature="adr" />
            <OverrideHarness feature="risk" />
          </WorkspaceProvider>
        </ThemeProvider>
      </AuthProvider>
    );

    await waitFor(() => {
      expect(screen.getByTestId("overridden-adr").textContent).toBe("overridden");
    });
    // The bug: this used to also read "overridden" for every untouched
    // feature after a (re)load.
    expect(screen.getByTestId("overridden-risk").textContent).toBe("from-preset");
  });

  // Plan C / T-C4-2: the profile page's visibility rows used a hard-coded
  // English label table (`Risks`, `Diagrams`, …), so a German workspace showed
  // a mixed-language settings page.
  it("renders the German visibility labels, not the hard-coded English ones (T-C4-2)", async () => {
    nextGetReturn = null;
    setListWorkspace("standard");

    render(
      <I18nextProvider i18n={profileI18n}>
        <AuthProvider>
          <ThemeProvider>
            <WorkspaceProvider>
              <UserProfileSettings />
            </WorkspaceProvider>
          </ThemeProvider>
        </AuthProvider>
      </I18nextProvider>
    );

    const row = await screen.findByTestId("visibility-row-risk");
    expect(row).toHaveTextContent("Risiken");
    expect(row).not.toHaveTextContent("Risks");
  });

  // -------------------------------------------------------------------------
  // Issue #2156 — client state-sync race between the preference GET and a
  // toggle/reset.
  //
  // The load effect guards its read with a `cancelled` flag that only models
  // unmount, not ordering. So a GET issued before `setFeatureVisible` but
  // resolving after it wrote its PRE-mutation snapshot over the post-mutation
  // state, and the derived `isFeatureOverridden` inherited the stale value.
  // That is the E2E flake in `user-profile.spec.ts:27`, in both directions:
  // stale "not overridden" → the reset button never becomes enabled (:42);
  // stale "overridden" → it never becomes disabled again after the reset (:48).
  //
  // Before the generation counter in `useWorkspacePreferences` this test fails:
  // resolving the held GET ends with "from-preset"/"visible" instead of
  // "overridden"/"hidden".
  it("a slow pre-mutation GET cannot overwrite a post-mutation state (#2156)", async () => {
    setListWorkspace("standard"); // adr preset default: true → toggle makes it overridden

    // Hold every preference read so the test decides when the snapshot lands.
    holdGets = true;

    render(
      <AuthProvider>
        <ThemeProvider>
          <WorkspaceProvider>
            <OverrideHarness feature="adr" />
            <VisibilityDisplay feature="adr" />
          </WorkspaceProvider>
        </ThemeProvider>
      </AuthProvider>
    );

    // The read for the REAL workspace has been issued and is still pending.
    await waitFor(() => {
      expect(mockGet.mock.calls.some(([ws]) => ws === "ws-test")).toBe(true);
    });
    expect(pendingGetResolvers.length).toBeGreaterThan(0);

    // Toggle away from the preset default; the PATCH resolves immediately.
    await act(async () => {
      screen.getByTestId("toggle-adr").click();
    });
    await waitFor(() => {
      expect(screen.getByTestId("overridden-adr").textContent).toBe("overridden");
    });
    expect(screen.getByTestId("visible-adr").textContent).toBe("hidden");

    // Now the GET that was issued BEFORE the toggle resolves with its
    // pre-mutation snapshot (no overrides — what the server held when the
    // request went out). The setTimeout(0) flushes the continuation of the
    // async load body inside `act`, so the assertion below is synchronous and
    // deterministic rather than a `waitFor` that would pass on the buggy code
    // the moment the stale value had not landed yet.
    await act(async () => {
      for (const resolve of pendingGetResolvers) resolve(wrapPref({}));
      pendingGetResolvers.length = 0;
      await new Promise((resolve) => setTimeout(resolve, 0));
    });

    // The mutation stays authoritative: the stale snapshot must not resurrect
    // the preset value.
    expect(screen.getByTestId("overridden-adr").textContent).toBe("overridden");
    expect(screen.getByTestId("visible-adr").textContent).toBe("hidden");
  });

  // Guard against over-correcting #2156: dropping every read that follows a
  // mutation would freeze the hook on local state forever. A read ISSUED after
  // the mutation (here: the effect re-running on a workspace change) must still
  // win. The hook is context-free, so it can be driven directly via renderHook.
  it("a read issued after the mutation still wins (#2156)", async () => {
    setListWorkspace("standard");
    const firstWorkspace = (nextListResult as { results: Workspace[] }).results[0];

    const { result, rerender } = renderHook(
      ({ activeWorkspace }: { activeWorkspace: Workspace }) =>
        useWorkspacePreferences({
          isAuthenticated: true,
          isWorkspaceReady: true,
          activeWorkspace,
        }),
      { initialProps: { activeWorkspace: firstWorkspace } }
    );

    await waitFor(() => {
      expect(result.current.userOverrides).toEqual({});
    });

    await act(async () => {
      await result.current.setFeatureVisible("adr", false);
    });
    expect(result.current.userOverrides).toEqual({ adr: false });

    // Re-run the load effect with a new `activeWorkspace` identity: that read
    // is issued AFTER the mutation and is therefore allowed to overwrite it.
    holdGets = true;
    rerender({ activeWorkspace: { ...firstWorkspace } });
    await waitFor(() => {
      expect(pendingGetResolvers.length).toBeGreaterThan(0);
    });

    await act(async () => {
      pendingGetResolvers[0](wrapPref({ adr: false, risk: true }));
      pendingGetResolvers.length = 0;
      await new Promise((resolve) => setTimeout(resolve, 0));
    });

    expect(result.current.userOverrides).toEqual({ adr: false, risk: true });
  });
});
