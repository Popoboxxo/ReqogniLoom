/**
 * One user-facing error message for every failed request.
 *
 * Before this helper every surface had its own one-liner (`err.message ??
 * String(err)`), so a raw transport failure leaked into alerts as
 * "TypeError: Failed to fetch" or "Load failed", while a 403 looked exactly
 * like a validation error. The helper classifies first, then falls back to the
 * server's structured message, and only then to a localised generic text.
 *
 * It is intentionally side-effect free, translator-injected and **does not
 * import the API client**: component tests routinely `vi.mock` that module with
 * only the functions the component itself used, and a module-level import here
 * would turn those partial doubles into "No export defined" failures. The
 * error shapes are read structurally instead.
 *
 * This module is also the single home of the shape readers below
 * (`readErrorMeta`, `extractApiErrorMessage`, `extractErrorMessage`,
 * `isTransportError`). `api/client.ts` re-exports them for its existing
 * callers, and `components/shared/apiError.ts` delegates its own
 * `extractErrorMessage` here (AUD-047). New UI code must use
 * `toUserErrorMessage`; the string-only helpers remain for non-UI callers
 * (logs, query normalization) and never stringify an object into
 * "[object Object]".
 */
import type { TFunction } from "i18next";

export type UserErrorCode =
  "network" | "timeout" | "rate_limited" | "unauthorized" | "not_found" | "server" | "generic";

/** Raw browser transport strings that must never reach a user-facing alert. */
const TRANSPORT_MESSAGES = new Set([
  "failed to fetch",
  "load failed",
  "networkerror when attempting to fetch resource.",
  "network request failed",
  "the network connection was lost.",
]);

/**
 * Whether *err* is a fetch/transport failure rather than an API rejection.
 *
 * Shared by `toUserErrorMessage` and every legacy caller of
 * `extractErrorMessage`, so the transport set exists exactly once.
 */
export function isTransportError(err: unknown): boolean {
  if (!(err instanceof Error)) return false;
  const message = err.message.trim().toLowerCase();
  if (TRANSPORT_MESSAGES.has(message)) return true;
  // M-1039: a TypeError from buggy code ("Cannot read properties of
  // undefined") is not a network failure; only fetch/network-flavoured
  // TypeError messages count.
  if (err instanceof TypeError) {
    return /\b(fetch|network|load failed|connection)\b/.test(message);
  }
  return false;
}

export interface ErrorDetail {
  field?: string;
  errors?: string[];
}

/** Narrow one raw `details[]` entry to the two string fields the UI reads. */
function toErrorDetail(value: unknown): ErrorDetail | null {
  if (value === null || typeof value !== "object") return null;
  const record = value as { field?: unknown; errors?: unknown };
  return {
    field: typeof record.field === "string" ? record.field : undefined,
    errors: Array.isArray(record.errors)
      ? record.errors.filter((entry): entry is string => typeof entry === "string")
      : [],
  };
}

/** Structured view of a thrown API error, independent of its exact shape. */
export interface ErrorMeta {
  status?: number;
  code?: string;
  message?: string;
  details: ErrorDetail[];
  requestId?: string;
}

/**
 * Read the typed `ApiRequestError` fields (and the legacy plain envelope)
 * structurally, so a mocked client cannot break the helpers downstream.
 *
 * Accepts every shape the transports actually throw: the typed error
 * (`{status, code, details, requestId, message, error}`), the canonical
 * envelope (`{error: {code, message, details}}`), the flat legacy envelope
 * (`{error: "CODE", message}`) and DRF's bare `{detail}` rejection.
 */
export function readErrorMeta(err: unknown): ErrorMeta {
  const candidate = err as
    | {
        status?: unknown;
        code?: unknown;
        message?: unknown;
        detail?: unknown;
        details?: unknown;
        requestId?: unknown;
        error?: unknown;
      }
    | null
    | undefined;
  const body =
    candidate?.error !== null && typeof candidate?.error === "object"
      ? (candidate?.error as {
          status?: unknown;
          code?: unknown;
          message?: unknown;
          details?: unknown;
        })
      : undefined;
  const status =
    typeof candidate?.status === "number"
      ? candidate.status
      : typeof body?.status === "number"
        ? body.status
        : undefined;
  const rawMessage =
    typeof body?.message === "string"
      ? body.message
      : typeof candidate?.message === "string"
        ? candidate.message
        : typeof candidate?.detail === "string"
          ? candidate.detail
          : undefined;
  const rawDetails = Array.isArray(candidate?.details)
    ? candidate.details
    : Array.isArray(body?.details)
      ? body.details
      : [];
  return {
    status,
    code:
      typeof candidate?.code === "string"
        ? candidate.code
        : typeof body?.code === "string"
          ? body.code
          : undefined,
    message: rawMessage,
    requestId: typeof candidate?.requestId === "string" ? candidate.requestId : undefined,
    details: rawDetails
      .map(toErrorDetail)
      .filter((detail): detail is ErrorDetail => detail !== null),
  };
}

/** First field-level message, qualified with the field the server named. */
function firstDetailMessage(details: ErrorDetail[]): string | null {
  const detail = details[0];
  if (!detail) return null;
  const first = detail.errors?.find((value) => value.length > 0);
  if (!first) return null;
  return detail.field ? `${detail.field}: ${first}` : first;
}

/** Classify a thrown value into the five cases the UI actually distinguishes. */
export function classifyUserError(err: unknown): UserErrorCode {
  // The client's timeout error carries this name; checking the name instead of
  // the class keeps the helper working with mocked api/client modules.
  if (err instanceof Error && err.name === "RequestTimeoutError") return "timeout";
  if (isTransportError(err)) return "network";

  const { status } = readErrorMeta(err);
  if (status === 429) return "rate_limited";
  if (status === 401 || status === 403) return "unauthorized";
  if (status === 404) return "not_found";
  if (typeof status === "number" && status >= 500) return "server";
  return "generic";
}

/**
 * Extract a message that is safe to *show a user*, or `null` when the thrown
 * value carries none.
 *
 * Prefers the first field-level detail (`error.details[0].errors[0]` — e.g. the
 * free-text/XSS guard's "contains disallowed content: ..." on `title`,
 * GitHub #340) over the generic top-level `error.message`, because the
 * top-level message of a serializer rejection is only the localised
 * "Validation failed" placeholder (`build_error_response` in
 * `backend/rest_api/serializers.py`).
 *
 * Returning `null` — instead of `String(err)` — is the point: it lets a caller
 * fall back to its own localised copy for a genuinely opaque failure without
 * ever rendering an `[object Object]` dump.
 */
export function extractApiErrorMessage(err: unknown): string | null {
  const { details, message } = readErrorMeta(err);
  const detail = firstDetailMessage(details);
  if (detail) return detail;
  // The message may come from a plain Error (read structurally above), so the
  // transport filter has to run here too: "Failed to fetch" is not a sentence
  // a caller should render.
  if (message && !TRANSPORT_MESSAGES.has(message.trim().toLowerCase())) return message;
  if (err instanceof Error && err.message) {
    return isTransportError(err) ? null : err.message;
  }
  return null;
}

/**
 * Extract a human-readable message from a thrown API error, always as a
 * string. Prefer {@link toUserErrorMessage} in UI code: this helper has no
 * translator and therefore cannot localise its fallback.
 *
 * A transport failure (or an opaque object) yields `""` so the caller's
 * localised fallback wins. It deliberately never returns
 * `String(err)` for an object: that is exactly the "[object Object]" the
 * audit found in alerts (AUD-047).
 */
export function extractErrorMessage(err: unknown): string {
  const message = extractApiErrorMessage(err);
  if (message !== null) return message;
  if (isTransportError(err)) return "";
  if (typeof err === "string") return err;
  if (typeof err === "number" || typeof err === "boolean" || typeof err === "bigint") {
    return String(err);
  }
  return "";
}

const KEY_BY_CODE: Record<UserErrorCode, string> = {
  network: "errors.network",
  timeout: "errors.timeout",
  rate_limited: "errors.rate_limited",
  unauthorized: "errors.unauthorized",
  not_found: "errors.not_found",
  server: "errors.server",
  generic: "errors.generic",
};

/**
 * Return the message to render for *err*.
 *
 * ``context`` is an optional already-localised prefix (e.g. "Speichern
 * fehlgeschlagen.") kept for callers whose existing UX names the operation;
 * the classified cause follows it.
 */
export function toUserErrorMessage(err: unknown, t: TFunction, context?: string): string {
  const code = classifyUserError(err);
  const meta = readErrorMeta(err);
  // A partial test double may return `undefined` for an unknown key; fall back
  // to the key itself so the helper always yields a string, never "undefined".
  const translated = t(KEY_BY_CODE[code]);
  const classified =
    typeof translated === "string" && translated.length > 0 ? translated : KEY_BY_CODE[code];
  const detail = firstDetailMessage(meta.details) ?? meta.message ?? null;

  // A server-provided message is more useful than the generic bucket only when
  // it is not one of the raw transport strings the classifier already caught.
  const usableDetail =
    detail && !TRANSPORT_MESSAGES.has(detail.trim().toLowerCase()) ? detail : null;

  const message =
    (code === "generic" || code === "unauthorized") && usableDetail ? usableDetail : classified;

  return context ? `${context} ${message}` : message;
}
