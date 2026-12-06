/**
 * REQ-219 (#2214) — view-mode persistence helpers.
 *
 * Three layers, each with one job:
 *
 *  - **URL** (`?view=grid`) is the deep link; it wins on first load (REQ-VM-06);
 *  - **per-user preference** (`ui.view_mode.by_item_type`, Q1 registry) is the
 *    cross-device answer, keyed by user × workspace × artifact type
 *    (REQ-VM-07). The ID is stored, never an index;
 *  - **localStorage** is only a first-paint cache for the last value seen on
 *    this device. It is never the authority once the server value has arrived.
 *
 * The legacy key `reqogniLoom.requirements.viewMode` (list/table) is migrated
 * on read: `list → explorer`, `table → grid`. It is never written again.
 */

import { safeLocalStorage } from "../../utils/safeStorage";
import { DEFAULT_VIEW_MODE_ID } from "./registry";

/** New key namespace: `reqogniLoom.viewMode.v1.<itemType>` (REQ plan §6). */
export const VIEW_MODE_STORAGE_PREFIX = "reqogniLoom.viewMode.v1.";

/** Pre-#2214 Requirements key; read once, never written. */
export const LEGACY_REQUIREMENT_VIEW_MODE_KEY =
  "reqogniLoom.requirements.viewMode";

/** Legacy boolean-switch values → named modes (REQ plan §6). */
export const LEGACY_VIEW_MODE_ALIASES: Readonly<Record<string, string>> = {
  list: "explorer",
  table: "grid",
};

/** Query parameter that carries the active mode (REQ-VM-06). */
export const VIEW_MODE_QUERY_PARAM = "view";

/** Upper bound for the per-user assignment list (one entry per type/workspace). */
export const MAX_VIEW_MODE_ASSIGNMENTS = 50;

/** localStorage key for an artifact type's last-seen mode. */
export function viewModeStorageKey(itemType: string): string {
  return `${VIEW_MODE_STORAGE_PREFIX}${itemType}`;
}

/**
 * Last-seen mode for this device, or `null`. Falls back to the legacy
 * Requirements key, translated through {@link LEGACY_VIEW_MODE_ALIASES}.
 */
export function readCachedViewMode(itemType: string): string | null {
  const stored = safeLocalStorage.getItem(viewModeStorageKey(itemType));
  if (stored) return stored;
  if (itemType === "Requirement") {
    const legacy = safeLocalStorage.getItem(LEGACY_REQUIREMENT_VIEW_MODE_KEY);
    if (legacy) return LEGACY_VIEW_MODE_ALIASES[legacy] ?? legacy;
  }
  return null;
}

/** Cache the mode for the next first paint; storage refusal is not an error. */
export function writeCachedViewMode(itemType: string, modeId: string): void {
  safeLocalStorage.setItem(viewModeStorageKey(itemType), modeId);
}

/**
 * Key of one user preference assignment:
 * `<itemType>@<workspaceId>`. The item type keeps it per artifact page, the
 * workspace keeps it per workspace (REQ-VM-07); `default` covers the window
 * before a workspace resolves.
 */
export function viewModeAssignmentKey(
  itemType: string,
  workspaceId?: string | null
): string {
  return `${itemType}@${workspaceId || "default"}`;
}

/**
 * Parse the stored `ui.view_mode.by_item_type` list into a lookup map.
 * Foreign/corrupt entries are ignored rather than fatal (the preference value
 * is user-writable data, not a schema).
 */
export function parseViewModeAssignments(raw: unknown): Map<string, string> {
  const out = new Map<string, string>();
  if (!Array.isArray(raw)) return out;
  for (const entry of raw) {
    if (typeof entry !== "string") continue;
    const separator = entry.lastIndexOf("=");
    if (separator <= 0) continue;
    const key = entry.slice(0, separator);
    const value = entry.slice(separator + 1);
    if (!key || !value) continue;
    out.set(key, value);
  }
  return out;
}

/** The stored mode for one type/workspace pair, or `null`. */
export function readAssignedViewMode(
  raw: unknown,
  itemType: string,
  workspaceId?: string | null
): string | null {
  return parseViewModeAssignments(raw).get(
    viewModeAssignmentKey(itemType, workspaceId)
  ) ?? null;
}

/**
 * Return the assignment list with one entry set (replacing an existing one).
 * The new entry is appended last so the cap drops the oldest assignment.
 */
export function withViewModeAssignment(
  raw: unknown,
  itemType: string,
  workspaceId: string | null | undefined,
  modeId: string
): string[] {
  const assignments = parseViewModeAssignments(raw);
  const key = viewModeAssignmentKey(itemType, workspaceId);
  assignments.delete(key);
  assignments.set(key, modeId);
  return [...assignments.entries()]
    .slice(-MAX_VIEW_MODE_ASSIGNMENTS)
    .map(([entryKey, value]) => `${entryKey}=${value}`);
}

/** The default mode ID, re-exported so callers need no second import. */
export { DEFAULT_VIEW_MODE_ID };
