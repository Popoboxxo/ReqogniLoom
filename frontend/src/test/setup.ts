/**
 * Vitest test setup — configures @testing-library/jest-dom matchers.
 *
 * req_id: REQ-L2-RF-010, REQ-L2-RF-004
 */
import "@testing-library/jest-dom";
import { beforeEach } from "vitest";

import { queryClient } from "../queries/queryClient";
import { clearWorkspaceListCache } from "../utils/workspaceListCache";

// Issue #2344: the shared QueryClient now caches the per-(workspace, item type)
// attribute definition/schema reads. Each test mocks the API on its own, so an
// answer cached by one test would otherwise satisfy the next test's render
// without ever calling its mock. Dropping just those read models keeps the
// client's retry/default configuration intact.
beforeEach(() => {
  queryClient.removeQueries({ queryKey: ["attribute-definitions"] });
  // Issue #2342: the workspace list is cached per tab across page loads. Tests
  // mount fresh providers against fresh mocks, so the cache must not survive
  // from one test into the next.
  clearWorkspaceListCache();
});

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
