/**
 * ARCH-L1-001 ReactFrontend — row order of the connection view (V.1).
 *
 * Pure module: no React hook, no JSX, no DOM access. It lives outside
 * `useAllocationView` so pure consumers (`allocation-trees.ts`) can share the
 * one comparator definition without pulling a React hook module into their
 * import graph.
 */

import type { AllocationRow } from "../../api/allocation-view";

/** Fractional `sort_key` first (ASCII order), then title as a stable tie-break. */
export function compareRows(a: AllocationRow, b: AllocationRow): number {
  const keyA = a.sort_key ?? "";
  const keyB = b.sort_key ?? "";
  if (keyA !== keyB) return keyA < keyB ? -1 : 1;
  return a.title.localeCompare(b.title);
}
