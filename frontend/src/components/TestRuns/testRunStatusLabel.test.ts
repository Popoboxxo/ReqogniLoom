/**
 * Tests for the TestRun status label helper (REQ-050).
 */

import { describe, it, expect } from "vitest";

import { getTestRunStatusLabel } from "./testRunStatusLabel";

describe("getTestRunStatusLabel", () => {
  it("maps a known raw status to its label", () => {
    expect(getTestRunStatusLabel("in_progress")).toBe("In Progress");
    expect(getTestRunStatusLabel("not_run")).toBe("Not Run");
  });

  it("humanizes an unknown status", () => {
    expect(getTestRunStatusLabel("some_new_state")).toBe("Some New State");
  });

  it("never returns inherited Object members as a label", () => {
    // N-0384: a plain lookup resolves `TEST_RUN_STATUS_LABELS["constructor"]`
    // through the prototype chain and hands a function to React.
    expect(getTestRunStatusLabel("constructor")).toBe("Constructor");
    expect(getTestRunStatusLabel("toString")).toBe("ToString");
    expect(typeof getTestRunStatusLabel("hasOwnProperty")).toBe("string");
  });
});
