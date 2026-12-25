import { describe, expect, it } from "vitest";

import { normalizeSteps, pairsToSteps, stepsToPairs } from "./testSteps";

describe("testSteps adapters (#1564)", () => {
  it("normalizes a pure legacy pair list into when/then steps", () => {
    const steps = normalizeSteps([
      { step: "click save", expected_result: "saved" },
      { step: "reload", expected_result: "" },
    ]);
    expect(steps).toEqual([
      { step_type: "when", text: "click save" },
      { step_type: "then", text: "saved" },
      { step_type: "when", text: "reload" },
    ]);
  });

  it("M-1040: keeps expected_result of legacy entries in a mixed list", () => {
    const steps = normalizeSteps([
      { step_type: "given", text: "a workspace" },
      { step: "click save", expected_result: "saved" },
      { step_type: "then", text: "badge visible" },
    ]);
    expect(steps).toEqual([
      { step_type: "given", text: "a workspace" },
      { step_type: "when", text: "click save" },
      { step_type: "then", text: "saved" },
      { step_type: "then", text: "badge visible" },
    ]);
  });

  it("round-trips pairs and steps without dropping text", () => {
    const pairs = [{ step: "act", expected_result: "expect" }];
    const steps = pairsToSteps(pairs);
    expect(stepsToPairs(steps)).toEqual(pairs);
  });
});
