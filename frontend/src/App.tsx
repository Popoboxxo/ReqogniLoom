/**
 * ARCH-L1-001 ReactFrontend — Root application component.
 *
 * leaf_id: COMP-RF-001 (NavigationShell)
 * req_id:  REQ-L2-RF-010 (Bearer-Token auth + 401 redirect),
 *          REQ-L2-RF-001 (i18n DE/EN),
 *          REQ-L2-RF-007 (Preset-basierte Sichtbarkeit),
 *          REQ-L2-RF-008 (Terminologie-Profil)
 *
 * Provider hierarchy:
 *   QueryClientProvider (TanStack Query cache)
 *     └── BrowserRouter
 *           └── AuthProvider (session cookie restore + 401 handler)
 *                 └── ThemeProvider (palette/mode — depends on auth status)
 *                       └── WorkspaceProvider (preset + terminology)
 *                             └── NavigationShell (routes + auth gate)
 *
 * Fix (systemaudit 2026-08-29, Bug 3): ThemeProvider used to sit OUTSIDE
 * AuthProvider and fetch GET /users/me/theme-preference/,
 * GET /admin/theme-palettes/ and GET /system/theme-default/ unconditionally
 * on mount — all three require an authenticated session. On every fresh page
 * load (before the httpOnly session cookie exists, i.e. on the login page
 * itself) that guaranteed 3 doomed 401s plus a doomed single-flight
 * POST /auth/refresh/, whose retry/refresh promises could still be settling
 * around the moment the user actually completed login, making the console
 * noise look login-triggered. ThemeProvider now lives inside AuthProvider
 * and gates its fetch on `status === "authenticated"` (see ThemeContext.tsx)
 * instead of firing blind on mount.
 */

import { useEffect, useState, type CSSProperties, type ReactNode } from "react";
import { BrowserRouter, useLocation, useNavigate } from "react-router-dom";
import { useTranslation } from "react-i18next";
import { QueryClientProvider } from "@tanstack/react-query";
import { queryClient } from "./queries/queryClient";
import { readCookie } from "./api/client";
import { AuthProvider, useAuth } from "./context/AuthContext";
import { WorkspaceProvider, useWorkspace } from "./context/WorkspaceContext";
import { WorkspaceTreeStateProvider } from "./context/WorkspaceTreeStateContext";
import { LinkTypeProvider } from "./context/LinkTypeContext";
import { ThemeProvider } from "./context/ThemeContext";
import { PreferencesHydrator } from "./components/PreferencesHydrator";
import { NavigationShell } from "./components/NavigationShell/NavigationShell";
import { ErrorBoundary } from "./components/NavigationShell/ErrorBoundary";
import { PwaNotices } from "./components/shared/PwaNotices/PwaNotices";

// ---------------------------------------------------------------------------
// CSRF-cookie-unreachable banner (systemaudit 2026-09-03, R2)
//
// Task 1 fixed the root cause backend-side: a production deployment over
// plain HTTP silently drops the CSRF cookie, so every write from the UI
// 403s. This is the frontend safety net — warn the user visibly instead of
// a confusing 403 on their next click.
//
// A dedicated component (not inline in AppInner) so it can be unit-tested
// without dragging in NavigationShell's Router dependency or the
// Theme/Workspace providers' network calls — and so it can sit inside
// AuthProvider as a proper descendant (`useAuth` throws outside one).
// ---------------------------------------------------------------------------

const csrfWarningStyle: CSSProperties = {
  padding: "var(--space-2) var(--space-4)",
  borderBottom: "1px solid var(--color-border)",
  borderLeft: "4px solid var(--color-warning)",
  background: "color-mix(in srgb, var(--color-warning) 12%, var(--color-surface-raised))",
  color: "var(--color-text)",
  fontSize: "var(--font-size-sm)",
};

export function CsrfCookieWarning(): JSX.Element | null {
  const { t } = useTranslation();
  const { status } = useAuth();
  const [csrfWarning, setCsrfWarning] = useState(false);

  useEffect(() => {
    if (status !== "authenticated") return;
    if (window.location.protocol !== "http:") return;
    if (readCookie("csrftoken")) return;
    setCsrfWarning(true);
  }, [status]);

  if (!csrfWarning) return null;

  return (
    <div role="alert" style={csrfWarningStyle}>
      {t("csrf.httpWarning")}
    </div>
  );
}

// ---------------------------------------------------------------------------
// Issue #665 — tree-state store, scoped per workspace
//
// `WorkspaceTree`'s expand state is remembered by section (see
// `WorkspaceTreeStateContext`) so switching sidebar sections no longer resets
// the in-page tree. The provider is told the active workspace id and discards
// that memory when it changes, instead of carrying one workspace's tree
// layout into another.
// ---------------------------------------------------------------------------

function WorkspaceScopedTreeState({ children }: { children: ReactNode }): JSX.Element {
  const { activeWorkspace } = useWorkspace();

  // Workspace-change contract (no `key` here on purpose): there is
  // deliberately NO full-shell remount when the active workspace changes.
  // Workspace-scoped state resets through its own workspaceId-driven providers
  // instead (e.g. WorkspaceTreeStateProvider below clears its expand memory),
  // because remounting this wrapper also threw away unrelated shell-local
  // state: list filters, open dialogs, selections and the global-search query.
  // The #2341 bootstrap made that a guaranteed loss on every load: the id goes
  // placeholder -> validated, which is not even a workspace switch, yet it
  // remounted everything (typed search query, debounce, popup, MFA/login
  // state). A component that needs a reset on workspace switch must derive it
  // from `activeWorkspace` itself, not rely on a remount here.
  return (
    <WorkspaceTreeStateProvider workspaceId={activeWorkspace?.id}>
      {children}
    </WorkspaceTreeStateProvider>
  );
}

// ---------------------------------------------------------------------------
// Inner wrapper — needs Router context to call useNavigate
// ---------------------------------------------------------------------------

function AppInner(): JSX.Element {
  const navigate = useNavigate();
  const location = useLocation();

  return (
    <AuthProvider
      onUnauthorized={() =>
        // GitHub #135: flag the redirect as a session expiry (not a manual
        // logout) so LoginPage can show a clear message instead of silently
        // dropping the user back on the login form.
        //
        // #2142: also carry the current location, exactly like AuthGate does
        // for the unauthenticated path. Resume-on-login (`LoginPage`'s `from`)
        // used to fall back to "/" after a mid-session 401, so a deep link such
        // as `/requirements/<id>` came back as the bare list and the detail
        // pane stayed in its "select from list" state. Skip the login route
        // itself so an expired session on /login cannot bounce on itself.
        navigate("/login", {
          replace: true,
          state: {
            sessionExpired: true,
            from:
              location.pathname === "/login"
                ? undefined
                : {
                    pathname: location.pathname,
                    search: location.search,
                    hash: location.hash,
                  },
          },
        })
      }
    >
      <CsrfCookieWarning />
      <PwaNotices />
      <ThemeProvider>
        <WorkspaceProvider>
          <WorkspaceScopedTreeState>
            {/* T-C2-7 (#1094): hydrate the server-backed readable-id
                preference once per session, before any route renders. Sibling
                of the navigation, not a route, so it runs on every page —
                including a fresh device that never opens /profile. */}
            <PreferencesHydrator />
            <LinkTypeProvider>
              <NavigationShell />
            </LinkTypeProvider>
          </WorkspaceScopedTreeState>
        </WorkspaceProvider>
      </ThemeProvider>
    </AuthProvider>
  );
}
// ---------------------------------------------------------------------------

// #261: react-router-dom 7.18.2 (up from 6.30.4, CVE fix) IS the v7 default
// behavior these flags used to opt into early — `BrowserRouterProps` no
// longer accepts a `future` prop at all, so it's simply removed rather than
// replaced.

// ---------------------------------------------------------------------------
// FE-10 (audit 2026-12-04): the only error boundaries used to live INSIDE the
// shell, so a throw in `PreferencesHydrator`, `LinkTypeProvider`,
// `WorkspaceProvider` or the AuthGate/Theme providers blanked the whole app
// with no recovery UI. This narrow boundary sits under QueryClientProvider and
// above BrowserRouter, i.e. outside every provider it protects. Labels are
// resolved here (i18n is initialised before React mounts in `index.tsx`).
// ---------------------------------------------------------------------------

function RootErrorBoundary({ children }: { children: ReactNode }): JSX.Element {
  const { t } = useTranslation();
  return (
    <ErrorBoundary
      errorTitle={t("errors.generic")}
      reloadLabel={t("actions.reload")}
      backLabel={t("actions.back")}
      hintLabel={t("errors.boundaryHint")}
      referenceLabel={t("errors.reference")}
    >
      {children}
    </ErrorBoundary>
  );
}

export const App = (): JSX.Element => (
  <QueryClientProvider client={queryClient}>
    <RootErrorBoundary>
      <BrowserRouter>
        <AppInner />
      </BrowserRouter>
    </RootErrorBoundary>
  </QueryClientProvider>
);
