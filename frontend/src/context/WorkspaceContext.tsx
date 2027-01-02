/**
 * ARCH-L1-001 ReactFrontend — Workspace Context.
 *
 * leaf_id: COMP-RF-001..004
 * req_id:  REQ-L2-RF-007 (Preset-basierte Sichtbarkeit),
 *          REQ-L2-RF-008 (Terminologie-Profil),
 *          REQ-L2-RF-012 (Workspace-Konfigurations-UI),
 *          REQ-L1-027 (Per-user visibility overrides)
 *
 * Holds active workspace state and exposes preset/profile/helpers plus
 * per-user visibility overrides.  After login the provider loads the
 * real workspaces from GET /api/v1/workspaces/ and activates the persisted
 * workspace — sessionStorage first, then localStorage (#2118) — but only
 * after validating it against that list (#2341): a stale id (deleted
 * workspace, revoked access) is dropped in favour of the first active
 * readable workspace, and an empty list clears both tiers and keeps the
 * DEFAULT_WORKSPACE placeholder so the shell can render an explicit
 * no-access state instead of bootstrapping requests against an unvalidated
 * id.  A failed load leaves the current list/selection and storage
 * untouched.  DEFAULT_WORKSPACE is always the placeholder id.
 *
 * plan Phase 5a (docs/plans/Archive/2026-10-15-frontend-audit-fixes.md, §5 bullet 5a;
 * FE-01/F-03): this file used to be a 588-LOC God-Component carrying three
 * unrelated concerns. It now orchestrates two focused hooks —
 * `useWorkspaceLanguage` (language override + i18next restore) and
 * `useWorkspacePreferences` (per-user visibility overrides) — and keeps only
 * workspace *selection*, the terminology lookup and the Context value. The
 * public `WorkspaceState` API is unchanged 1:1.
 *
 * Visibility resolution order for ``isFeatureVisible``:
 *   1. hideAllOptional master switch (if feature is one of the 6 optional
 *      artifact types) → return false.
 *   2. userOverrides[feature] (if defined) → return it.
 *   3. PRESET_VISIBILITY[preset][feature] → return it.
 *   4. default → true.
 */

import {
  createContext,
  useContext,
  useState,
  useCallback,
  useEffect,
  useMemo,
  useRef,
  type ReactNode,
} from "react";
import type { Workspace, WorkspacePreset, TerminologyProfile } from "../types";
import { TERMINOLOGY_LABELS } from "../types";
import { workspacesApi } from "../api/workspaces";
import { setWorkspaceForbiddenHandler } from "../api/client";
import { type FeatureOverrides, type OptionalArtifactFeature } from "../api/preferences";
import { useAuth } from "./AuthContext";
import { safeLocalStorage, safeSessionStorage } from "../utils/safeStorage";
import {
  clearWorkspaceListCache,
  readWorkspaceListCache,
  writeWorkspaceListCache,
} from "../utils/workspaceListCache";
import { PLACEHOLDER_WORKSPACE_ID } from "../utils/workspaceId";
import { useWorkspaceLanguage } from "../hooks/useWorkspaceLanguage";
import { useWorkspacePreferences } from "../hooks/useWorkspacePreferences";
// Theme Presets: WorkspaceContext no longer seeds a workspace `theme` into
// the theme system — ThemeContext resolves (paletteKey, mode) itself from
// user preference > tenant default > fallback. Workspace.theme stays a
// backend field but is functionally superseded (see design spec).

const WORKSPACE_PRESETS: readonly WorkspacePreset[] = ["minimal", "standard", "extended"];

/**
 * R2F-005: runtime guard for the backend-supplied preset. The API may return
 * any string here (older rows, future tiers, typos); casting it to
 * `WorkspacePreset` used to let an unknown value reach `PRESET_VISIBILITY`
 * and throw on `PRESET_VISIBILITY[preset][feature]`.
 */
export function isWorkspacePreset(v: unknown): v is WorkspacePreset {
  return typeof v === "string" && (WORKSPACE_PRESETS as readonly string[]).includes(v);
}

/**
 * H-31: runtime guard for the backend-supplied terminology profile. The API
 * field is a plain string at runtime (older rows, future profiles, typos), so
 * indexing `TERMINOLOGY_LABELS` with it yielded `undefined` and the following
 * key lookup threw. Unknown values fall back to the default profile.
 */
function terminologyProfileOf(workspace: Workspace | null | undefined): TerminologyProfile {
  const raw: unknown = workspace?.terminology_profile;
  return typeof raw === "string" && Object.prototype.hasOwnProperty.call(TERMINOLOGY_LABELS, raw)
    ? (raw as TerminologyProfile)
    : "se_mode";
}

// Normalize preset field: backend may return {name: "extended"}, {tier: "minimal", language, terminology_profile}, or "extended"
function normalizePreset(ws: Workspace): Workspace {
  const raw = ws.preset as unknown;
  if (typeof raw === "object" && raw !== null) {
    const blob = raw as Record<string, unknown>;
    if (isWorkspacePreset(blob.name)) {
      return { ...ws, preset: blob.name };
    }
    if (isWorkspacePreset(blob.tier)) {
      const p = raw as {
        tier: WorkspacePreset;
        language?: string;
        terminology_profile?: string;
        decomposition_link_type?: string;
      };
      return {
        ...ws,
        preset: p.tier,
        language: ws.language ?? p.language,
        terminology_profile:
          ws.terminology_profile ??
          (p.terminology_profile as import("../types").TerminologyProfile | undefined),
        decomposition_link_type: ws.decomposition_link_type ?? p.decomposition_link_type,
      };
    }
    // Malformed/empty preset blob (e.g. `{}` from a workspace created without
    // a preset): fall back to a valid tier. Without this a single bad row
    // crashed the whole dashboard, because `WorkspaceCard` renders
    // `workspace.preset` as a React child and an object is not a valid child.
    return { ...ws, preset: "standard" };
  }
  // Plain string from the backend: an unknown tier is normalised instead of
  // being passed through as an invalid WorkspacePreset (R2F-005).
  if (!isWorkspacePreset(raw)) {
    return { ...ws, preset: "standard" };
  }
  return ws;
}

// ---------------------------------------------------------------------------
// Types
// ---------------------------------------------------------------------------

/** Result of a workspace fetch, before any React state is touched. */
interface LoadedWorkspaces {
  list: Workspace[];
  /** The validated selection; `null` when the list is empty (#2341). */
  selected: Workspace | null;
  /**
   * The request failed: `applyLoadedWorkspaces` then leaves the current
   * list/selection and both storage tiers untouched (#2341).
   */
  loadFailed: boolean;
}

export interface WorkspaceState {
  activeWorkspace: Workspace | null;
  workspaces: Workspace[];
  isLoadingWorkspace: boolean;
  setActiveWorkspace: (ws: Workspace | null) => void;
  isFeatureVisible: (feature: string) => boolean;
  terminologyLabel: (key: string) => string;
  reloadWorkspaces: (selectId?: string) => Promise<void>;
  // Per-user visibility overrides (REQ-L1-027)
  userOverrides: FeatureOverrides | null;
  hideAllOptional: boolean;
  setFeatureVisible: (feature: OptionalArtifactFeature, value: boolean) => Promise<void>;
  setHideAllOptional: (value: boolean) => Promise<void>;
  resetFeatureOverride: (feature: OptionalArtifactFeature) => Promise<void>;
  isFeatureOverridden: (feature: OptionalArtifactFeature) => boolean;
  // Code-review F-04-Residual: a language choice that is NOT (yet, or ever
  // going to be) reflected in `activeWorkspace.language` — a non-admin's
  // session-local toggle, or an admin PATCH that failed. While active, the
  // language-restore effect owned by `useWorkspaceLanguage` must not
  // overwrite `i18next.language` from `activeWorkspace.language` on some
  // unrelated `reloadWorkspaces()` call (workspace switch aside — that one
  // explicitly clears it via `setActiveWorkspace`).
  markLanguageOverrideActive: () => void;
  clearLanguageOverride: () => void;
}

// ---------------------------------------------------------------------------
// Active-workspace persistence (#2118, audit finding S3-02)
// ---------------------------------------------------------------------------

/**
 * The active workspace is remembered in TWO storage tiers, resolved in this
 * strict order:
 *
 *   1. `sessionStorage["reqflow_workspace_id"]` — an explicit choice for
 *      *this* tab. It is also the documented E2E bootstrap hook
 *      (`e2e/helpers/auth.ts` → `setWorkspaceId`), so a pinned workspace must
 *      keep overriding whatever a previous real session left behind.
 *   2. `localStorage["reqflow_workspace_id_last"]` — the cross-tab and
 *      cross-session memory added by #2118: before it, every new tab and
 *      every browser restart bootstrapped into the *first* workspace.
 *   3. The first workspace of the loaded list (unchanged fallback).
 *
 * #2341: both tiers are only *candidates*. They are read after the workspace
 * list arrives and adopted only when the id is actually in that list, so a
 * stale id can never drive workspace-scoped bootstrap requests into a 403.
 * The placeholder id is never persisted.
 *
 * Deliberately NOT a user preference (`ui.workspace.*`), and deliberately not
 * `ui.workspace.recent_ids`:
 *   - a preference costs a network round trip inside the workspace bootstrap
 *     path (and the user-scope read is only readable once login resolved);
 *   - `recent_ids` is the switcher's MRU list, and "recent" is not "active" —
 *     reusing `recent_ids[0]` would corrupt that ordering without recording an
 *     explicit activation.
 * localStorage is the tier the app already uses for view preferences, so this
 * needs no backend registration and no `PreferenceValueType` extension.
 */
const WORKSPACE_SESSION_KEY = "reqflow_workspace_id";
const WORKSPACE_PERSISTED_KEY = "reqflow_workspace_id_last";

/** Resolve the persisted workspace id: session tier first, then localStorage. */
function readPersistedWorkspaceId(): string | null {
  const sessionId = safeSessionStorage.getItem(WORKSPACE_SESSION_KEY);
  if (sessionId) return sessionId;
  const persisted = safeLocalStorage.getItem(WORKSPACE_PERSISTED_KEY);
  // An empty string is not a usable id — it degrades like a missing key.
  return persisted !== null && persisted !== "" ? persisted : null;
}

/** Write the active workspace id into both tiers (this tab + cross-session). */
function persistActiveWorkspaceId(id: string): void {
  safeSessionStorage.setItem(WORKSPACE_SESSION_KEY, id);
  safeLocalStorage.setItem(WORKSPACE_PERSISTED_KEY, id);
}

/**
 * Drop the active workspace id from both tiers (#2341).
 *
 * Used when the workspace list loaded successfully but is empty: a stale id
 * from a previous session must not survive to be revalidated into a doomed
 * workspace-scoped bootstrap on the next login.
 */
function clearPersistedWorkspaceId(): void {
  safeSessionStorage.removeItem(WORKSPACE_SESSION_KEY);
  safeLocalStorage.removeItem(WORKSPACE_PERSISTED_KEY);
}

// ---------------------------------------------------------------------------
// Defaults (used until workspace loads / fallback)
// ---------------------------------------------------------------------------

// The placeholder id is the module-level default. #2341: it is no longer
// seeded from sessionStorage at module load — a persisted id is only adopted
// after the workspace list has validated it (inside `fetchWorkspaces`), so
// pre-load consumers (LinkTypeContext, BannerStack, useWorkspacePreferences)
// can never fire a request against an id the backend would 403.
//
// Exported (not just module-local) so callers outside this file — e.g. the
// sidebar language toggle (F-04) — can reliably detect "no real workspace
// loaded yet" via reference equality, the same way the language hook's effect
// does, instead of PATCHing the placeholder's fake UUID and swallowing the
// resulting 404.
export const DEFAULT_WORKSPACE: Workspace = {
  id: PLACEHOLDER_WORKSPACE_ID,
  name: "",
  preset: "standard",
  terminology_profile: "se_mode",
  language: "en",
  theme: "dark",
  is_active: true,
  closed_at: null,
  closed_by: null,
  created_at: new Date().toISOString(),
  updated_at: new Date().toISOString(),
};

// ---------------------------------------------------------------------------
// Context
// ---------------------------------------------------------------------------

/**
 * Lifecycle of the workspace bootstrap (#2341).
 *
 * - ``idle``: not authenticated, nothing to load.
 * - ``loading``: no load has settled yet for this session.
 * - ``loaded``: the last list response was applied (possibly empty).
 * - ``failed``: the last load failed; list/selection/storage were untouched.
 *
 * A reload of an already settled session keeps ``loaded``/``failed`` while it
 * is in flight, so a retry from the no-access state never flips the shell back
 * to the route tree against the placeholder id.
 */
export type WorkspaceBootstrapStatus = "idle" | "loading" | "loaded" | "failed";

export const WorkspaceContext = createContext<WorkspaceState | null>(null);

/**
 * Bootstrap status for the shell's no-access gate (#2341).
 *
 * Deliberately a SEPARATE context instead of a `WorkspaceState` key: the
 * public `useWorkspace()` surface is pinned key-for-key by its
 * characterization test, and only the empty-state gate/copy needs this signal
 * ("could not load" vs "nothing to show" vs "not settled yet").
 */
const WorkspaceBootstrapStatusContext = createContext<WorkspaceBootstrapStatus>("idle");

export function WorkspaceProvider({ children }: { children: ReactNode }): JSX.Element {
  const { isAuthenticated, status: authStatus } = useAuth();

  const [activeWorkspace, setActiveWorkspaceState] = useState<Workspace | null>(DEFAULT_WORKSPACE);
  const [workspaces, setWorkspaces] = useState<Workspace[]>([]);
  // Starts true: until the bootstrap effect below resolves the real
  // auth/workspace state, activeWorkspace is only the DEFAULT_WORKSPACE
  // placeholder (fake UUID), so consumers must treat it as "not ready yet"
  // rather than fetch/display against it (issues #19, #24).
  const [isLoadingWorkspace, setIsLoadingWorkspace] = useState<boolean>(true);
  // True once reloadWorkspaces has completed at least once after auth.
  // The per-user-preference fetch only runs after this flag flips to true
  // (or the user explicitly picks a workspace via setActiveWorkspace),
  // so we don't burn an API call for the DEFAULT_WORKSPACE placeholder.
  const [isWorkspaceReady, setIsWorkspaceReady] = useState<boolean>(false);
  // #2341: distinguishes "no attempt settled yet" from "the last attempt
  // failed" (both have isWorkspaceReady=false). Deliberately NOT cleared when
  // a retry starts, so the no-access state stays up until the retry settles.
  const [workspaceLoadFailed, setWorkspaceLoadFailed] = useState<boolean>(false);

  // #2341: previous auth state, so the effect below can tell a real logout
  // (authenticated -> anonymous) from a fresh anonymous mount.
  const authenticatedRef = useRef<boolean>(isAuthenticated);

  // #2341: what the shell's no-access gate reads. `loading` covers the first
  // paint after a login (before the bootstrap effect ran), and a settled
  // session stays `loaded`/`failed` while a retry is in flight.
  const workspaceBootstrapStatus: WorkspaceBootstrapStatus = !isAuthenticated
    ? "idle"
    : isWorkspaceReady
      ? "loaded"
      : workspaceLoadFailed
        ? "failed"
        : "loading";

  // Language override + i18next restore (F-04-Residual, BUG-01/REQ-133).
  const { markLanguageOverrideActive, clearLanguageOverride } = useWorkspaceLanguage({
    isWorkspaceReady,
    activeWorkspace,
    defaultWorkspace: DEFAULT_WORKSPACE,
  });

  const setActiveWorkspace = useCallback(
    (ws: Workspace | null) => {
      setActiveWorkspaceState(ws);
      // An explicit workspace switch is the one case where "the language
      // should now follow the (new) workspace's persisted value" is exactly
      // right — clear any override left over from the previous workspace.
      clearLanguageOverride();
      if (ws) {
        persistActiveWorkspaceId(ws.id);
      }
    },
    [clearLanguageOverride]
  );

  // Pure fetch: no React state is written here. Splitting the network/normalise
  // step from the state application lets the bootstrap effect drop a stale
  // response on logout (FE-002) while explicit `reloadWorkspaces()` callers
  // keep the exact previous behaviour.
  //
  // #2342: the bootstrap reuses a fresh session-scoped cache of the list
  // instead of re-walking `GET /workspaces/` on every route load (a full page
  // load per route used to cost 4 requests × ~60 KB for 366 workspaces). A
  // `forceRefresh` (explicit reload after create/update/switch) always goes to
  // the network and refreshes the cache.
  const fetchWorkspaces = useCallback(
    async (selectId?: string, forceRefresh = false): Promise<LoadedWorkspaces> => {
      try {
        // Code-review GESAMTTEST_BERICHT §10.2 (Critical): `list()` only
        // returns page 1 (default page size 25) — a tenant with more
        // workspaces than that had entries #26+ unreachable via the UI
        // switcher (no pagination, no search there). `listAll()` follows
        // `next` across all pages via the shared `getAllPages` helper.
        const cached = forceRefresh ? null : readWorkspaceListCache();
        const all = cached ?? (await workspacesApi.listAll());
        // An empty answer is not cached: it often means "nothing readable right
        // now" (permissions, transient backend state) and caching it would hide
        // a later grant for the whole stale window. The retry path
        // (`reloadWorkspaces`) force-refreshes anyway.
        if (!cached && all.length > 0) writeWorkspaceListCache(all);
        const list = all.map(normalizePreset);
        // #2341: the persisted id is read only here, after the list arrived,
        // and used only as a candidate that must be found in it.
        const persistedId = readPersistedWorkspaceId();
        const explicit = selectId ? list.find((w) => w.id === selectId) : undefined;
        const persisted = persistedId ? list.find((w) => w.id === persistedId) : undefined;
        // An explicit `selectId` wins; otherwise a persisted id that is still
        // listed and active, then the first active workspace, then a persisted
        // closed one (so its last state survives), then the first entry.
        const selected =
          explicit ??
          (persisted?.is_active ? persisted : undefined) ??
          list.find((w) => w.is_active) ??
          persisted ??
          list[0] ??
          null;
        return { list, selected, loadFailed: false };
      } catch {
        return { list: [], selected: null, loadFailed: true };
      }
    },
    []
  );

  const applyLoadedWorkspaces = useCallback(
    ({ list, selected, loadFailed }: LoadedWorkspaces): void => {
      if (loadFailed) {
        // #2341: a failed load keeps the current list/selection (and both
        // storage tiers) untouched; only the loading indicator stops so the
        // shell can render its error state.
        setWorkspaceLoadFailed(true);
        setIsLoadingWorkspace(false);
        return;
      }
      setWorkspaceLoadFailed(false);
      setWorkspaces(list);
      setActiveWorkspaceState(selected ?? DEFAULT_WORKSPACE);
      if (selected !== null) {
        persistActiveWorkspaceId(selected.id);
      } else {
        // Successfully empty list: drop stale ids from both tiers (#2341).
        clearPersistedWorkspaceId();
      }
      setIsLoadingWorkspace(false);
      setIsWorkspaceReady(true);
    },
    []
  );

  // Reusable loader so callers can refresh workspaces (e.g. after create).
  // #2342: an explicit reload is always authoritative and refreshes the
  // session cache, so it bypasses the cached list.
  const reloadWorkspaces = useCallback(
    async (selectId?: string): Promise<void> => {
      setIsLoadingWorkspace(true);
      applyLoadedWorkspaces(await fetchWorkspaces(selectId, true));
    },
    [fetchWorkspaces, applyLoadedWorkspaces]
  );

  // #2472: a workspace-scoped 403 means the active workspace may no longer be
  // readable (the list it was validated against can be a 30-minute session
  // cache). Revalidate once per workspace instead of leaving the UI in a
  // permanent "no permission" state.
  const forbiddenHandledFor = useRef<string | null>(null);
  useEffect(() => {
    const activeId = activeWorkspace?.id;
    if (!activeId || activeId === PLACEHOLDER_WORKSPACE_ID) {
      setWorkspaceForbiddenHandler(null);
      return;
    }
    setWorkspaceForbiddenHandler((forbiddenId) => {
      if (forbiddenId !== activeId || forbiddenHandledFor.current === activeId) {
        return;
      }
      forbiddenHandledFor.current = activeId;
      void reloadWorkspaces();
    });
    return () => setWorkspaceForbiddenHandler(null);
  }, [activeWorkspace?.id, reloadWorkspaces]);

  // Bootstrap workspaces after authentication (REQ-L2-RF-012)
  useEffect(() => {
    // #2341: track the auth EDGE, not the level. A fresh anonymous mount
    // already starts on the placeholder; only a real logout
    // (authenticated -> not authenticated) must drop a previously loaded
    // workspace back to it.
    const wasAuthenticated = authenticatedRef.current;
    authenticatedRef.current = isAuthenticated;
    if (!isAuthenticated) {
      setWorkspaces([]);
      setIsWorkspaceReady(false);
      setWorkspaceLoadFailed(false);
      setIsLoadingWorkspace(false);
      // #2341: back to the placeholder on logout. The persisted tiers are
      // deliberately NOT deleted here — they are revalidated against the list
      // after the next login, and keeping them preserves the user's choice.
      if (wasAuthenticated) {
        setActiveWorkspaceState(DEFAULT_WORKSPACE);
        // #2342: the cached workspace list is user-scoped, so a real logout
        // drops it; the next login must not inherit the previous user's list.
        clearWorkspaceListCache();
      }
      // Code-review R-02: WorkspaceProvider also wraps `/login`, and
      // `AuthContext.logout()` does not reload the page — without this, a
      // local/unpersisted language override left by the previous session
      // (e.g. a non-admin's session-local toggle) survived a logout and
      // silently overrode the *next* user's own persisted workspace
      // language on the very same tab.
      clearLanguageOverride();
      // #568 final-review fix (2 rounds): the naive `!isAuthenticated`
      // guard is TRUE both during the transient "restoring" phase (every
      // fresh mount starts here, before the session check resolves — see
      // AuthContext.tsx's `AuthStatus`) and on a confirmed "anonymous"
      // Theme Presets: the theme-override machinery (seed/reset dance) was
      // removed together with the workspace-theme restore effect —
      // ThemeContext owns theme resolution end to end now, so there is no
      // local override state left to reset on logout.
      return;
    }
    let cancelled = false;
    void (async () => {
      setIsLoadingWorkspace(true);
      const loaded = await fetchWorkspaces();
      // FE-002: state is applied only while this effect is live. The old
      // `if (cancelled) return` sat after `await reloadWorkspaces()`, when
      // the loader had already written state — a late response repopulated
      // the provider after logout. StrictMode's mount→cleanup→mount also
      // relies on this: only the second run's response is applied.
      if (cancelled) return;
      applyLoadedWorkspaces(loaded);
    })();
    return () => {
      cancelled = true;
    };
  }, [isAuthenticated, authStatus, fetchWorkspaces, applyLoadedWorkspaces, clearLanguageOverride]);

  // Theme Presets: the workspace-default-theme restore effect was removed —
  // ThemeContext now owns theme resolution end to end (server-side user
  // preference + tenant default), so a workspace row can no longer override it.

  // Per-user preferences: owned by `useWorkspacePreferences` (REQ-L1-027).
  const {
    userOverrides,
    hideAllOptional,
    isFeatureVisible,
    setFeatureVisible,
    setHideAllOptional,
    resetFeatureOverride,
    isFeatureOverridden,
  } = useWorkspacePreferences({
    isAuthenticated,
    isWorkspaceReady,
    activeWorkspace,
  });

  // Terminology label lookup (REQ-L2-RF-008)
  const terminologyLabel = useCallback(
    (key: string): string => {
      // H-31: the profile comes from the API unvalidated; an unknown value
      // must degrade to the default labels instead of throwing on lookup.
      const labels = TERMINOLOGY_LABELS[terminologyProfileOf(activeWorkspace)];
      return (labels as Record<string, string>)[key] ?? key;
    },
    [activeWorkspace]
  );

  const value = useMemo<WorkspaceState>(
    () => ({
      activeWorkspace,
      workspaces,
      isLoadingWorkspace,
      setActiveWorkspace,
      isFeatureVisible,
      terminologyLabel,
      reloadWorkspaces,
      userOverrides,
      hideAllOptional,
      setFeatureVisible,
      setHideAllOptional,
      resetFeatureOverride,
      isFeatureOverridden,
      markLanguageOverrideActive,
      clearLanguageOverride,
    }),
    [
      activeWorkspace,
      workspaces,
      isLoadingWorkspace,
      setActiveWorkspace,
      isFeatureVisible,
      terminologyLabel,
      reloadWorkspaces,
      userOverrides,
      hideAllOptional,
      setFeatureVisible,
      setHideAllOptional,
      resetFeatureOverride,
      isFeatureOverridden,
      markLanguageOverrideActive,
      clearLanguageOverride,
    ]
  );

  return (
    <WorkspaceContext.Provider value={value}>
      <WorkspaceBootstrapStatusContext.Provider value={workspaceBootstrapStatus}>
        {children}
      </WorkspaceBootstrapStatusContext.Provider>
    </WorkspaceContext.Provider>
  );
}

export function useWorkspace(): WorkspaceState {
  const ctx = useContext(WorkspaceContext);
  if (!ctx) throw new Error("useWorkspace must be used within WorkspaceProvider");
  return ctx;
}

/**
 * Non-throwing reader — `null` when no `WorkspaceProvider` is mounted.
 *
 * Exists for the hooks that model "no workspace to resolve against" as an
 * explicit state instead of an error (`useArtifactDefinition`,
 * `useCreateFormFields`, `useFieldContract`). They used to reach it through a
 * `try`/`catch` around `useWorkspace()`, which also swallowed any future throw
 * from inside `useWorkspace` itself into a silent "no workspace" state.
 * Everything else keeps using `useWorkspace()` and its loud failure.
 */
export function useOptionalWorkspace(): WorkspaceState | null {
  return useContext(WorkspaceContext);
}

/**
 * The workspace bootstrap's lifecycle status (#2341).
 *
 * `idle` when unauthenticated, `loading` until the first load settles,
 * `loaded`/`failed` afterwards. A settled status is kept while a retry is in
 * flight, so the no-access state stays visible instead of remounting the
 * route tree against the placeholder id.
 */
export function useWorkspaceBootstrapStatus(): WorkspaceBootstrapStatus {
  return useContext(WorkspaceBootstrapStatusContext);
}
