/**
 * Edge error policy for the API proxy (issue #2343, Slice A).
 *
 * A backend that is dead or restarting answers nginx with a 502 and nginx's
 * own HTML error page, which the SPA cannot parse. The shipped policy is:
 * replace only the nginx-generated 502 in `/api/` with the canonical JSON
 * envelope; 503/504 are real backend answers whose domain code
 * (DB_UNAVAILABLE, SERVICE_UNAVAILABLE, LLM_UNAVAILABLE, LLM_TIMEOUT,
 * GATEWAY_TIMEOUT) must survive the edge unchanged.
 *
 * These tests read the shipped `nginx.conf`, so a future "helpful" catch-all
 * `error_page 502 503 504 = ...` is caught here instead of in production.
 */
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { describe, expect, it } from "vitest";

const ROOT = join(__dirname, "..", "..");
const NGINX_CONF = readFileSync(join(ROOT, "nginx.conf"), "utf-8");

/**
 * Return the body of the first `{ ... }` block whose header line matches
 * `opener`. Brace counting is quote-aware: the JSON envelope inside a single
 * quoted `return` argument contains braces of its own.
 */
function blockBody(source: string, opener: RegExp): string {
  const match = opener.exec(source);
  if (!match) throw new Error(`nginx.conf: no block matching ${opener}`);
  const start = source.indexOf("{", match.index);
  if (start === -1) throw new Error(`nginx.conf: no opening brace for ${opener}`);

  let depth = 0;
  let quote: string | null = null;
  for (let index = start; index < source.length; index += 1) {
    const char = source[index];
    if (quote) {
      if (char === quote) quote = null;
      continue;
    }
    if (char === "#") {
      // Comments may contain apostrophes ("nginx's $host") and braces; they
      // are never structural.
      const endOfLine = source.indexOf("\n", index);
      index = endOfLine === -1 ? source.length : endOfLine;
    } else if (char === '"' || char === "'") {
      quote = char;
    } else if (char === "{") {
      depth += 1;
    } else if (char === "}") {
      depth -= 1;
      if (depth === 0) return source.slice(start + 1, index);
    }
  }
  throw new Error(`nginx.conf: unbalanced block ${opener}`);
}

/** Drop `#` comment tails so prose about a directive is not read as one. */
function stripComments(source: string): string {
  return source
    .split("\n")
    .map((line) => {
      const hash = line.indexOf("#");
      return hash === -1 ? line : line.slice(0, hash);
    })
    .join("\n");
}

const API_LOCATION = blockBody(NGINX_CONF, /location\s+\/api\/\s*\{/);
const BAD_GATEWAY_LOCATION = blockBody(NGINX_CONF, /location\s+@api_bad_gateway\s*\{/);

describe("nginx API edge error policy", () => {
  it("intercepts the nginx-generated 502 in /api/", () => {
    expect(API_LOCATION).toMatch(/error_page\s+502\s*=\s*@api_bad_gateway;/);
    // A backend-answered 502 (e.g. LLM_OUTPUT_INVALID) must keep its domain
    // code, so upstream responses are not intercepted (the word may still
    // appear in a comment).
    expect(API_LOCATION).not.toMatch(/^\s*proxy_intercept_errors\b/m);
  });

  it("never intercepts 503/504, so domain envelopes survive the edge", () => {
    const intercepted = [...stripComments(NGINX_CONF).matchAll(/error_page\s+(\d{3})/g)].map(
      (match) => match[1]
    );
    expect(intercepted).toEqual(["502"]);
  });

  it("answers the intercepted 502 with the canonical JSON envelope", () => {
    // add_header in this location drops every inherited header, so the
    // security snippet has to be re-included (same rule as every other
    // location that adds a header).
    expect(BAD_GATEWAY_LOCATION).toContain("include /etc/nginx/snippets/security-headers.conf;");
    expect(BAD_GATEWAY_LOCATION).toMatch(/default_type\s+application\/json;/);
    expect(BAD_GATEWAY_LOCATION).toMatch(/add_header\s+Retry-After\s+5\s+always;/);

    const returned = /return\s+503\s+'([^']+)'/.exec(BAD_GATEWAY_LOCATION)?.[1];
    expect(returned).toBeDefined();
    expect(returned).toContain("$request_id");

    const envelope = JSON.parse(returned!.replace("$request_id", "req-123"));
    expect(envelope.error.code).toBe("SERVICE_UNAVAILABLE");
    expect(envelope.error.message).toEqual(expect.any(String));
    expect(envelope.error.details).toEqual([]);
    expect(envelope.error.request_id).toBe("req-123");
  });

  it("defines the fallback exactly once and references it exactly once", () => {
    expect(NGINX_CONF.match(/@api_bad_gateway\s*\{/g)).toHaveLength(1);
    expect(NGINX_CONF.match(/@api_bad_gateway;/g)).toHaveLength(1);
    // The named location is a server-level sibling of /api/, not nested in it.
    expect(API_LOCATION).not.toContain("@api_bad_gateway {");
  });
});
