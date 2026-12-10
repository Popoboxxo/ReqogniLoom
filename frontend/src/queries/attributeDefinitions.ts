/**
 * Cached reads of the two per-(workspace, artifact type) lookups the artifact
 * detail view re-issued on every open (issue #2344):
 *
 *   - `GET /workspaces/<ws>/attribute-definitions/<type>/` (resolved copy)
 *   - `GET /attribute-schema/?workspace_id=<ws>&entity_type=<type>`
 *
 * Both answers are constant until an admin edits the definition, yet every
 * mount of `ArtifactForm` requested them again. They are therefore read
 * through the app's shared QueryClient with a `staleTime`, so opening another
 * artifact of the same type (or re-opening the same one) reuses the answer
 * instead of paying two round trips.
 *
 * `queryClient.fetchQuery` is used directly instead of the `useQuery` hook
 * because the consumers (`useArtifactDefinition`, `useGateRequiredFields`)
 * must also render without a `QueryClientProvider` mounted: isolated create
 * dialogs degrade to "no contract" instead of throwing. `fetchQuery` gives
 * the same cache, in-flight deduplication and `staleTime` semantics without
 * requiring the React context.
 */

import {
  attributeDefinitionsApi,
  type AttributeItemType,
  type AttributeSchemaRow,
  type ResolvedAttributeDefinition,
} from "../api/attribute-definitions";
import type { UUID } from "../types";
import { queryClient } from "./queryClient";

/**
 * How long a resolved attribute definition / schema is considered fresh.
 * Five minutes: long enough that navigating between artifacts of one type
 * costs nothing, short enough that an admin's edit shows up without a reload.
 */
export const ATTRIBUTE_DEFINITION_STALE_TIME_MS = 5 * 60 * 1000;

export const attributeDefinitionKeys = {
  all: ["attribute-definitions"] as const,
  workspace: (workspaceId: UUID, itemType: AttributeItemType) =>
    [...attributeDefinitionKeys.all, "workspace", workspaceId, itemType] as const,
  schema: (workspaceId: UUID, itemType: AttributeItemType) =>
    [...attributeDefinitionKeys.all, "schema", workspaceId, itemType] as const,
};

/** Resolved attribute definition for one workspace + item type, cached. */
export function fetchAttributeDefinition(
  workspaceId: UUID,
  itemType: AttributeItemType
): Promise<ResolvedAttributeDefinition> {
  return queryClient.fetchQuery({
    queryKey: attributeDefinitionKeys.workspace(workspaceId, itemType),
    queryFn: () => attributeDefinitionsApi.getWorkspace(workspaceId, itemType),
    staleTime: ATTRIBUTE_DEFINITION_STALE_TIME_MS,
    // Same failure behaviour as the previous direct call: one attempt, the
    // caller renders its error branch. The shared client's retry policy is
    // tuned for background queries, not for a form that has to fail visibly.
    retry: false,
  });
}

/** Attribute schema (visibility + gate requiredness) for one type, cached. */
export function fetchAttributeSchema(
  workspaceId: UUID,
  itemType: AttributeItemType
): Promise<AttributeSchemaRow[]> {
  return queryClient.fetchQuery({
    queryKey: attributeDefinitionKeys.schema(workspaceId, itemType),
    queryFn: () => attributeDefinitionsApi.getSchema(workspaceId, itemType),
    staleTime: ATTRIBUTE_DEFINITION_STALE_TIME_MS,
    retry: false,
  });
}
