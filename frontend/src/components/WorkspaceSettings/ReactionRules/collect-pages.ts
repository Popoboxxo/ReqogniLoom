/**
 * Walk every page of a paginated reaction-rules list endpoint.
 *
 * The jobs and protocol list views use the shared StandardPagination (25 rows
 * per page by default), so reading only the first page silently drops matching
 * rows beyond it and lets unrelated rows consume the page budget. The walk
 * stops as soon as the caller cancels (unmount / dependency change) or the
 * server stops returning a `next` link, and de-duplicates rows by their stable
 * identity so an overlapping page cannot render a row twice.
 */

import type { PaginatedResponse } from "../../../types";

export interface CollectPagesOptions {
  /** Cooperative cancellation, checked before and after every page request. */
  isCancelled?: () => boolean;
  /** Safety cap so a broken `next` chain cannot loop forever. */
  maxPages?: number;
}

const DEFAULT_MAX_PAGES = 100;

export async function collectPages<T>(
  fetchPage: (page: number) => Promise<PaginatedResponse<T>>,
  keyOf: (row: T) => string,
  options: CollectPagesOptions = {}
): Promise<T[]> {
  const { isCancelled, maxPages = DEFAULT_MAX_PAGES } = options;
  const seen = new Set<string>();
  const rows: T[] = [];

  for (let pageNumber = 1; pageNumber <= maxPages; pageNumber += 1) {
    if (isCancelled?.()) break;
    const page = await fetchPage(pageNumber);
    if (isCancelled?.()) break;
    for (const row of page.results ?? []) {
      const key = keyOf(row);
      if (!seen.has(key)) {
        seen.add(key);
        rows.push(row);
      }
    }
    if (!page.next) break;
  }

  return rows;
}
