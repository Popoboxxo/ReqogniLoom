/**
 * Vitest test setup — configures @testing-library/jest-dom matchers.
 *
 * req_id: REQ-L2-RF-010, REQ-L2-RF-004
 */
import "@testing-library/jest-dom";

// Polyfill ResizeObserver for jsdom (not implemented natively in jsdom).
// Required by CanvasEditor (COMP-RF-005, REQ-L2-DS-006) which observes
// the canvas wrapper element for resize events.
if (typeof globalThis.ResizeObserver === "undefined") {
  globalThis.ResizeObserver = class ResizeObserver {
    observe(): void {}
    unobserve(): void {}
    disconnect(): void {}
  };
}

// jsdom does not implement HTMLFormElement.prototype.requestSubmit. Dispatch a
// SubmitEvent when available so handlers can read `event.submitter`; fall back
// to a plain Event on runtimes that lack the constructor (FE-008).
if (typeof HTMLFormElement !== "undefined" && !HTMLFormElement.prototype.requestSubmit) {
  HTMLFormElement.prototype.requestSubmit = function (
    this: HTMLFormElement,
    submitter?: HTMLElement | null
  ): void {
    if (!this.reportValidity()) return;
    const init = { bubbles: true, cancelable: true };
    const event =
      typeof SubmitEvent !== "undefined"
        ? new SubmitEvent("submit", { ...init, submitter: submitter ?? null })
        : Object.assign(new Event("submit", init), { submitter: submitter ?? null });
    this.dispatchEvent(event);
  };
}

// jsdom has no layout, so the geometry APIs CodeMirror's measure pass calls are
// absent. Empty rects are sufficient: no unit test asserts real geometry, and
// the editor's document buffer is what these suites read. Without this, CM6
// throws `textRange(...).getClientRects is not a function` asynchronously after
// a keystroke (#2263/#2267).
function emptyRectList(): DOMRectList {
  return Object.assign([], {
    item: () => null,
  }) as unknown as DOMRectList;
}

if (typeof Range !== "undefined") {
  if (!Range.prototype.getClientRects) {
    Range.prototype.getClientRects = emptyRectList;
  }
  if (!Range.prototype.getBoundingClientRect) {
    Range.prototype.getBoundingClientRect = () => new DOMRect(0, 0, 0, 0);
  }
}

if (typeof Element !== "undefined" && !Element.prototype.getClientRects) {
  Element.prototype.getClientRects = emptyRectList;
}

