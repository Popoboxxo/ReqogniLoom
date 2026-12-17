/**
 * Viewport-relative padding React Flow reserves on each side of a graph when it
 * fits the graph into the canvas.
 *
 * `@xyflow/react` v13 changed the meaning of a unitless `padding` number: it
 * used to be a fraction of the viewport and is now interpreted as PIXELS. A
 * percentage string stays viewport-relative (React Flow resolves it against the
 * width for horizontal and the height for vertical padding) and is the exact
 * equivalent of the historical `padding: 0.2` fraction: with a fraction `p`,
 * v12 reserved `p / (1 + p)` of an axis in total, i.e. `p / (2 * (1 + p))` per
 * side (8.333% for `p = 0.2`).
 */
export const FIT_VIEW_PADDING_PERCENT = 100 / 12;

/** {@link FIT_VIEW_PADDING_PERCENT} as the React Flow padding string. */
export const FIT_VIEW_PADDING: `${number}%` = `${FIT_VIEW_PADDING_PERCENT}%`;
