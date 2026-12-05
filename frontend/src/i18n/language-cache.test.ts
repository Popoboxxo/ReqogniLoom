/**
 * ARCH-L1-001 ReactFrontend — client-side language cache (issue #2229).
 *
 * The initial UI language must come from the cache written by the *last*
 * session, not from `navigator.language`: otherwise every cold start paints
 * the browser locale for 1–3 s before the workspace language arrives.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  LANGUAGE_STORAGE_KEY,
  browserLanguage,
  persistLanguage,
  readCachedLanguage,
  resolveInitialLanguage,
} from "./language-cache";

/** Deterministic in-memory `localStorage` (jsdom may not provide one). */
function installLocalStorageStub(): Map<string, string> {
  const store = new Map<string, string>();
  Object.defineProperty(window, "localStorage", {
    configurable: true,
    value: {
      getItem: (key: string) => store.get(key) ?? null,
      setItem: (key: string, value: string) => void store.set(key, value),
      removeItem: (key: string) => void store.delete(key),
      clear: () => store.clear(),
    },
  });
  return store;
}

describe("language cache — initial-language precedence (#2229)", () => {
  it("starts from the cached language, not from the browser locale", () => {
    // The reported case: English browser locale, German workspace language.
    expect(resolveInitialLanguage("de", "en-US")).toBe("de");
    expect(resolveInitialLanguage("en", "de-DE")).toBe("en");
  });

  it("falls back to the browser locale when nothing is cached", () => {
    expect(resolveInitialLanguage(null, "de-DE")).toBe("de");
    expect(resolveInitialLanguage(null, "de")).toBe("de");
    expect(resolveInitialLanguage(null, "en-GB")).toBe("en");
    expect(resolveInitialLanguage(undefined, "fr-FR")).toBe("en");
    expect(resolveInitialLanguage(null, undefined)).toBe("en");
  });

  it("ignores cached values it does not ship", () => {
    expect(resolveInitialLanguage("fr", "en-US")).toBe("en");
    expect(resolveInitialLanguage("", "de-AT")).toBe("de");
    expect(resolveInitialLanguage("de-DE", "en-US")).toBe("en");
  });

  it("maps any BCP-47 German tag onto 'de' and everything else onto 'en'", () => {
    expect(browserLanguage("de-AT")).toBe("de");
    expect(browserLanguage("DE")).toBe("de");
    expect(browserLanguage("en-US")).toBe("en");
    expect(browserLanguage(null)).toBe("en");
  });
});

describe("language cache — localStorage round-trip (#2229)", () => {
  let store: Map<string, string>;

  beforeEach(() => {
    store = installLocalStorageStub();
  });

  afterEach(() => {
    store.clear();
    vi.restoreAllMocks();
  });

  it("uses the documented reqflow_* key", () => {
    persistLanguage("de");
    expect(LANGUAGE_STORAGE_KEY).toBe("reqflow_language");
    expect(store.get("reqflow_language")).toBe("de");
    expect(readCachedLanguage()).toBe("de");
  });

  it("returns null for an absent or foreign value and never throws", () => {
    expect(readCachedLanguage()).toBeNull();
    store.set(LANGUAGE_STORAGE_KEY, "klingon");
    expect(readCachedLanguage()).toBeNull();
  });

  it("does not persist a language it does not ship", () => {
    persistLanguage("fr");
    expect(store.has(LANGUAGE_STORAGE_KEY)).toBe(false);
  });
});
