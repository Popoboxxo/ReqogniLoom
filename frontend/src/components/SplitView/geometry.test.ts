/**
 * ADR-030 / issue #2105 — pure tree-width geometry for `<SplitView>`.
 *
 * `resolveSplitGeometry` is the derivation that used to sit inline in
 * `SplitView.tsx`: the issue #2105 lower-clamp yield, the ADR-030 `effMax`
 * formula, the `ratio`-derived initial width and the reset default. It is a
 * pure number transformation, so every number is pinned here — no DOM, no
 * `getBoundingClientRect` stub, no ResizeObserver.
 *
 * The two measured cases are the ones the component test
 * (`SplitView.test.tsx`) asserts through a rendered divider; they are repeated
 * here so a regression names the formula instead of an `aria-valuemin`.
 */
import { describe, expect, it } from "vitest";

import {
  DEFAULT_MIN_WIDTHS,
  DEFAULT_RATIO,
  DEFAULT_TREE_WIDTH_BY_MODULE,
  resolveSplitGeometry,
} from "./geometry";

/** The split row at 768×1024 offers 720px (page shell padding 24px). */
const NARROW_ROW = 720;
/** 768 + ... — a row wide enough that the configured floor survives. */
const WIDE_ROW = 976;
/** The measured content width `SplitView.test.tsx` uses. */
const DEFAULT_ROW = 1200;
/** The issue #2105 host configuration (Requirements editor). */
const NARROW_MIN_WIDTHS: readonly [number, number] = [320, 448];
const DIVIDER_PX = 24;

describe("resolveSplitGeometry — defaults", () => {
  it("resolves the documented default bounds at 1200px content width", () => {
    const geometry = resolveSplitGeometry({ contentWidth: DEFAULT_ROW });

    expect(DEFAULT_RATIO).toEqual([40, 60]);
    expect(DEFAULT_MIN_WIDTHS).toEqual([380, 520]);
    expect(geometry.detailMin).toBe(520);
    // 1200 - 520 - 24 = 656 > 380, so the configured floor survives.
    expect(geometry.lower).toBe(380);
    // min(0.7 * 1200, 1200 - 520 - 24) = min(840, 656) = 656
    expect(geometry.effMax).toBe(656);
    // 40% of 1200 = 480, inside [380, 656].
    expect(geometry.ratioInitial).toBe(480);
    // No module type and no override: the ratio value is the reset target too.
    expect(geometry.defaultWidth).toBe(480);
  });

  it("interprets minWidths as clamp bounds and the ratio as the initial value", () => {
    const geometry = resolveSplitGeometry({
      contentWidth: DEFAULT_ROW,
      ratio: [10, 90],
      minWidths: [420, 500],
    });

    // 10% of 1200 = 120, below the lower clamp — the clamp wins.
    expect(geometry.ratioInitial).toBe(420);
    expect(geometry.lower).toBe(420);
    // min(0.7 * 1200, 1200 - 500 - 24) = min(840, 676) = 676
    expect(geometry.effMax).toBe(676);
    expect(geometry.defaultWidth).toBe(420);
  });
});

describe("resolveSplitGeometry — issue #2105 lower-clamp yield", () => {
  it("yields the lower clamp on a 720px row", () => {
    const geometry = resolveSplitGeometry({
      contentWidth: NARROW_ROW,
      minWidths: NARROW_MIN_WIDTHS,
    });

    // min(320, 720 - 448 - 24) = min(320, 248) = 248
    expect(geometry.lower).toBe(248);
    // min(0.7 * 720, 720 - 448 - 24) = min(504, 248) = 248 — the detail pane's
    // 448px min-width plus divider plus list fits exactly.
    expect(geometry.effMax).toBe(248);
    // 40% of 720 = 288, clamped into [248, 248].
    expect(geometry.ratioInitial).toBe(248);
    expect(geometry.defaultWidth).toBe(248);
  });

  it("keeps the configured lower clamp when the row has room", () => {
    const geometry = resolveSplitGeometry({
      contentWidth: WIDE_ROW,
      minWidths: NARROW_MIN_WIDTHS,
    });

    // 976 - 448 - 24 = 504 > 320, so the configured floor wins.
    expect(geometry.lower).toBe(320);
    // min(0.7 * 976, 976 - 448 - 24) = min(683.2, 504) = 504
    expect(geometry.effMax).toBe(504);
    // 40% of 976 = 390.4 → 390, inside [320, 504].
    expect(geometry.ratioInitial).toBe(390);
  });

  it("holds the 24px divider constant in the yield formula", () => {
    // A row of exactly lower + divider + detailMin still fits the floor.
    const fitted = resolveSplitGeometry({
      contentWidth: 320 + DIVIDER_PX + 448,
      minWidths: NARROW_MIN_WIDTHS,
    });
    expect(fitted.lower).toBe(320);

    // One pixel less and the floor yields by exactly one pixel.
    const tighter = resolveSplitGeometry({
      contentWidth: 320 + DIVIDER_PX + 448 - 1,
      minWidths: NARROW_MIN_WIDTHS,
    });
    expect(tighter.lower).toBe(319);
  });

  it("floors the yield at 0 instead of going negative on an undersized row", () => {
    const geometry = resolveSplitGeometry({
      contentWidth: 100,
      minWidths: NARROW_MIN_WIDTHS,
    });

    // 100 - 448 - 24 = -372 → the max(0, …) floor applies.
    expect(geometry.lower).toBe(0);
    expect(geometry.effMax).toBe(0);
    expect(geometry.ratioInitial).toBe(0);
  });
});

describe("resolveSplitGeometry — unmeasured and non-finite input", () => {
  it("keeps the token floor while the row is unmeasured (contentWidth 0)", () => {
    const geometry = resolveSplitGeometry({ contentWidth: 0 });

    // No measurement: the configured floor is kept instead of collapsing to 0,
    // so a pane inside a hidden tab does not render a 0px tree.
    expect(geometry.lower).toBe(DEFAULT_MIN_WIDTHS[0]);
    // computeTreeWidthEffMax collapses to its floor for a non-positive width.
    expect(geometry.effMax).toBe(DEFAULT_MIN_WIDTHS[0]);
    expect(geometry.ratioInitial).toBe(DEFAULT_MIN_WIDTHS[0]);
    expect(geometry.defaultWidth).toBe(DEFAULT_MIN_WIDTHS[0]);
  });

  it("maps a non-finite default tree width to the lower clamp", () => {
    const geometry = resolveSplitGeometry({
      contentWidth: DEFAULT_ROW,
      defaultTreeWidth: Number.NaN,
    });

    // `??` does not skip NaN, and clampTreeWidth maps non-finite input to `min`.
    expect(geometry.lower).toBe(380);
    expect(geometry.defaultWidth).toBe(380);
  });

  it("treats ±Infinity like any other non-finite width (lower clamp wins)", () => {
    const positive = resolveSplitGeometry({
      contentWidth: DEFAULT_ROW,
      defaultTreeWidth: Number.POSITIVE_INFINITY,
    });
    const negative = resolveSplitGeometry({
      contentWidth: DEFAULT_ROW,
      defaultTreeWidth: Number.NEGATIVE_INFINITY,
    });

    // The `Number.isFinite` guard in clampTreeWidth runs before the min/max
    // arithmetic, so ±Infinity lands on the floor as well — not on effMax.
    expect(positive.defaultWidth).toBe(380);
    expect(negative.defaultWidth).toBe(380);
  });

  it("maps a non-finite ratio to the lower clamp", () => {
    const geometry = resolveSplitGeometry({
      contentWidth: DEFAULT_ROW,
      ratio: [Number.NaN, 60],
    });

    expect(geometry.ratioInitial).toBe(380);
    // The ratio is also the last-resort default, so it lands on the floor too.
    expect(geometry.defaultWidth).toBe(380);
  });
});

describe("resolveSplitGeometry — per-module default map", () => {
  it("uses the local four-module map, not the wider useTreeWidth map", () => {
    expect(DEFAULT_TREE_WIDTH_BY_MODULE).toEqual({
      adr: 350,
      adrs: 350,
      requirement: 424,
      requirements: 424,
    });
  });

  it("applies the module default as the reset target", () => {
    const geometry = resolveSplitGeometry({
      contentWidth: DEFAULT_ROW,
      moduleType: "requirements",
    });

    // 424 sits inside [380, 656].
    expect(geometry.defaultWidth).toBe(424);
    // The initial width is untouched — the module default is only the reset.
    expect(geometry.ratioInitial).toBe(480);
  });

  it("clamps an out-of-range module default to the lower clamp", () => {
    const geometry = resolveSplitGeometry({
      contentWidth: DEFAULT_ROW,
      moduleType: "adr",
    });

    // ADR's 350px default is below the 380px floor — the clamp wins.
    expect(geometry.defaultWidth).toBe(380);
  });

  it("falls back to the ratio for a module type outside the local map", () => {
    // `goals` is absent from the local four-module map but present (380) in
    // `hooks/useTreeWidth`'s wider map — this asserts the local map decides, so
    // every such host keeps the ratio-derived reset it had before the split.
    const geometry = resolveSplitGeometry({
      contentWidth: DEFAULT_ROW,
      moduleType: "goals",
    });

    expect(geometry.defaultWidth).toBe(480);
  });

  it("lets an explicit defaultTreeWidth win over the module default", () => {
    const explicit = resolveSplitGeometry({
      contentWidth: DEFAULT_ROW,
      moduleType: "requirements",
      defaultTreeWidth: 500,
    });
    expect(explicit.defaultWidth).toBe(500);

    // Precedence is defaultTreeWidth ?? moduleDefault ?? ratio — a `0` is a
    // real value for `??` and therefore clamps to the lower bound.
    const zero = resolveSplitGeometry({
      contentWidth: DEFAULT_ROW,
      moduleType: "requirements",
      defaultTreeWidth: 0,
    });
    expect(zero.defaultWidth).toBe(380);
  });

  it("treats an empty module type as absent", () => {
    const geometry = resolveSplitGeometry({ contentWidth: DEFAULT_ROW, moduleType: "" });

    expect(geometry.defaultWidth).toBe(480);
  });
});

describe("resolveSplitGeometry — effMax keeps the ADR-030 70% ceiling", () => {
  it("caps a very wide row at 70% of the content width", () => {
    const geometry = resolveSplitGeometry({
      contentWidth: 2000,
      minWidths: NARROW_MIN_WIDTHS,
    });

    // min(1400, 2000 - 448 - 24 = 1528) = 1400
    expect(geometry.effMax).toBe(1400);
    expect(geometry.ratioInitial).toBe(800);
  });
});
