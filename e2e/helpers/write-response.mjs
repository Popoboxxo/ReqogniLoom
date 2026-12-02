/**
 * Fail loudly on a rejected write (#2169).
 *
 * Playwright's APIRequestContext does NOT throw on a non-2xx answer, and the
 * browser does not either: a 429/400/500 simply leaves the old state in place.
 * The result is a *silent* loss — the fixture was never created, the cleanup
 * never ran, the description/category was never saved — and the failure only
 * shows up later as a confusing assertion ("expected 2 rows, got 1") or, worse,
 * as state pollution for the next run.
 *
 * This module is intentionally plain ESM (no TypeScript, no Playwright import)
 * so it can be unit-tested with `node --test` without a browser stack:
 *
 *     node --test e2e/helpers/write-response.test.mjs
 *
 * Both response shapes are structurally accepted:
 *   * `APIResponse` (from `request.post(...)` etc.) — has `ok()`, `status()`,
 *     `url()`, `text()`;
 *   * `Response` (from `page.waitForResponse(...)`) — same four methods.
 */

/** Longest response-body excerpt embedded in the thrown message. */
export const MAX_BODY_EXCERPT = 300;

/**
 * @typedef {object} WritableResponse
 * @property {() => boolean} ok
 * @property {() => number} status
 * @property {() => string} url
 * @property {() => Promise<string>} text
 */

/**
 * Throw unless *response* is 2xx, naming the method, URL, status and a short
 * body excerpt so the failure says everything needed without a re-run.
 *
 * @param {WritableResponse} response
 * @param {string} method HTTP method of the write ("PATCH", "DELETE", ...).
 * @param {string} [label] Optional call-site label (e.g. the helper name).
 * @returns {Promise<void>}
 */
export async function assertWriteOk(response, method, label) {
  if (response.ok()) return;

  const body = await response
    .text()
    .catch(() => '(unreadable body)');
  const excerpt = String(body ?? '')
    .replace(/\s+/g, ' ')
    .trim()
    .slice(0, MAX_BODY_EXCERPT);

  const prefix = label ? `${label}: ` : '';
  throw new Error(
    `${prefix}${method} ${response.url()} -> HTTP ${response.status()}` +
      (excerpt ? `: ${excerpt}` : '')
  );
}
