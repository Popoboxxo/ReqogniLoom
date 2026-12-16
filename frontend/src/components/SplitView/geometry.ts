/**
 * REQ-L1-084 / ADR-030 — pure tree-width geometry for the generic SplitView.
 *
 * The divider's bounds are a function of the measured content box, the
 * configured `minWidths`, the `ratio` initial value and the optional
 * per-module default. That derivation used to live inline in `SplitView.tsx`
 * (issue #2105 and the ADR-030 upper clamp), where it was only observable
 * through a rendered component. It is a pure number transformation — no React,
 * no DOM — so it lives here and is pinned by `geometry.test.ts`.
 *
 * `<SplitView>` stays authoritative for *when* this runs (the `contentWidth`
 * comes from a layout effect plus a `ResizeObserver`) and for the controlled /
 * uncontrolled state that is clamped against these bounds. The clamp contract
 * itself is `clampTreeWidth` / `computeTreeWidthEffMax` from
 * `hooks/useTreeWidth` — the same functions the persistence layer uses, so the
 * runtime bounds and the stored bounds cannot drift apart.
 *
 * leaf_id: COMP-RF-005-SplitView
 */

import {
  clampTreeWidth,
  computeTreeWidthEffMax,
  TREE_WIDTH_DIVIDER_PX,
} from "../../hooks/useTreeWidth";

/** Default `[list%, detail%]` INITIAL ratio (UI_KONZEPT ch. 6.1). */
export const DEFAULT_RATIO: [number, number] = [40, 60];

/** Default `[listPx, detailPx]` clamp bounds, matching `--list-min` /
 *  `--detail-min` in tokens.css. */
export const DEFAULT_MIN_WIDTHS: [number, number] = [380, 520];

/**
 * Task 8 fallback defaults; Task 9 replaces these with the persisted
 * `useTreeWidth` defaults per module. Out-of-range values are clamped.
 *
 * Deliberately the four modules this component was specified with, NOT the
 * wider `DEFAULT_TREE_WIDTH_BY_MODULE` map in `hooks/useTreeWidth` (18 entries):
 * a `moduleType` outside these four keeps falling through to the ratio-derived
 * initial width exactly as before (issue #2105 audit, `geometry.test.ts` — e.g.
 * `goals` must resolve to the ratio value, not to 380). Swapping in the wider
 * map would silently move every such host's divider.
 */
export const DEFAULT_TREE_WIDTH_BY_MODULE: Readonly<Record<string, number>> = {
  adr: 350,
  adrs: 350,
  requirement: 424,
  requirements: 424,
};

/** Inputs of one tree-width geometry resolution. */
export interface SplitGeometryInput {
  /** Measured width of the split row's content box in px (`0` while unmeasured). */
  contentWidth: number;

  /** `[listPx, detailPx]` clamp bounds. Defaults to `DEFAULT_MIN_WIDTHS`. */
  minWidths?: readonly [number, number];

  /** `[list%, detail%]` initial ratio. Defaults to `DEFAULT_RATIO`. */
  ratio?: readonly [number, number];

  /** Module identifier for the per-module default tree width. */
  moduleType?: string;

  /** Per-host default override; wins over the module default. */
  defaultTreeWidth?: number;
}

/** Resolved divider geometry in px. */
export interface SplitGeometry {
  /** Detail-side `min-width`, taken from `minWidths[1]`. */
  detailMin: number;

  /** Lower clamp (`aria-valuemin`, `Home`, the list's `min-width`). */
  lower: number;

  /** Upper clamp (`aria-valuemax`, `End`). */
  effMax: number;

  /** Initial (and uncontrolled fallback) list width derived from `ratio`. */
  ratioInitial: number;

  /** Reset target (`Enter`, double-click): the module/host default, clamped. */
  defaultWidth: number;
}

/**
 * Resolve the divider bounds and the two derived widths for one measurement.
 *
 * Order of resolution is part of the contract and must not be reordered:
 *
 * 1. `detailMin = minWidths[1]`
 * 2. `lower` yields to the row (issue #2105) — `min(minWidths[0],
 *    contentWidth − detailMin − divider)`, floored at 0, and the configured
 *    floor whenever the row is unmeasured (`contentWidth <= 0`)
 * 3. `effMax = computeTreeWidthEffMax(contentWidth, lower, detailMin)`
 * 4. `ratioInitial = clamp(ratio[0]% × contentWidth, lower, effMax)`
 * 5. `defaultWidth = clamp(defaultTreeWidth ?? moduleDefault ?? ratio[0]% ×
 *    contentWidth, lower, effMax)`
 *
 * The input is a plain record of the measurement, the clamp bounds and the
 * reset-default sources; nothing is read from the DOM or from module state.
 *
 * @returns the resolved geometry in px
 */
export function resolveSplitGeometry({
  contentWidth,
  minWidths = DEFAULT_MIN_WIDTHS,
  ratio = DEFAULT_RATIO,
  moduleType,
  defaultTreeWidth,
}: SplitGeometryInput): SplitGeometry {
  const detailMin = minWidths[1];
  // Issue #2105: the list's lower clamp must yield when the row cannot hold
  // `lower + divider + detailMin`. Without this the detail pane's own
  // `min-width` overflows the row (720px available at 768×1024 vs
  // 320 + 24 + 448 = 792) and the overflow is clipped, taking the inspector
  // rail's hit-test area with it. On wide rows the expression is a no-op,
  // so desktop geometry is unchanged. An unmeasured row (`contentWidth` 0,
  // e.g. a pane inside a hidden tab) keeps the token floor instead of
  // collapsing to 0 — the ResizeObserver corrects it once it is visible.
  const lower =
    contentWidth > 0
      ? Math.min(minWidths[0], Math.max(0, contentWidth - detailMin - TREE_WIDTH_DIVIDER_PX))
      : minWidths[0];
  const effMax = computeTreeWidthEffMax(contentWidth, lower, detailMin);
  const ratioInitial = clampTreeWidth((ratio[0] / 100) * contentWidth, lower, effMax);

  const moduleDefault = moduleType ? DEFAULT_TREE_WIDTH_BY_MODULE[moduleType] : undefined;
  const defaultRaw = defaultTreeWidth ?? moduleDefault ?? (ratio[0] / 100) * contentWidth;
  const defaultWidth = clampTreeWidth(defaultRaw, lower, effMax);

  return { detailMin, lower, effMax, ratioInitial, defaultWidth };
}
