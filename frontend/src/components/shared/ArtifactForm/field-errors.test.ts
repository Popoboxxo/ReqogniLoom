/**
 * field-errors — flattened-message parsing regressions.
 *
 * H-55: `parseFieldErrors` used to `continue` past chunks it could not
 * attribute, so a partially parsable message returned the parsable fields and
 * silently dropped the rest (no banner, because the caller only shows one when
 * the map is empty). The parse is now all-or-nothing per message: any
 * unattributable chunk degrades the whole message to `{}`, which the caller
 * renders in its form-level banner.
 */

import { describe, it, expect } from "vitest";
import { fieldErrorsFromException, parseFieldErrors } from "./field-errors";

describe("parseFieldErrors", () => {
  it("reverses the backend's joined message format", () => {
    expect(parseFieldErrors("title: is required; uid: does not match")).toEqual({
      title: ["is required"],
      uid: ["does not match"],
    });
  });

  it("splits multiple messages for one attribute", () => {
    expect(parseFieldErrors("effort: must be a number, must be >= 1")).toEqual({
      effort: ["must be a number", "must be >= 1"],
    });
  });

  it("returns {} for a message that does not match the format", () => {
    expect(parseFieldErrors("Internal server error")).toEqual({});
  });

  it("degrades the whole message when one chunk is unparsable (H-55)", () => {
    // Before the fix this returned { title: ["is required"] } and the
    // trailing chunk was lost without any banner.
    expect(parseFieldErrors("title: is required; Internal server error")).toEqual({});
    expect(parseFieldErrors("title: is required; must be one of: a, b")).toEqual({});
  });

  it("ignores empty chunks from a trailing separator", () => {
    expect(parseFieldErrors("title: is required; ")).toEqual({ title: ["is required"] });
  });
});

describe("fieldErrorsFromException", () => {
  it("prefers the structured error.details envelope over the flat message", () => {
    const thrown = {
      error: {
        code: "VALIDATION_ERROR",
        message: "title: is required; effort: must be >= 1",
        details: [
          { field: "title", errors: ["is required"] },
          { field: "effort", errors: ["must be >= 1"] },
        ],
      },
    };
    expect(fieldErrorsFromException(thrown, "is required")).toEqual({
      title: ["is required"],
      effort: ["must be >= 1"],
    });
  });

  it("falls back to parsing the message when no details are present", () => {
    expect(fieldErrorsFromException(new Error("x"), "title: is required")).toEqual({
      title: ["is required"],
    });
  });

  it("returns {} for a partially parsable message so the banner shows it (H-55)", () => {
    expect(fieldErrorsFromException({}, "title: is required; Internal server error")).toEqual({});
  });
});
