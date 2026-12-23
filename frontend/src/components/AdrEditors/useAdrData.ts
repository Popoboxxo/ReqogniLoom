/**
 * ARCH-L1-001 ReactFrontend — ADR Data Hook.
 *
 * req_id: REQ-049 (TanStack Query migration)
 *
 * TanStack Query replacement for the hand-rolled fetch/loading/error state.
 * Query cancellation, error reset on refetch and de-duplication are handled
 * by react-query; the return shape is preserved so AdrEditors is unchanged.
 */

import { useCallback, useMemo } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { adrsApi } from "../../api/adrs";
import { useWorkspace } from "../../context/WorkspaceContext";
import { asError, isNotFoundError } from "../../queries/query-error";
import { withoutWriteWarnings } from "../shared/ArtifactForm/payload";
import type { Adr } from "../../types";

export const adrKeys = {
  all: ["adrs"] as const,
  list: (workspaceId: string) => ["adrs", "list", workspaceId] as const,
  // Workspace-scoped like the list key: after a workspace switch the same
  // route id must not be answered from the previous workspace's cache.
  detail: (workspaceId: string, id: string) => ["adrs", "detail", workspaceId, id] as const,
};

export interface AdrData {
  items: Adr[];
  item: Adr | null;
  isLoading: boolean;
  error: Error | null;
  /**
   * G5.2 (FE-04, audit 2026-12-04): the detail request answered 404. Additive
   * to `error` so callers that only surface a banner keep working while the
   * detail pane can render <ArtifactNotFound> instead of "nothing selected".
   */
  notFound: boolean;
  /**
   * Re-syncs both queries. When the caller already holds the fresh entity
   * (e.g. a mutation's own response body), pass it as `updated` so the
   * detail query's cache is written synchronously via `setQueryData` instead
   * of only being marked stale — UI-LOW-3 (Systemaudit, LOW finding): a
   * plain `invalidateQueries()` still triggers a real network refetch, and
   * until that round trip lands the UI keeps rendering the pre-mutation
   * value (e.g. the ADR-Supersede status badge showing "Approved" for the
   * length of that refetch instead of "Superseded" immediately).
   */
  refresh: (updated?: Adr) => void;
}

export function useAdrData(selectedId?: string, includeDeleted = false): AdrData {
  const { activeWorkspace, isLoadingWorkspace } = useWorkspace();
  const workspaceId = activeWorkspace?.id;
  const queryClient = useQueryClient();

  const listKey = [...adrKeys.list(workspaceId ?? ""), includeDeleted];
  // Memoised: `refresh` depends on it, and a fresh array per render would
  // defeat the useCallback below.
  const detailKey = useMemo(
    () => adrKeys.detail(workspaceId ?? "", selectedId ?? ""),
    [workspaceId, selectedId]
  );

  const listQuery = useQuery({
    queryKey: listKey,
    // Issue C: list() only returned page 1 (PAGE_SIZE=25) — listAll()
    // follows pagination until exhaustion.
    // #2514: paint every arriving page into the cache so the list route shows
    // content after page 1 instead of blocking on the whole walk.
    queryFn: async () =>
      adrsApi.listAll(workspaceId as string, includeDeleted, (rows) =>
        queryClient.setQueryData(listKey, [...rows])
      ),
    // Issue B: activeWorkspace starts as the DEFAULT_WORKSPACE placeholder
    // (truthy fake UUID), so !!workspaceId alone fires this query before the
    // real workspace has loaded, hitting the backend with a bogus id (401).
    enabled: !!workspaceId && !isLoadingWorkspace,
  });

  const detailQuery = useQuery({
    queryKey: detailKey,
    queryFn: () => adrsApi.get(selectedId as string),
    enabled: !!selectedId,
  });

  // Stable identity: callers hand `refresh` to child hooks/effects
  // (useAdrDerive, the supersede panel), so a per-render arrow would churn
  // their dependencies on every keystroke.
  const refresh = useCallback(
    (updated?: Adr): void => {
      if (selectedId && updated) {
        // Immediate, synchronous cache write — see the `refresh` doc comment
        // above for why this exists alongside the invalidation below.
        // SPEC-reaction-rules 6.4: the caller hands over the RAW write
        // response, whose additive `warnings` envelope is not part of the
        // entity. Caching it would re-seed it into the form on the next
        // artifact switch and send it back on the following PATCH.
        queryClient.setQueryData(detailKey, withoutWriteWarnings(updated));
      }
      if (workspaceId) {
        void queryClient.invalidateQueries({ queryKey: adrKeys.list(workspaceId) });
      }
      if (selectedId) {
        void queryClient.invalidateQueries({ queryKey: detailKey });
      }
    },
    [queryClient, selectedId, workspaceId, detailKey]
  );

  const rawError = detailQuery.error ?? listQuery.error;

  return {
    items: listQuery.data ?? [],
    item: selectedId ? (detailQuery.data ?? null) : null,
    isLoading: isLoadingWorkspace || listQuery.isLoading || detailQuery.isLoading,
    error: rawError ? asError(rawError) : null,
    notFound: isNotFoundError(detailQuery.error),
    refresh,
  };
}
