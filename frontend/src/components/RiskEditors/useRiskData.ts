/**
 * ARCH-L1-001 ReactFrontend — Risk Data Hook.
 *
 * req_id: REQ-049 (TanStack Query migration)
 *
 * TanStack Query replacement for the hand-rolled fetch/loading/error state.
 * The return shape is preserved so RiskEditors is unchanged.
 */

import { useQuery, useQueryClient } from "@tanstack/react-query";
import { risksApi } from "../../api/risks";
import { useWorkspace } from "../../context/WorkspaceContext";
import { asError, isNotFoundError } from "../../queries/query-error";
import type { Risk } from "../../types";

export const riskKeys = {
  all: ["risks"] as const,
  list: (workspaceId: string) => ["risks", "list", workspaceId] as const,
  detail: (id: string) => ["risks", "detail", id] as const,
};

export interface RiskData {
  items: Risk[];
  item: Risk | null;
  isLoading: boolean;
  error: Error | null;
  /** G5.2 (FE-04): the detail request answered 404 — render <ArtifactNotFound>. */
  notFound: boolean;
  refresh: () => void;
}

export function useRiskData(selectedId?: string, includeDeleted = false): RiskData {
  const { activeWorkspace, isLoadingWorkspace } = useWorkspace();
  const workspaceId = activeWorkspace?.id;
  const queryClient = useQueryClient();

  const listKey = [...riskKeys.list(workspaceId ?? ""), includeDeleted];

  const listQuery = useQuery({
    queryKey: listKey,
    // Issue C: list() only returned page 1 (PAGE_SIZE=25) — listAll()
    // follows pagination until exhaustion.
    // #2514: paint every arriving page into the cache so the list route shows
    // content after page 1 instead of blocking on the whole walk.
    queryFn: async () =>
      risksApi.listAll(workspaceId as string, includeDeleted, (rows) =>
        queryClient.setQueryData(listKey, [...rows])
      ),
    // Issue B: activeWorkspace starts as the DEFAULT_WORKSPACE placeholder
    // (truthy fake UUID), so !!workspaceId alone fires this query before the
    // real workspace has loaded, hitting the backend with a bogus id (401).
    enabled: !!workspaceId && !isLoadingWorkspace,
  });

  const detailQuery = useQuery({
    queryKey: riskKeys.detail(selectedId ?? ""),
    queryFn: () => risksApi.get(selectedId as string),
    enabled: !!selectedId,
  });

  const refresh = (): void => {
    if (workspaceId) {
      void queryClient.invalidateQueries({ queryKey: riskKeys.list(workspaceId) });
    }
    if (selectedId) {
      void queryClient.invalidateQueries({ queryKey: riskKeys.detail(selectedId) });
    }
  };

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
