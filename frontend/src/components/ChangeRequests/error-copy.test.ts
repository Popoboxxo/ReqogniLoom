/**
 * #audit M-1251: the error-code lookup must only see the map's OWN keys.
 *
 * `COPY_KEYS[code]` on a plain object literal also walks the prototype chain,
 * so a server code like "toString" resolved to an inherited function and the
 * caller rendered `changeRequests.errors.undefined` instead of a real message.
 */

import { describe, expect, it } from "vitest";

import { ApiRequestError } from "../../api/errors";
import { impactAnchorTestId, resolveImpactErrorCopy } from "./error-copy";

describe("resolveImpactErrorCopy", () => {
  it("maps a known impact code to its copy and anchor", () => {
    const copy = resolveImpactErrorCopy(
      new ApiRequestError({ status: 409, code: "CHANGE_SET_FROZEN" })
    );

    expect(copy).toEqual({ key: "CHANGE_SET_FROZEN", anchor: "change-set" });
  });

  it("does not treat an inherited object key as a known code", () => {
    const copy = resolveImpactErrorCopy(new ApiRequestError({ status: 400, code: "toString" }));

    expect(copy).toEqual({ key: "UNKNOWN", anchor: null });
  });

  it("keeps the server message for an unknown code", () => {
    const copy = resolveImpactErrorCopy(
      new ApiRequestError({ status: 400, code: "SOMETHING_NEW", message: "boom" })
    );

    expect(copy).toEqual({ key: "UNKNOWN", anchor: null, serverMessage: "boom" });
  });

  it("maps a bare 412 to the stale-If-Match copy", () => {
    const copy = resolveImpactErrorCopy(new ApiRequestError({ status: 412 }));

    expect(copy.key).toBe("PRECONDITION_FAILED");
  });

  it("has a testid for every non-null anchor", () => {
    for (const anchor of ["findings", "run", "change-set", "addendum"] as const) {
      expect(impactAnchorTestId(anchor)).not.toBeNull();
    }
    expect(impactAnchorTestId(null)).toBeNull();
  });
});
