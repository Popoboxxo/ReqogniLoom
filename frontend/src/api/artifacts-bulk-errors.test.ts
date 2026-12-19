/**
 * M-335 — `extractBulkErrors` must not trust the server shape.
 *
 * The declared contract is `errors: BulkUpdateErrorEntry[]`, but the wire can
 * carry `null`, a string or an object missing `code`/`message` (a proxy error
 * page, a future server-side change). An unchecked cast would hand consumers
 * `undefined` where the type promises a string, so every row is normalised and
 * malformed rows degrade to positional defaults instead of crashing a caller.
 */

import { describe, it, expect } from "vitest";
import { extractBulkErrors } from "./artifacts";

describe("extractBulkErrors (M-335)", () => {
  it("keeps well-formed entries unchanged", () => {
    const errors = [
      { index: 2, artifact_id: "art-1", code: "FIELD_FROZEN", message: "frozen", field: "title" },
      { index: 3, artifact_id: "art-2", code: "CONFLICT", message: "stale" },
    ];
    expect(extractBulkErrors({ updated: [], errors })).toEqual(errors);
  });

  it("normalises malformed entries instead of casting them through", () => {
    const result = extractBulkErrors({
      errors: [
        null,
        "not an entry",
        { message: 42, code: null, artifact_id: 7, field: "" },
        { code: "CONFLICT", message: "stale", index: 5, field: "body" },
      ],
    });

    expect(result).toEqual([
      { index: 0, artifact_id: "", code: "UNKNOWN", message: "" },
      { index: 1, artifact_id: "", code: "UNKNOWN", message: "" },
      { index: 2, artifact_id: "", code: "UNKNOWN", message: "" },
      { index: 5, artifact_id: "", code: "CONFLICT", message: "stale", field: "body" },
    ]);
  });

  it("maps the REST error envelope when no errors list is present", () => {
    const result = extractBulkErrors({
      error: {
        code: "CONFLICT",
        message: "batch rejected",
        details: [{ field: "title", errors: ["too long"] }],
      },
    });

    expect(result).toEqual([
      { index: 0, artifact_id: "", code: "CONFLICT", message: "too long", field: "title" },
    ]);
  });

  it("degrades a transport error without a body to an empty list", () => {
    expect(extractBulkErrors(new Error("network"))).toEqual([]);
    expect(extractBulkErrors(null)).toEqual([]);
  });
});
