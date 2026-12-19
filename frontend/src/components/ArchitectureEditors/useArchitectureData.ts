/**
 * ARCH-L1-001 ReactFrontend — Architecture Data Hook.
 *
 * leaf_id: COMP-RF-004 (ArchitectureEditors)
 * req_id:  REQ-L3-RF004-001 (CRUD-Operationen),
 *          REQ-L3-RF004-003 (Verknüpfte Requirements in Seitenleiste),
 *          REQ-049 (TanStack Query migration)
 *
 * TanStack Query replacement for the hand-rolled fetch/loading/error state.
 * The list is fetched exhaustively (listAll) so the decomposition tree can
 * resolve parent_id chains (REQ-001). A failed list fetch surfaces as
 * `error` too (M-203): a swallowed list error rendered as an empty tree,
 * indistinguishable from "no elements yet". A detail error wins when both
 * fail, matching useAdrData/useIssueData/useRiskData/useNeedData.
 */

import { useQuery, useQueryClient } from "@tanstack/react-query";
import { architectureApi } from "../../api/architecture";
import { tracelinksApi } from "../../api/tracelinks";
import { extractErrorMessage } from "../../api/client";
import type { ArchitectureElement, TraceLink } from "../../types";
import { useWorkspace } from "../../context/WorkspaceContext";

export const architectureKeys = {
  all: ["architecture"] as const,
  list: (workspaceId: string) => ["architecture", "list", workspaceId] as const,
  detail: (workspaceId: string, id: string) => ["architecture", "detail", workspaceId, id] as const,
};

export interface ArchitectureData {
  elements: ArchitectureElement[];
  element: ArchitectureElement | null;
  linkedTraceLinks: TraceLink[];
  isLoading: boolean;
  error: string | null;
  refresh: () => void;
}

interface ArchitectureDetail {
  element: ArchitectureElement;
  linkedTraceLinks: TraceLink[];
}

export function useArchitectureData(
  selectedId?: string,
  includeDeleted = false,
  status?: string
): ArchitectureData {
  const { activeWorkspace } = useWorkspace();
  const workspaceId = activeWorkspace?.id;
  const queryClient = useQueryClient();
  // #2225: the workflow status is a server-side filter (its own axis, separate
  // from the soft-delete visibility switch). Normalised so an empty selection
  // and `undefined` share one query key.
  const statusFilter = status?.trim() ?? "";

  const listQuery = useQuery({
    queryKey: [...architectureKeys.list(workspaceId ?? ""), includeDeleted, statusFilter],
    queryFn: () =>
      architectureApi.listAll(workspaceId as string, includeDeleted, statusFilter || undefined),
    enabled: !!workspaceId,
  });

  const detailQuery = useQuery<ArchitectureDetail>({
    queryKey: architectureKeys.detail(workspaceId ?? "", selectedId ?? ""),
    queryFn: async () => {
      const element = await architectureApi.get(selectedId as string);
      const links = await tracelinksApi.listForArtifact(workspaceId as string, element.id);
      return { element, linkedTraceLinks: links.results };
    },
    enabled: !!workspaceId && !!selectedId,
  });

  const refresh = (): void => {
    if (workspaceId) {
      void queryClient.invalidateQueries({
        queryKey: architectureKeys.list(workspaceId),
      });
      if (selectedId) {
        void queryClient.invalidateQueries({
          queryKey: architectureKeys.detail(workspaceId, selectedId),
        });
      }
    }
  };

  // M-203: the detail error is the more specific one, so it wins when both
  // fail; the list error is the fallback instead of being dropped.
  const rawError = detailQuery.error ?? listQuery.error;

  return {
    elements: listQuery.data ?? [],
    element: selectedId ? (detailQuery.data?.element ?? null) : null,
    linkedTraceLinks: detailQuery.data?.linkedTraceLinks ?? [],
    // Loading until the workspace is known, the list has resolved, and — when
    // an element is selected — its detail fetch has resolved too (matches
    // useAdrData/useIssueData/useRiskData/useNeedData).
    isLoading: !workspaceId || listQuery.isLoading || (!!selectedId && detailQuery.isLoading),
    error: rawError ? extractErrorMessage(rawError) : null,
    refresh,
  };
}
