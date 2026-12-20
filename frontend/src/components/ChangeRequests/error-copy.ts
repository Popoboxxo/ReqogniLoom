/**
 * Change-impact error-code → copy map (spec §4.7 / plan S6.7, S6.12 subset).
 *
 * Why a map and not `extractApiErrorMessage` alone: the change-impact write
 * path rejects with **typed codes** (`CHANGE_IMPACT_OPEN_FINDINGS`,
 * `CHANGE_SET_FROZEN`, `CONFLICT`, …) whose server prose is a log sentence, not
 * a next step. The approver needs "what now" — restart the analysis, open the
 * Findings section, ask the administrator — not the raw envelope.
 *
 * Resolution order (each level is honest about what it knows):
 *   1. a known `code` → translated copy that ends in a concrete next step;
 *   2. a known HTTP status (412 / 409) → the CONFLICT copy, because the codes
 *      for those statuses are not stable across endpoints;
 *   3. the server's own message (it is better than a generic line);
 *   4. `errors.UNKNOWN`.
 *
 * `anchor` is the section a caller should scroll/focus to when the copy says
 * "see …"; `null` means there is nothing in this view to jump to.
 */

import { getApiErrorMeta } from "../../api/client";

/** A section of the CR detail view the copy refers to. */
export type ImpactErrorAnchor = "findings" | "run" | "change-set" | "addendum" | null;

export interface ImpactErrorCopy {
  /** Translation key inside the `changeRequests.errors.*` namespace. */
  key: string;
  /** Section to move focus to after the message is announced. */
  anchor: ImpactErrorAnchor;
  /** The server-provided prose, when it was used verbatim. */
  serverMessage?: string;
}

/** Codes with a dedicated entry in `changeRequests.errors.*`. */
const COPY_KEYS: Record<string, ImpactErrorCopy> = {
  CHANGE_IMPACT_INCOMPLETE: { key: "CHANGE_IMPACT_INCOMPLETE", anchor: "run" },
  CHANGE_IMPACT_MISSING: { key: "CHANGE_IMPACT_MISSING", anchor: "run" },
  CHANGE_IMPACT_OPEN_FINDINGS: {
    key: "CHANGE_IMPACT_OPEN_FINDINGS",
    anchor: "findings",
  },
  CHANGE_IMPACT_POLICY_FORBIDDEN: {
    key: "CHANGE_IMPACT_POLICY_FORBIDDEN",
    anchor: null,
  },
  CHANGE_IMPACT_POLICY_UNAVAILABLE: {
    key: "CHANGE_IMPACT_POLICY_UNAVAILABLE",
    anchor: null,
  },
  CHANGE_IMPACT_RATE_LIMITED: { key: "CHANGE_IMPACT_RATE_LIMITED", anchor: "run" },
  CHANGE_IMPACT_RUNNING: { key: "CHANGE_IMPACT_RUNNING", anchor: "run" },
  CHANGE_IMPACT_STALE: { key: "CHANGE_IMPACT_STALE", anchor: "run" },
  CHANGE_IMPACT_TIMEOUT: { key: "CHANGE_IMPACT_TIMEOUT", anchor: "run" },
  CHANGE_SET_FROZEN: { key: "CHANGE_SET_FROZEN", anchor: "change-set" },
  CONFLICT: { key: "CONFLICT", anchor: null },
  // A stale `If-Match` is a lost race, not a content conflict: the row changed
  // under the caller. Kept distinct from CONFLICT because the next step
  // differs — reload THIS row rather than reconcile someone else's edit.
  PRECONDITION_FAILED: { key: "PRECONDITION_FAILED", anchor: null },
  PERMISSION_DENIED: { key: "PERMISSION_DENIED", anchor: null },
  NOT_FOUND: { key: "NOT_FOUND", anchor: null },
};

/** HTTP statuses that mean "someone else changed the row". */
const CONFLICT_STATUSES = new Set([409]);

/** HTTP 412 — an `If-Match` precondition failed (a stale row revision). */
const PRECONDITION_FAILED_STATUS = 412;

/**
 * Resolve a caught API error into a translated copy key plus its anchor.
 *
 * Never throws: an unknown shape degrades to `errors.UNKNOWN` with no anchor,
 * so a caller can always render something actionable.
 */
export function resolveImpactErrorCopy(err: unknown): ImpactErrorCopy {
  const meta = getApiErrorMeta(err);
  const code = typeof meta.code === "string" ? meta.code : undefined;

  // Own keys only: a bare `COPY_KEYS[code]` also walks the prototype chain, so
  // a server code like "toString" or "constructor" would resolve to an
  // inherited function instead of a copy (and render `errors.undefined`).
  if (code && Object.prototype.hasOwnProperty.call(COPY_KEYS, code)) return COPY_KEYS[code];

  if (meta.status === PRECONDITION_FAILED_STATUS) {
    return COPY_KEYS.PRECONDITION_FAILED;
  }

  if (meta.status !== undefined && CONFLICT_STATUSES.has(meta.status)) {
    return COPY_KEYS.CONFLICT;
  }

  if (meta.message) {
    return { key: "UNKNOWN", anchor: null, serverMessage: meta.message };
  }

  return { key: "UNKNOWN", anchor: null };
}

/** `data-testid` of the DOM node an anchor points at (null-safe). */
export function impactAnchorTestId(anchor: ImpactErrorAnchor): string | null {
  if (anchor === "findings") return "cr-impact-findings";
  if (anchor === "run") return "cr-impact-run-panel";
  if (anchor === "change-set") return "cr-impact-change-set";
  if (anchor === "addendum") return "change-request-addendum";
  return null;
}
