/**
 * ARCH-L1-001 ReactFrontend — allocation write path (P3 Tasks 3.3/3.4, P3.5).
 *
 * Every mutation invalidates the whole `allocation-view` cache namespace so
 * all renderers re-read the same authoritative rows instead of patching local
 * copies (the backend owns N:1 replacement and tier recomputation).
 *
 * `allocateBulk` is the assistant's write path: one request for the whole
 * selection, all-or-nothing on the server. `allocate` is the single-item
 * convenience wrapper used by drag/drop and the pickers.
 */

import { useCallback } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";

import {
  allocationViewApi,
  type BulkAllocationItem,
  type BulkAllocationResult,
} from "../../api/allocation-view";
import { allocationViewKeys } from "./useAllocationView";

export interface AllocationActions {
  allocate: (requirementId: string, elementId: string) => Promise<void>;
  allocateBulk: (items: BulkAllocationItem[]) => Promise<BulkAllocationResult>;
  deallocate: (allocationTraceLinkId: string) => Promise<void>;
}

export function useAllocationMutations(): AllocationActions {
  const queryClient = useQueryClient();

  // M-613: return the invalidation promise so `onSuccess` makes the mutation
  // settle only after the cache namespace was refreshed again (no
  // fire-and-forget refetch racing the next read).
  const invalidate = useCallback(
    () => queryClient.invalidateQueries({ queryKey: allocationViewKeys.all }),
    [queryClient]
  );

  // `mutateAsync` is the observer's stable method: destructured so the
  // callbacks below can be memoised on it instead of on the per-render
  // mutation result object.
  const { mutateAsync: bulkAllocate } = useMutation({
    mutationFn: (items: BulkAllocationItem[]) => allocationViewApi.bulkAllocate(items),
    onSuccess: invalidate,
  });

  const { mutateAsync: deallocateLink } = useMutation({
    mutationFn: (traceLinkId: string) => allocationViewApi.deallocate(traceLinkId),
    onSuccess: invalidate,
  });

  const allocateBulk = useCallback(
    (items: BulkAllocationItem[]) => bulkAllocate(items),
    [bulkAllocate]
  );

  const allocate = useCallback(
    async (requirementId: string, elementId: string) => {
      await allocateBulk([{ requirement_id: requirementId, element_id: elementId }]);
    },
    [allocateBulk]
  );

  const deallocate = useCallback(
    (allocationTraceLinkId: string) => deallocateLink(allocationTraceLinkId),
    [deallocateLink]
  );

  return { allocate, allocateBulk, deallocate };
}
