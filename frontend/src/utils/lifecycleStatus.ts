/**
 * #2223 — the lifecycle (soft-delete) axis, separate from the workflow state.
 *
 * One source for the three values, the persisted-state guard and the
 * per-workspace sessionStorage key, so the control, the data hook and the API
 * wrapper cannot drift apart.
 */

export type LifecycleStatus = "active" | "all" | "outdated";

/** Selectable values in display order; `active` is the default. */
export const LIFECYCLE_STATUS_VALUES: readonly LifecycleStatus[] = [
  "active",
  "all",
  "outdated",
];

/** Shape guard for the persisted (sessionStorage) value. */
export function isLifecycleStatus(value: unknown): value is LifecycleStatus {
  return value === "active" || value === "all" || value === "outdated";
}

/**
 * Per-workspace sessionStorage key. A shared key would carry one workspace's
 * lifecycle selection onto the next, making a freshly opened workspace look
 * filtered for no visible reason (same rule as the sibling list filters).
 */
export function lifecycleStatusStorageKey(workspaceId: string | undefined): string {
  return `reqlo:list-state:requirements:${workspaceId ?? "no-workspace"}:lifecycle`;
}
