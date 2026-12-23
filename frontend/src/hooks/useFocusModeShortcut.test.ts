/**
 * Tests for the focus-mode keyboard contract (Issue #2216).
 *
 * `isFocusModeToggleEvent` is the pure classifier behind the document-level
 * listener, so the modifier rules can be pinned without a browser.
 */

import { describe, it, expect } from "vitest";

import { isFocusModeToggleEvent } from "./useFocusModeShortcut";

function keydown(init: KeyboardEventInit = {}): KeyboardEvent {
  return new KeyboardEvent("keydown", { key: "f", ...init });
}

describe("isFocusModeToggleEvent", () => {
  it("matches the bare F key", () => {
    expect(isFocusModeToggleEvent(keydown())).toBe(true);
  });

  it("matches the physical KeyF on a non-Latin layout", () => {
    expect(isFocusModeToggleEvent(keydown({ key: "а", code: "KeyF" }))).toBe(true);
  });

  it("still accepts an uppercase F that does not come from Shift (CapsLock)", () => {
    expect(isFocusModeToggleEvent(keydown({ key: "F" }))).toBe(true);
  });

  it("ignores Shift+F", () => {
    // N-1028: `event.key` is the uppercase "F" here, so without the explicit
    // shiftKey exclusion Shift+F would toggle focus mode.
    expect(isFocusModeToggleEvent(keydown({ key: "F", shiftKey: true }))).toBe(false);
  });

  it("ignores Ctrl/Cmd/Alt+F so the browser find keeps working", () => {
    expect(isFocusModeToggleEvent(keydown({ ctrlKey: true }))).toBe(false);
    expect(isFocusModeToggleEvent(keydown({ metaKey: true }))).toBe(false);
    expect(isFocusModeToggleEvent(keydown({ altKey: true }))).toBe(false);
  });

  it("ignores other keys", () => {
    expect(isFocusModeToggleEvent(keydown({ key: "g", code: "KeyG" }))).toBe(false);
  });
});
