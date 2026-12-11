/**
 * Session cache of the workspace list (issue #2342).
 *
 * The workspace bootstrap re-walked `GET /workspaces/` (4 pages × ~60 KB for
 * 366 workspaces) on every route load, although the list only feeds the
 * workspace switcher and is identical for every route of one session. The
 * measured issue is a full page load per route, so an in-memory React Query
 * cache alone cannot help — the cache has to survive the reload. This module
 * keeps the last list in `sessionStorage` (per tab, dropped when the tab
 * closes) with a timestamp, so the bootstrap can reuse it while it is fresh.
 *
 * Contract:
 *   - `readWorkspaceListCache()` returns `null` for an absent, corrupt,
 *     future-dated or expired entry — never throws (storage access goes
 *     through `safeSessionStorage`);
 *   - `writeWorkspaceListCache()` is best-effort: when storage refuses
 *     (private browsing, quota) the in-memory copy still serves this page;
 *   - explicit reloads (`reloadWorkspaces`, e.g. after create/update/switch)
 *     bypass the cache by passing `forceRefresh` at the call site.
 *
 * The entry is keyed per tab only. Logging out clears it (the workspace list
 * is user-scoped), and a different login in the same tab must not inherit the
 * previous user's selection.
 */

import type { Workspace } from "../types";
import { safeSessionStorage } from "./safeStorage";

/** sessionStorage key of the cached workspace list. */
export const WORKSPACE_LIST_CACHE_KEY = "reqflow_workspace_list_cache_v1";

/**
 * How long a cached workspace list is served without a network round trip.
 * Long enough to cover a working session's route changes, short enough that a
 * server-side permission or workspace change shows up without a manual
 * reload. Explicit reloads always bypass it.
 */
export const WORKSPACE_LIST_STALE_TIME_MS = 30 * 60 * 1000;

interface CachedWorkspaceList {
  savedAt: number;
  workspaces: Workspace[];
}

/**
 * In-memory mirror of the persisted entry: repeated reads during one page load
 * (bootstrap effect, auth-status changes, StrictMode double mounts) do not
 * re-parse the JSON. Always kept in sync with the storage entry by the three
 * exported functions.
 */
let memory: CachedWorkspaceList | null = null;

function parse(raw: string | null): CachedWorkspaceList | null {
  if (!raw) return null;
  try {
    const value = JSON.parse(raw) as Partial<CachedWorkspaceList> | null;
    if (!value || typeof value.savedAt !== "number" || !Array.isArray(value.workspaces)) {
      return null;
    }
    return { savedAt: value.savedAt, workspaces: value.workspaces };
  } catch {
    // Corrupt/foreign payload: behave like "nothing cached" instead of
    // breaking the workspace bootstrap over a nice-to-have.
    return null;
  }
}

/** Fresh cached workspace list, or `null` when absent/expired/corrupt. */
export function readWorkspaceListCache(now: number = Date.now()): Workspace[] | null {
  const cached = memory ?? parse(safeSessionStorage.getItem(WORKSPACE_LIST_CACHE_KEY));
  if (!cached) return null;
  const age = now - cached.savedAt;
  // A negative age means a clock jump (or a payload from the future) — treat
  // it as stale instead of trusting it indefinitely.
  if (age < 0 || age > WORKSPACE_LIST_STALE_TIME_MS) return null;
  memory = cached;
  return cached.workspaces;
}

/** Persist `workspaces` as the new cache entry (best-effort). */
export function writeWorkspaceListCache(workspaces: Workspace[], now: number = Date.now()): void {
  memory = { savedAt: now, workspaces };
  safeSessionStorage.setItem(WORKSPACE_LIST_CACHE_KEY, JSON.stringify(memory));
}

/** Drop the in-memory and the persisted entry (logout, tests). */
export function clearWorkspaceListCache(): void {
  memory = null;
  safeSessionStorage.removeItem(WORKSPACE_LIST_CACHE_KEY);
}
