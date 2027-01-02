/**
 * ARCH-L1-001 ReactFrontend — NavigationShell (COMP-RF-001).
 *
 * leaf_id: COMP-RF-001
 * req_id:  REQ-L2-RF-005 (Artefakt-Navigation),
 *          REQ-L2-RF-007 (Preset-basierte Sichtbarkeit),
 *          REQ-L2-RF-009 (UI-Performance),
 *          REQ-L2-RF-010 (REST-API Bearer-Token auth),
 *          REQ-L2-RF-011 (Fehleranzeige),
 *          REQ-L2-RF-012 (Workspace-Konfigurations-UI),
 *          REQ-L3-RF001-001 (AuthGate),
 *          REQ-L3-RF001-002 (Preset-gesteuertes Routing),
 *          REQ-L3-RF001-003 (Error Boundary),
 *          REQ-L3-RF001-004 (Artefakt-Selektion)
 *
 * Interfaces implemented:
 *   IF-RF-EXT-IN-001  ← Browser-Nutzer
 *   IF-RF-EXT-OUT-001 → REST API (via AuthContext + API client)
 *   IF-RF-EXT-OUT-002 → Rendered Shell UI
 *   IF-RF-INT-001     → Child view activation via React Router
 *   IF-RF-INT-003     → Artifact selection passed to editors via Router state
 */

import { Suspense, lazy, useEffect, useRef } from "react";
import { Routes, Route, Navigate, useLocation, useParams } from "react-router-dom";
import { useTranslation } from "react-i18next";
import { ErrorBoundary } from "./ErrorBoundary";
import { LegacyRedirect } from "./LegacyRedirect";
import { AuthGate } from "./AuthGate";
import { SidebarNavigation } from "./SidebarNavigation";
import { LoginPage } from "./LoginPage";
import { InterviewWidget } from "../InterviewWidget/InterviewWidget";
import { BannerStack } from "./BannerStack";
import { RateLimitNotice } from "../shared/RateLimitNotice/RateLimitNotice";
import { NotFoundPage } from "./NotFoundPage";
import { DiagramRouteGuard } from "./DiagramRouteGuard";
import { FocusModeRoot } from "../shared/FocusMode/FocusModeRoot";
import { useRouteFocus } from "./use-route-focus";
import { useFocusMode } from "../../hooks/useFocusMode";
import { useAuth } from "../../context/AuthContext";
import {
  useWorkspace,
  useOptionalWorkspace,
  useWorkspaceBootstrapStatus,
} from "../../context/WorkspaceContext";
import { isPlaceholderWorkspaceId } from "../../utils/workspaceId";
import { APP_NAME } from "../../config/app-name";
import styles from "./AppShell.module.css";

// Lazy-loaded route components for performance (REQ-L2-RF-009)
const DashboardViews = lazy(() => import("../DashboardViews/DashboardViews"));
const RequirementEditors = lazy(() => import("../RequirementEditors/RequirementEditors"));
const NeedsEditors = lazy(() => import("../NeedsEditors/NeedsEditors"));
const ArchitectureEditors = lazy(() => import("../ArchitectureEditors/ArchitectureEditors"));
const WorkspaceSettings = lazy(() => import("../WorkspaceSettings/WorkspaceSettings"));
const SystemSettings = lazy(() => import("../SystemSettings/SystemSettings"));
const UserManagement = lazy(() =>
  import("../Settings/UserManagement/UserManagement").then((m) => ({
    default: m.UserManagement,
  }))
);
const TraceabilityView = lazy(() => import("../TraceabilityView/TraceabilityView"));
const ConnectionView = lazy(() =>
  import("../ConnectionView/ConnectionView").then((m) => ({
    default: m.ConnectionView,
  }))
);
const ImpactView = lazy(() =>
  import("../ImpactView/ImpactView").then((m) => ({ default: m.ImpactView }))
);
const BaselinesView = lazy(() => import("../BaselinesView/BaselinesView"));
const DocumentsView = lazy(() => import("../Documents/Documents"));
const ReviewsView = lazy(() => import("../Reviews/ReviewsView"));
const AdrEditors = lazy(() => import("../AdrEditors/AdrEditors"));
const RiskEditors = lazy(() => import("../RiskEditors/RiskEditors"));
const IssueEditors = lazy(() => import("../IssueEditors/IssueEditors"));
const TestCaseEditors = lazy(() => import("../TestCaseEditors/TestCaseEditors"));
const TestRunsList = lazy(() =>
  import("../TestRuns/TestRunsList").then((m) => ({ default: m.TestRunsList }))
);
const CsvImport = lazy(() => import("../CsvImport/CsvImport"));
const DataTransferPage = lazy(() => import("../DataTransfer/DataTransferPage"));
const IcdView = lazy(() => import("../IcdView/IcdView"));
const DiagramView = lazy(() => import("../DiagramView/DiagramView"));
const CanvasEditor = lazy(() =>
  import("../canvas/CanvasEditor").then((m) => ({ default: m.CanvasEditor }))
);
const MermaidEditor = lazy(() => import("../mermaid/MermaidEditor"));
const DiagramGraphEditorPage = lazy(() =>
  import("../DiagramGraphEditor/DiagramGraphEditorPage").then((m) => ({
    default: m.DiagramGraphEditorPage,
  }))
);
const MetricsDashboard = lazy(() => import("../MetricsDashboard/MetricsDashboard"));
const AuditDashboard = lazy(() =>
  import("../Audit/audit-dashboard").then((m) => ({ default: m.AuditDashboard }))
);
const UserProfileSettings = lazy(() => import("../UserProfileSettings/UserProfileSettings"));
const GlossaryView = lazy(() => import("../GlossaryView"));
const WorkflowEditorPage = lazy(() => import("../WorkflowEditor/WorkflowEditorPage"));
const AttributeEditorPage = lazy(() =>
  import("../AttributeEditor").then((m) => ({ default: m.AttributeEditorPage }))
);
const GoalsPage = lazy(() => import("../Goals/GoalsPage"));
const InterviewEditors = lazy(() => import("../InterviewEditors/InterviewEditors"));
const LinkTypeEditorPage = lazy(() =>
  import("../LinkTypeEditor/LinkTypeEditorPage").then((m) => ({ default: m.LinkTypeEditorPage }))
);
const MemoryPage = lazy(() =>
  import("../Memory/MemoryPage").then((m) => ({ default: m.MemoryPage }))
);
const ObservabilityPage = lazy(() =>
  import("../Observability/ObservabilityPage").then((m) => ({ default: m.ObservabilityPage }))
);
// Plan S6.2: the CR detail surface. Registered here (not App.tsx) like every
// other route. No CR list exists in v1 (O2) — the entry is a direct link from
// the reviews queue or from the baseline drift affordance (#399).
const ChangeRequestDetailView = lazy(() =>
  import("../ChangeRequests").then((m) => ({
    default: m.ChangeRequestDetailView,
  }))
);
// #2449: the list page the detail view was missing.
const ChangeRequestsListPage = lazy(() =>
  import("../ChangeRequests").then((m) => ({
    default: m.ChangeRequestsListPage,
  }))
);
// #2448: the TestPlan strategy artifact's first surface.
const TestPlansView = lazy(() => import("../TestPlans/TestPlansView"));

// ---------------------------------------------------------------------------
// Shell layout — authenticated shell with sidebar
// ---------------------------------------------------------------------------

/**
 * Route → navigation label key (A11Y-06). Longest matching path wins, so a
 * detail route such as `/requirements/:id` inherits the list page's title.
 * Keys resolve through the same `nav.*` catalogue the sidebar uses.
 */
const ROUTE_TITLE_KEYS: ReadonlyArray<{ path: string; labelKey: string }> = [
  { path: "/settings/link-types", labelKey: "nav.linkTypes" },
  { path: "/system-settings/link-types", labelKey: "nav.linkTypes" },
  { path: "/user-management", labelKey: "nav.userManagement" },
  { path: "/data-transfer", labelKey: "nav.dataTransfer" },
  { path: "/system-settings", labelKey: "nav.systemSettings" },
  { path: "/change-requests", labelKey: "nav.changeRequests" },
  { path: "/test-plans", labelKey: "nav.testPlans" },
  { path: "/suggestions", labelKey: "nav.reviews" },
  { path: "/inbox", labelKey: "nav.reviews" },
  { path: "/requirements", labelKey: "nav.requirements" },
  { path: "/architecture", labelKey: "nav.architecture" },
  { path: "/traceability", labelKey: "nav.traceability" },
  { path: "/connections", labelKey: "nav.connectionView" },
  { path: "/attributes", labelKey: "nav.attributeCatalog" },
  { path: "/testcases", labelKey: "nav.testCases" },
  { path: "/test-runs", labelKey: "nav.testRuns" },
  { path: "/interviews", labelKey: "nav.interviews" },
  { path: "/baselines", labelKey: "nav.baselines" },
  { path: "/documents", labelKey: "nav.documents" },
  { path: "/diagrams", labelKey: "nav.diagrams" },
  { path: "/glossary", labelKey: "nav.glossary" },
  { path: "/workflows", labelKey: "nav.workflows" },
  { path: "/reviews", labelKey: "nav.reviews" },
  { path: "/settings", labelKey: "nav.settings" },
  { path: "/metrics", labelKey: "nav.metrics" },
  { path: "/memory", labelKey: "nav.memory" },
  { path: "/impact", labelKey: "nav.impact" },
  { path: "/audit", labelKey: "nav.audit" },
  { path: "/goals", labelKey: "nav.goals" },
  { path: "/needs", labelKey: "nav.needs" },
  { path: "/adrs", labelKey: "nav.adrs" },
  { path: "/risks", labelKey: "nav.risks" },
  { path: "/issues", labelKey: "nav.issues" },
  { path: "/icds", labelKey: "nav.icds" },
  { path: "/import", labelKey: "nav.import" },
  { path: "/profile", labelKey: "nav.profile" },
];

function resolveRouteTitleKey(pathname: string): string {
  if (pathname === "/") return "nav.dashboard";
  let best: { path: string; labelKey: string } | null = null;
  for (const entry of ROUTE_TITLE_KEYS) {
    if (pathname === entry.path || pathname.startsWith(`${entry.path}/`)) {
      if (!best || entry.path.length > best.path.length) best = entry;
    }
  }
  return best?.labelKey ?? "nav.dashboard";
}

/**
 * #2341: explicit empty state for a caller without any readable workspace.
 *
 * Rendered instead of the route tree (except ``/profile``, which is
 * user-scoped) once the workspace bootstrap settled on the placeholder id.
 * The copy distinguishes "the load failed" (``!isWorkspaceReady``) from
 * "the tenant/list answered with nothing readable" so a network problem is
 * never mistaken for a permissions problem.
 */
function NoWorkspaceAccess(): JSX.Element {
  const { t } = useTranslation();
  const { reloadWorkspaces } = useWorkspace();
  const { logout } = useAuth();
  const bootstrapStatus = useWorkspaceBootstrapStatus();
  return (
    <section data-testid="no-workspace-access">
      <p>{bootstrapStatus === "failed" ? t("login.networkError") : t("dashboard.empty")}</p>
      <div>
        <button type="button" className="btn-primary" onClick={() => void reloadWorkspaces()}>
          {t("actions.retry")}
        </button>{" "}
        <button type="button" className="btn-ghost" onClick={logout}>
          {t("nav.logout")}
        </button>
      </div>
    </section>
  );
}

/**
 * #2341 shell loading gate.
 *
 * While the workspace bootstrap has not settled, the route tree would mount
 * against the placeholder workspace id (`PLACEHOLDER_WORKSPACE_ID`) and every
 * interaction in that window is discarded when the validated id is adopted.
 * #2341 explicitly treats a persisted id as a CANDIDATE that is only adopted
 * after the workspace list validates it, so optimistically adopting it is not
 * an option: the shell waits instead of rendering views on a workspace it may
 * not be able to read.
 *
 * `role="status"` + `aria-busy` announce the wait; the text reuses the
 * existing top-level `loading` key (de/en) so no new translation is needed.
 */
function WorkspaceBootstrapLoading(): JSX.Element {
  const { t } = useTranslation();
  return (
    <div
      role="status"
      aria-busy="true"
      className={styles.bootstrapLoading}
      data-testid="workspace-bootstrap-loading"
    >
      {t("loading")}
    </div>
  );
}

function AppShell(): JSX.Element {
  const { t } = useTranslation();
  // #2341: the placeholder id means no real workspace is validated yet. Once
  // the bootstrap settles on it (empty list or failed load) the route tree is
  // replaced by an explicit no-access state so no workspace-scoped view
  // bootstraps against an id the backend would 403. The status (not
  // isLoadingWorkspace) decides "settled": it is `loading` from the first
  // paint after login until the first response, and stays `loaded`/`failed`
  // while a retry is in flight, so neither the loading gate nor the no-access
  // state blinks away.
  //
  // Optional read: the shell's error-boundary unit test mounts AppShell
  // without a WorkspaceProvider; with no provider there is no placeholder to
  // gate on and the routes render exactly as before.
  const workspaceState = useOptionalWorkspace();
  const bootstrapStatus = useWorkspaceBootstrapStatus();
  // Only a mounted provider has a bootstrap to wait for. Without one the
  // status context falls back to its `idle` default and nothing is gated.
  const bootstrapPending = workspaceState !== null && bootstrapStatus === "loading";
  const unavailable =
    isPlaceholderWorkspaceId(workspaceState?.activeWorkspace?.id) && bootstrapStatus !== "loading";
  // Issue #2216: focus mode is memory-only shell state. The attribute is read
  // by AppShell.module.css, which hides the page header + trace footer without
  // unmounting them (so `useDerivationChain` never refetches) and without
  // touching the persisted footer-visibility preference.
  const { focusMode } = useFocusMode();
  const location = useLocation();
  // #2341: the router treats `/profile/` as the same route as `/profile`, so
  // the user-scoped-page exemption must compare a normalized path (strip
  // trailing slashes), not the raw pathname.
  const normalizedPathname = location.pathname.replace(/\/+$/, "") || "/";
  // #2341: `/profile` is user-scoped and must stay usable without a workspace,
  // so it is exempt from BOTH the bootstrap loading gate and the no-access
  // state. While the bootstrap is pending the gate wins over no-access: the
  // placeholder is not a verdict yet.
  const workspaceScopedRoute = normalizedPathname !== "/profile";
  let blockedContent: JSX.Element | null = null;
  if (workspaceScopedRoute) {
    if (bootstrapPending) blockedContent = <WorkspaceBootstrapLoading />;
    else if (unavailable) blockedContent = <NoWorkspaceAccess />;
  }
  // A11Y-06: every route shares the static "ReqogniLoom" title today. Derive
  // the page title from the route catalogue so tabs, history and screen
  // readers can tell views apart.
  const pageTitle = t(resolveRouteTitleKey(location.pathname));

  // Phase 6 (M-3, WCAG SC 2.4.1): the skip link is the shell's first tab
  // stop. It moves focus to the main landmark directly instead of relying on
  // the hash change alone — a fragment navigation does not reliably move
  // focus across browsers, and `tabIndex={-1}` on <main> makes it a valid
  // programmatic focus target without adding it to the tab order.
  const mainRef = useRef<HTMLElement>(null);
  // One t()-resolved label set shared by both boundaries: the narrow one
  // inside <main> (route failures) and the shell-level one around sidebar +
  // main + interview widget (R2F-008). Both are mandatory on ErrorBoundary.
  const boundaryLabels = {
    errorTitle: t("errors.generic"),
    reloadLabel: t("actions.reload"),
    backLabel: t("actions.back"),
    hintLabel: t("errors.boundaryHint"),
    referenceLabel: t("errors.reference"),
  };

  // A11Y-06: keep the document title in sync with the active route.
  useEffect(() => {
    document.title = `${pageTitle} · ${APP_NAME}`;
  }, [pageTitle]);

  // A11Y-07: announce the new page on a SPA navigation and hand focus to
  // <main> so the next Tab reaches the new content instead of the sidebar.
  // The hook keeps focus where it already is when focus sits *inside* <main>
  // — a route change triggered by the content itself (row selection) is a
  // state change of the same view, not a page switch (see use-route-focus.ts).
  const routeAnnouncement = useRouteFocus(mainRef, location.pathname, pageTitle);

  return (
    <div
      className={styles.shell}
      data-focus-mode={focusMode ? "on" : "off"}
      // #2341: the bootstrap status is observable on the shell. Views mount
      // against the placeholder id while it is `loading`, and anything a user
      // (or an E2E spec) does in that window is discarded when the validated
      // workspace arrives. Exposing the state lets callers wait for the
      // settled document instead of racing the adoption.
      data-workspace-ready={bootstrapStatus === "loaded" ? "true" : "false"}
      data-testid="app-shell"
    >
      <a
        href="#main-content"
        className={`btn-ghost ${styles.skipLink}`}
        data-testid="skip-link"
        onClick={(event) => {
          event.preventDefault();
          mainRef.current?.focus();
        }}
      >
        {t("a11y.skipToContent")}
      </a>
      <BannerStack />
      {/* Issue #2578: the API's 429 answer must be visible on WHICHEVER route
          is stuck, so the notice lives in the shell next to the banners and
          outside <main> (that landmark is the per-route content, which is
          exactly what never finished loading). It renders nothing until the
          rate-limit bus reports an exhausted throttle budget. */}
      <RateLimitNotice />
      {/* R2F-008: an error in the sidebar, the widget or the shell layout
          itself must not blank the whole app. Keep the route-level boundary
          inside <main> so a single route failure still leaves navigation
          usable — this outer one is the last line of defence. */}
      <ErrorBoundary {...boundaryLabels}>
        <div className={styles.contentRow}>
          <SidebarNavigation />
          <main ref={mainRef} id="main-content" tabIndex={-1} className={styles.main} role="main">
            {/* A11Y-07: a bare polite live region, not role="status". The E2E
            suite treats any visible `[role="status"]` as a lingering toast
            (`expect(page.locator('[role="status"]:visible')).toHaveCount(0)`);
            a permanently mounted announcer with that role broke every page
            assertion. aria-live alone is still announced. */}
            <p
              aria-live="polite"
              aria-atomic="true"
              className="visually-hidden"
              data-testid="route-announcer"
            >
              {routeAnnouncement}
            </p>
            <ErrorBoundary {...boundaryLabels}>
              <Suspense
                fallback={
                  <div role="status" data-testid="route-suspense-fallback">
                    {t("loading")}
                  </div>
                }
              >
                {blockedContent ?? (
                  <Routes>
                    <Route path="/" element={<DashboardViews />} />
                    <Route path="/needs" element={<NeedsEditors />} />
                    <Route path="/needs/:id" element={<NeedsEditors />} />
                    <Route path="/requirements" element={<RequirementEditors />} />
                    <Route path="/requirements/:id" element={<RequirementEditors />} />
                    <Route path="/architecture" element={<ArchitectureEditors />} />
                    <Route path="/architecture/:id" element={<ArchitectureEditors />} />
                    <Route path="/traceability" element={<TraceabilityView />} />
                    <Route path="/connections" element={<ConnectionView />} />
                    <Route path="/impact" element={<ImpactView />} />
                    <Route path="/baselines" element={<BaselinesView />} />
                    <Route path="/documents" element={<DocumentsView />} />
                    <Route path="/documents/:id" element={<DocumentsView />} />
                    <Route path="/reviews" element={<ReviewsView />} />
                    <Route path="/change-requests" element={<ChangeRequestsListPage />} />
                    <Route path="/change-requests/:id" element={<ChangeRequestDetailView />} />
                    <Route path="/test-plans" element={<TestPlansView />} />
                    {/* #2450: the suggestion inbox lives inside the review surface
                        (ADR-019 O6); these aliases give it a real URL. */}
                    <Route
                      path="/suggestions"
                      element={<ReviewsView initialMode="suggestions" />}
                    />
                    <Route path="/inbox" element={<ReviewsView initialMode="suggestions" />} />
                    <Route path="/adrs" element={<AdrEditors />} />
                    <Route path="/adrs/:id" element={<AdrEditors />} />
                    <Route path="/risks" element={<RiskEditors />} />
                    <Route path="/risks/:id" element={<RiskEditors />} />
                    <Route path="/issues" element={<IssueEditors />} />
                    <Route path="/issues/:id" element={<IssueEditors />} />
                    <Route path="/testcases" element={<TestCaseEditors />} />
                    <Route path="/testcases/:id" element={<TestCaseEditors />} />
                    <Route path="/test-runs" element={<TestRunsList />} />
                    <Route path="/import" element={<CsvImport />} />
                    <Route path="/data-transfer" element={<DataTransferPage />} />
                    <Route path="/icds" element={<IcdView />} />
                    <Route path="/icds/:id" element={<IcdView />} />
                    <Route path="/diagrams" element={<DiagramView />} />
                    <Route path="/diagrams/:id" element={<DiagramView />} />
                    <Route path="/diagrams/:id/canvas" element={<CanvasEditorWrapper />} />
                    <Route path="/diagrams/:id/mermaid" element={<MermaidEditorWrapper />} />
                    <Route path="/diagrams/:id/graph" element={<DiagramGraphEditorWrapper />} />
                    <Route path="/metrics" element={<MetricsDashboard />} />
                    <Route path="/audit" element={<AuditDashboard />} />
                    {/* RFC #1002 PR D: workspace memory hub ("Gedächtnis"). */}
                    <Route path="/memory" element={<MemoryPage />} />
                    <Route path="/observability" element={<ObservabilityPage />} />
                    <Route path="/settings" element={<WorkspaceSettings />} />
                    <Route
                      path="/settings/link-types"
                      element={<LinkTypeEditorPage scope="workspace" />}
                    />
                    <Route path="/system-settings" element={<SystemSettings />} />
                    <Route
                      path="/system-settings/link-types"
                      element={<LinkTypeEditorPage scope="global" />}
                    />
                    <Route path="/user-management" element={<UserManagement />} />
                    {/* Legacy aliases keep their query string/hash: `/workspace-settings?tab=llm`
                  has to open the LLM prompts tab, not the default one (#2263). */}
                    <Route path="/workspace-settings" element={<LegacyRedirect to="/settings" />} />
                    {/* #575: legacy paths from before the routes below were
                  renamed -- alias them to their current route instead of
                  silently falling through to the "*" -> "/" catch-all,
                  which stranded old bookmarks/deep-links on the Dashboard
                  with no indication anything had moved. */}
                    <Route path="/trace-links" element={<LegacyRedirect to="/traceability" />} />
                    <Route path="/test-cases" element={<LegacyRedirect to="/testcases" />} />
                    <Route path="/impact-analysis" element={<LegacyRedirect to="/impact" />} />
                    <Route path="/se-auditor" element={<LegacyRedirect to="/audit" />} />
                    {/* #2220: /dashboard used to fall through to the 404 view even
                  though it is the app's home (`/`). Redirect it like the other
                  legacy paths above so an old bookmark lands on the real
                  dashboard instead of a "Seite nicht gefunden" page. */}
                    <Route path="/dashboard" element={<LegacyRedirect to="/" />} />
                    <Route path="/goals" element={<GoalsPage />} />
                    <Route path="/interviews" element={<InterviewEditors />} />
                    <Route path="/interviews/:id" element={<InterviewEditors />} />
                    <Route path="/glossary" element={<GlossaryView />} />
                    <Route path="/workflows" element={<WorkflowEditorPage />} />
                    <Route path="/workflows/:entityType" element={<WorkflowEditorPage />} />
                    <Route path="/attributes" element={<AttributeEditorRoute />} />
                    <Route path="/attributes/:entityType" element={<AttributeEditorRoute />} />
                    <Route path="/profile" element={<UserProfileSettings />} />
                    {/* #609: /prompts has no dedicated page yet — route to the
                  Settings tab where prompt variables actually live instead of
                  silently falling through to the "*" dashboard redirect. */}
                    <Route path="/prompts" element={<Navigate to="/settings?tab=llm" replace />} />
                    <Route path="*" element={<NotFoundPage />} />
                  </Routes>
                )}
              </Suspense>
            </ErrorBoundary>
          </main>
          {/* Route-independent, always-mounted overlay (interview-management web
          widget plan Task 5) -- must render on every authenticated route,
          not just one page, so it lives here rather than inside a <Route>. */}
          <InterviewWidget />
        </div>
      </ErrorBoundary>
      {/* Issue #2216: keyboard contract, screen-reader announcement and the
          floating exit chip. Inside the shell root so it sits under the same
          `data-focus-mode` state and above route content. */}
      <FocusModeRoot />
    </div>
  );
}

// ---------------------------------------------------------------------------
// Route wrappers — extract :id param and pass to editor components
// ---------------------------------------------------------------------------

/**
 * FE-01 (#audit 2026-12-04): remount the attribute editor when the view
 * identity changes. A workspace or entity-type switch must not leave the
 * previous definition's in-flight request writing into the new view; the
 * component's own cancelled guard covers the network race, this `key` also
 * discards any buffered scratch state (selection, undo) across the switch.
 */
function AttributeEditorRoute(): JSX.Element {
  const { entityType } = useParams<{ entityType?: string }>();
  const { activeWorkspace } = useWorkspace();
  return <AttributeEditorPage key={`${activeWorkspace?.id ?? "none"}:${entityType ?? "none"}`} />;
}

function CanvasEditorWrapper(): JSX.Element {
  const { id } = useParams<{ id: string }>();
  if (!id) return <Navigate to="/diagrams" replace />;
  // Issue #2299: CanvasEditor has no not-found path of its own (it never loads
  // the diagram — the route passes the restore payload), so the route owns the
  // existence check and renders the page-level not-found state.
  return (
    <DiagramRouteGuard diagramId={id}>
      <CanvasEditor diagramId={id} />
    </DiagramRouteGuard>
  );
}

function MermaidEditorWrapper(): JSX.Element {
  const { id } = useParams<{ id: string }>();
  if (!id) return <Navigate to="/diagrams" replace />;
  // The editor fetches `/mermaid-source/` itself; a 404 there is rendered as
  // the page-level not-found state inside MermaidEditor (issue #2299) instead
  // of a second existence probe here.
  return <MermaidEditor diagramId={id} />;
}

function DiagramGraphEditorWrapper(): JSX.Element {
  const { id } = useParams<{ id: string }>();
  if (!id) return <Navigate to="/diagrams" replace />;
  // DiagramGraphEditorPage reads `:id` from the route itself (it is only
  // ever mounted at this path) — the wrapper's job is the missing-id guard,
  // mirroring CanvasEditorWrapper/MermaidEditorWrapper above.
  // The guard's detail query shares `diagramKeys.detail` with the page's
  // `useGraphPayload`, so the existence check costs no extra request.
  return (
    <DiagramRouteGuard diagramId={id}>
      <DiagramGraphEditorPage />
    </DiagramRouteGuard>
  );
}

// ---------------------------------------------------------------------------
// NavigationShell — top-level router with auth gate
// ---------------------------------------------------------------------------

export function NavigationShell(): JSX.Element {
  return (
    <Routes>
      {/* Public route — no auth required */}
      <Route path="/login" element={<LoginPage />} />

      {/* All other routes require authentication (REQ-L3-RF001-001) */}
      <Route
        path="/*"
        element={
          <AuthGate>
            <AppShell />
          </AuthGate>
        }
      />
    </Routes>
  );
}
