/**
 * ARCH-L1-001 ReactFrontend — cache-first i18n bootstrap (issue #2229).
 *
 * Boots the real `i18n/index` module against a seeded cache to prove the
 * initial language (and `document.documentElement.lang`, WCAG 3.1.1) is the
 * previous session's language even when the browser locale is English.
 *
 * Kept in its own file: `vi.resetModules()` + a fresh `import()` is the only
 * way to observe module-init behaviour, and it must not disturb the shared
 * singleton other tests import.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { LANGUAGE_STORAGE_KEY } from "./language-cache";

function installLocalStorageStub(): Map<string, string> {
  const store = new Map<string, string>();
  Object.defineProperty(window, "localStorage", {
    configurable: true,
    value: {
      getItem: (key: string) => store.get(key) ?? null,
      setItem: (key: string, value: string) => void store.set(key, value),
      removeItem: (key: string) => void store.delete(key),
      clear: () => void store.clear(),
    },
  });
  return store;
}

describe("i18n bootstrap — cache first (#2229)", () => {
  let store: Map<string, string>;

  beforeEach(() => {
    store = installLocalStorageStub();
    // jsdom's default locale is "en-US"; make it explicit.
    Object.defineProperty(window.navigator, "language", {
      configurable: true,
      value: "en-US",
    });
  });

  afterEach(() => {
    store.clear();
    document.documentElement.lang = "en";
    vi.resetModules();
  });

  it("boots into the cached language instead of the English browser locale", async () => {
    store.set(LANGUAGE_STORAGE_KEY, "de");
    vi.resetModules();

    const { i18n } = await import("./index");

    expect(i18n.language).toBe("de");
    expect(document.documentElement.lang).toBe("de");
  });

  it("falls back to the browser locale on a first visit (no cache yet)", async () => {
    vi.resetModules();

    const { i18n } = await import("./index");

    expect(i18n.language).toBe("en");
    expect(document.documentElement.lang).toBe("en");
  });

  it("persists the effective language so the next cold start can seed from it", async () => {
    vi.resetModules();

    const { i18n } = await import("./index");
    await i18n.changeLanguage("de");

    expect(store.get(LANGUAGE_STORAGE_KEY)).toBe("de");
    expect(document.documentElement.lang).toBe("de");
  });
});
