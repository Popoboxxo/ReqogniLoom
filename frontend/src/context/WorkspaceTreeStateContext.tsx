/**
 * Issue #665 — session store for `WorkspaceTree`'s expand/collapse state.
 *
 * The sidebar (`SidebarNavigation`) owns section routing, while the
 * hierarchical artifact tree lives *inside* each section's split view
 * (`RequirementEditors`, `ArchitectureEditors`). Every section switch used to
 * unmount that tree, so it re-mounted with the auto-expanded roots and the
 * user lost the branch they had opened — the concrete "sidebar links and
 * in-page tree are decoupled" symptom from #665.
 *
 * The tree itself stays a controlled, presentational component: callers opt in
 * by passing a stable `stateKey`, and this provider (mounted once around the
 * routed pages) remembers the expanded node ids of every key across mounts.
 *
 * The default context value is a no-op, so a `WorkspaceTree` rendered without
 * a provider (every existing unit test, and any isolated embed) behaves
 * exactly as before.
 */

import { createContext, useCallback, useContext, useMemo, useState, type ReactNode } from "react";

export interface WorkspaceTreeStateValue {
  /** Persisted expand state for `key`, or `null` if none was stored yet. */
  getExpanded: (key: string) => string[] | null;
  /** Stores `ids` as the expand state for `key`. */
  setExpanded: (key: string, ids: string[]) => void;
}

const NOOP_STATE: WorkspaceTreeStateValue = {
  getExpanded: () => null,
  setExpanded: () => undefined,
};

const WorkspaceTreeStateContext = createContext<WorkspaceTreeStateValue>(NOOP_STATE);

/** Order-insensitive membership check — avoids re-render churn on write. */
function sameIds(a: readonly string[], b: readonly string[]): boolean {
  if (a.length !== b.length) return false;
  const set = new Set(a);
  return b.every((id) => set.has(id));
}

export interface WorkspaceTreeStateProviderProps {
  children: ReactNode;
  /**
   * Id of the active workspace. When it changes, the remembered tree state is
   * discarded so one workspace's expand/collapse layout never leaks into
   * another (#665).
   *
   * This is a prop-driven reset instead of a `key` on the provider: the
   * provider wraps the whole shell, so a keyed remount also threw away
   * unrelated in-flight UI state. The initial workspace bootstrap is the
   * concrete case (#2341): `activeWorkspace.id` goes from the placeholder to
   * the validated id once `GET /workspaces/` resolves, and the remount that
   * used to cause dropped a typed global-search query, its debounce timer and
   * the open result popup.
   */
  workspaceId?: string | null;
}

export function WorkspaceTreeStateProvider({
  children,
  workspaceId,
}: WorkspaceTreeStateProviderProps): JSX.Element {
  const [expandedByKey, setExpandedByKey] = useState<Record<string, string[]>>({});
  // "Adjust state from props" pattern: a workspace switch clears the store on
  // the render that first sees the new id, before the children render against
  // it. No effect, so there is no frame that still shows the old workspace's
  // expansion.
  //
  // Contract: this provider reset is the ONLY shell-level reset an
  // intentional workspace switch performs. There is deliberately no
  // full-shell remount (App.tsx no longer keys on the workspace id), so
  // shell-local state (list filters, dialogs, selections, the global-search
  // query) survives a switch by design; a workspace-scoped component that
  // must reset has to derive that from `activeWorkspace` itself.
  const [trackedWorkspaceId, setTrackedWorkspaceId] = useState<string | null | undefined>(
    workspaceId
  );
  if (workspaceId !== trackedWorkspaceId) {
    setTrackedWorkspaceId(workspaceId);
    setExpandedByKey({});
  }

  const getExpanded = useCallback(
    (key: string): string[] | null => expandedByKey[key] ?? null,
    [expandedByKey]
  );

  const setExpanded = useCallback((key: string, ids: string[]): void => {
    setExpandedByKey((prev) => {
      const current = prev[key];
      if (current && sameIds(current, ids)) return prev;
      return { ...prev, [key]: [...ids] };
    });
  }, []);

  const value = useMemo(() => ({ getExpanded, setExpanded }), [getExpanded, setExpanded]);

  return (
    <WorkspaceTreeStateContext.Provider value={value}>
      {children}
    </WorkspaceTreeStateContext.Provider>
  );
}

/** Reads the tree-state store; returns a no-op store outside a provider. */
export function useWorkspaceTreeState(): WorkspaceTreeStateValue {
  return useContext(WorkspaceTreeStateContext);
}
