/**
 * REQ-219 (#2214) — view-mode registry barrel.
 */

export { ArtifactViewHost } from "./ArtifactViewHost";
export { ViewModeSwitch } from "./ViewModeSwitch";
export { useViewMode } from "./use-view-mode";
export type {
  UseViewModeOptions,
  ViewModeSelection,
} from "./use-view-mode";
export {
  BOARD_VIEW_MODE,
  DEFAULT_VIEW_MODE_ID,
  EXPLORER_VIEW_MODE,
  EXPLORER_VIEW_MODE_ID,
  GALLERY_VIEW_MODE,
  GRAPH_VIEW_MODE,
  GRID_VIEW_MODE,
  GRID_VIEW_MODE_ID,
  MATRIX_VIEW_MODE,
  TIMELINE_VIEW_MODE,
  VIEW_MODE_CATALOG,
  getAvailableViewModes,
  getViewModesForItemType,
  registerViewMode,
  resolveViewMode,
  unregisterViewMode,
} from "./registry";
export type { ArtifactViewHostProps } from "./ArtifactViewHost";
export type {
  LayoutClass,
  SelectionMode,
  ToolbarOwnership,
  ViewModeCapabilities,
  ViewModeContext,
  ViewModeDescriptor,
  ViewModeId,
  ViewModeRenderContext,
} from "./types";
