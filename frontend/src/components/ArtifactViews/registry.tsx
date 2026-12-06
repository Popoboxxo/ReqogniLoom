/**
 * REQ-219 (#2214) — the view-mode registry.
 *
 * The catalogue declares every named mode once (ID, i18n keys, icon, layout
 * contract). `registerViewMode(itemType, descriptor)` is the extension seam:
 * a page opts in by item type, and a new mode is added here (or by a feature
 * module) without touching any host page.
 *
 * PO decision 2026-12-04 (slice 1): only `explorer` and `grid` are implemented.
 * `board`, `matrix`, `timeline`, `graph` and `gallery` stay in the catalogue as
 * reserved descriptors — they carry the stable ID and label but report
 * `isAvailable() === false`, so they never appear in the switch.
 */

import {
  CalendarRange,
  Images,
  Kanban,
  LayoutGrid,
  ListTree,
  Network,
  Table2,
} from "lucide-react";

import { ArtifactTableView } from "../shared/ArtifactTable";
import type { AttributeItemType } from "../../api/attribute-definitions";
import type {
  ViewModeContext,
  ViewModeDescriptor,
  ViewModeId,
} from "./types";

export const DEFAULT_VIEW_MODE_ID = "explorer";
export const EXPLORER_VIEW_MODE_ID = "explorer";
export const GRID_VIEW_MODE_ID = "grid";

/** `explorer` — the list/detail split (the former “list”). */
export const EXPLORER_VIEW_MODE: ViewModeDescriptor = {
  id: EXPLORER_VIEW_MODE_ID,
  labelKey: "viewModes.explorer.label",
  descriptionKey: "viewModes.explorer.description",
  icon: ListTree,
  layout: "split",
  selection: "pane",
  toolbar: "host",
  capabilities: { filters: true, savedViews: false, bulkActions: false, inlineEdit: false },
  implemented: true,
  render: (ctx) => ctx.list,
};

/** `grid` — the full-width table (the former “table”, #2212). */
export const GRID_VIEW_MODE: ViewModeDescriptor = {
  id: GRID_VIEW_MODE_ID,
  labelKey: "viewModes.grid.label",
  descriptionKey: "viewModes.grid.description",
  icon: Table2,
  layout: "full",
  selection: "overlay",
  toolbar: "mode",
  capabilities: { filters: true, savedViews: true, bulkActions: true, inlineEdit: true },
  implemented: true,
  render: (ctx) => (
    <ArtifactTableView
      itemType={ctx.itemType}
      onOpenRow={
        ctx.onOpenRow ? (row) => ctx.onOpenRow?.(row.id) : undefined
      }
    />
  ),
};

/** Reserved IDs (PO O1): documented, labelled, never offered in slice 1. */
export const BOARD_VIEW_MODE: ViewModeDescriptor = {
  id: "board",
  labelKey: "viewModes.board.label",
  descriptionKey: "viewModes.board.description",
  icon: Kanban,
  layout: "full",
  selection: "overlay",
  toolbar: "mode",
  capabilities: { filters: true, savedViews: true, bulkActions: true, inlineEdit: false },
  implemented: false,
  isAvailable: () => false,
};

export const MATRIX_VIEW_MODE: ViewModeDescriptor = {
  id: "matrix",
  labelKey: "viewModes.matrix.label",
  descriptionKey: "viewModes.matrix.description",
  icon: LayoutGrid,
  layout: "full",
  selection: "overlay",
  toolbar: "mode",
  capabilities: { filters: true, savedViews: true, bulkActions: false, inlineEdit: false },
  implemented: false,
  isAvailable: () => false,
};

export const TIMELINE_VIEW_MODE: ViewModeDescriptor = {
  id: "timeline",
  labelKey: "viewModes.timeline.label",
  descriptionKey: "viewModes.timeline.description",
  icon: CalendarRange,
  layout: "full",
  selection: "none",
  toolbar: "mode",
  capabilities: { filters: true, savedViews: false, bulkActions: false, inlineEdit: false },
  implemented: false,
  isAvailable: () => false,
};

export const GRAPH_VIEW_MODE: ViewModeDescriptor = {
  id: "graph",
  labelKey: "viewModes.graph.label",
  descriptionKey: "viewModes.graph.description",
  icon: Network,
  layout: "full",
  selection: "overlay",
  toolbar: "mode",
  capabilities: { filters: true, savedViews: false, bulkActions: false, inlineEdit: false },
  implemented: false,
  isAvailable: () => false,
};

export const GALLERY_VIEW_MODE: ViewModeDescriptor = {
  id: "gallery",
  labelKey: "viewModes.gallery.label",
  descriptionKey: "viewModes.gallery.description",
  icon: Images,
  layout: "full",
  selection: "overlay",
  toolbar: "mode",
  capabilities: { filters: true, savedViews: false, bulkActions: false, inlineEdit: false },
  implemented: false,
  isAvailable: () => false,
};

/** The full named catalogue, by stable ID (reserved entries included). */
export const VIEW_MODE_CATALOG: Readonly<Record<ViewModeId, ViewModeDescriptor>> = {
  explorer: EXPLORER_VIEW_MODE,
  grid: GRID_VIEW_MODE,
  board: BOARD_VIEW_MODE,
  matrix: MATRIX_VIEW_MODE,
  timeline: TIMELINE_VIEW_MODE,
  graph: GRAPH_VIEW_MODE,
  gallery: GALLERY_VIEW_MODE,
};

/**
 * Modes a page declares, by artifact type. A page that has not opted in gets
 * only `explorer` (the documented default, REQ-VM-07) — it never gets a mode
 * it cannot render.
 */
const registeredModes = new Map<string, ViewModeDescriptor[]>([
  ["Requirement", [EXPLORER_VIEW_MODE, GRID_VIEW_MODE]],
]);

/**
 * Declare one mode for an artifact type.
 *
 * This is the documented extension seam (and the test seam for the
 * “third mode without touching RequirementEditors” acceptance criterion): a
 * new mode registers itself, the host page keeps working unchanged.
 *
 * @throws Error when the same ID is already declared for the type — two
 * definitions of one ID would make resolution non-deterministic.
 */
export function registerViewMode(
  itemType: AttributeItemType | string,
  descriptor: ViewModeDescriptor
): void {
  const current = registeredModes.get(itemType) ?? [EXPLORER_VIEW_MODE];
  if (current.some((mode) => mode.id === descriptor.id)) {
    throw new Error(
      `View mode ${descriptor.id} is already registered for ${itemType}`
    );
  }
  registeredModes.set(itemType, [...current, descriptor]);
}

/** Remove a registration (used by the registry contract test's cleanup). */
export function unregisterViewMode(
  itemType: AttributeItemType | string,
  modeId: ViewModeId
): void {
  const current = registeredModes.get(itemType);
  if (!current) return;
  registeredModes.set(
    itemType,
    current.filter((mode) => mode.id !== modeId)
  );
}

/** Every mode declared for an artifact type, in declaration order. */
export function getViewModesForItemType(
  itemType: AttributeItemType | string
): ViewModeDescriptor[] {
  return [...(registeredModes.get(itemType) ?? [EXPLORER_VIEW_MODE])];
}

/** The declared modes that are actually offered for `ctx` (REQ-VM-09). */
export function getAvailableViewModes(
  modes: readonly ViewModeDescriptor[],
  ctx: ViewModeContext
): ViewModeDescriptor[] {
  return modes.filter((mode) => mode.implemented && (mode.isAvailable?.(ctx) ?? true));
}

/**
 * Resolve a candidate ID against the available modes.
 *
 * An unknown, removed or unavailable ID (deep link, stale persistence) falls
 * back to the default mode **without an error state** (REQ-VM-06/09). Never
 * returns `undefined` as long as at least one mode is available.
 */
export function resolveViewMode(
  candidate: string | null | undefined,
  availableModes: readonly ViewModeDescriptor[],
  defaultModeId: ViewModeId = DEFAULT_VIEW_MODE_ID
): ViewModeDescriptor {
  const pool = availableModes.length > 0 ? availableModes : [EXPLORER_VIEW_MODE];
  const match = candidate
    ? pool.find((mode) => mode.id === candidate)
    : undefined;
  if (match) return match;
  const fallback = pool.find((mode) => mode.id === defaultModeId);
  return fallback ?? pool[0];
}
