/**
 * ARCH-L1-001 ReactFrontend — Query error normalization.
 *
 * req_id: REQ-049 (TanStack Query migration of the hand-rolled use*Data hooks)
 *
 * apiClient rejects with either a plain ApiError object ({ error: { message } })
 * or a real Error subclass (e.g. ForbiddenError). The legacy hooks normalized
 * these into an `Error` instance so consumers could read `error.message`.
 * This helper preserves that contract for the migrated TanStack Query hooks.
 */

import { extractErrorMessage } from "../api/client";

export function asError(err: unknown): Error {
  return err instanceof Error ? err : new Error(extractErrorMessage(err));
}

/**
 * G5.2 (FE-04): true when a query error carries HTTP 404. Detail routes treat
 * a 404 as a terminal state (`<ArtifactNotFound>`), never as a retryable
 * editor error. Reads only the `status` both `ApiRequestError` and the plain
 * ApiError shape expose, so it also works with test doubles.
 */
export function isNotFoundError(err: unknown): boolean {
  if (err === null || typeof err !== "object") return false;
  return (err as { status?: unknown }).status === 404;
}
