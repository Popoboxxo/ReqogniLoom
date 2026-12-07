/**
 * REQ-219 (#2214) — named, extensible view modes for artifact pages.
 *
 * A *view mode* is a named presentation descriptor, not a boolean switch. The
 * page owns no `if (mode === …)` chain: it hands the registry descriptor and
 * the per-mode content to `<ArtifactViewHost>`, which resolves the descriptor's
 * layout contract (`split` / `full`), the selection semantics (`pane` /
 * `overlay` / `none`) and the toolbar ownership.
 *
 * The IDs are stable, kebab-case and never localized (URL, telemetry and test
 * stability, REQ-VM-03). Adding a mode is a registry entry plus (optionally) a
 * page that declares it — never a change to an existing page.
 */

import type { ReactNode } from "react";
import type { LucideIcon } from "lucide-react";

import type { AttributeItemType } from "../../api/attribute-definitions";

/** Stable mode id (`explorer`, `grid`, …). Never localized, never renamed. */
export type ViewModeId = string;

/**
 * Layout class (REQ-VM-04):
 * - `split`: list + detail side by side (SplitView with a detail pane);
 * - `full`: one surface across the full content width, no detail pane.
 */
export type LayoutClass = "split" | "full";

/**
 * Selection semantics (REQ-VM-05):
 * - `pane`: the detail is the split's second column;
 * - `overlay`: the detail opens over the surface, the surface width is stable;
 * - `none`: analysis-only mode without a detail surface.
 */
export type SelectionMode = "pane" | "overlay" | "none";

/**
 * Toolbar ownership (REQ-VM-11): `host` = the page's own filters,
 * `mode` = the mode brings its own filter/saved-view toolbar, `both`.
 */
export type ToolbarOwnership = "host" | "mode" | "both";

/** Capabilities a mode declares so the toolbar never offers what it cannot do. */
export interface ViewModeCapabilities {
  filters?: boolean;
  savedViews?: boolean;
  bulkActions?: boolean;
  inlineEdit?: boolean;
}

/** Context for availability checks (`isAvailable`, REQ-VM-09). */
export interface ViewModeContext {
  itemType: AttributeItemType;
  workspaceId?: string;
}

/**
 * Context handed to a descriptor's `render`. The page supplies the pieces it
 * owns (the list column, the detail surface); the descriptor decides which of
 * them it shows and in which layout.
 */
export interface ViewModeRenderContext {
  itemType: AttributeItemType;
  /** The page's artifact list (the `split` content). */
  list: ReactNode;
  /** The page's detail surface, or `null` when nothing is selected. */
  detail: ReactNode | null;
  /** Opens the selected artifact (row click in a full-width mode). */
  onOpenRow?: (id: string) => void;
}

/** One named view mode. */
export interface ViewModeDescriptor {
  /** Stable, kebab-case, never localized (REQ-VM-02/03). */
  id: ViewModeId;
  /** i18n key of the visible label, e.g. `viewModes.grid.label`. */
  labelKey: string;
  /** Optional i18n key for a longer description (tooltip/help). */
  descriptionKey?: string;
  icon: LucideIcon;
  layout: LayoutClass;
  selection: SelectionMode;
  toolbar: ToolbarOwnership;
  capabilities: ViewModeCapabilities;
  /**
   * `false` for reserved catalogue entries: they document the ID/label but are
   * not offered (PO decision 2026-12-04 — slice 1 ships `explorer` + `grid`).
   */
  implemented: boolean;
  /** Availability gate (role, feature flag, viewport, …). Absent = available. */
  isAvailable?(ctx: ViewModeContext): boolean;
  /** Content of the mode. Absent only for reserved, unavailable entries. */
  render?(ctx: ViewModeRenderContext): ReactNode;
}
