/**
 * ARCH-L1-001 ReactFrontend — workspace language ownership (issue #2229).
 *
 * The workspace language stays authoritative, but it must only be *applied*
 * when it actually differs from the language seeded at boot (which now comes
 * from the client-side cache, see `i18n/language-cache.ts`). The equal case is
 * the common one: a redundant `changeLanguage` there would re-render every
 * translated component for nothing.
 */
import { act, render, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import i18next from "i18next";
// Initialises the shared singleton (`i18next.isInitialized` is a guard in the
// hook) and registers the cache persistence listener.
import "../i18n/index";
import { LANGUAGE_STORAGE_KEY } from "../i18n/language-cache";
import type { Workspace } from "../types";
import { useWorkspaceLanguage } from "./useWorkspaceLanguage";

/** Reference sentinel for "no real workspace loaded yet" (DEFAULT_WORKSPACE). */
const DEFAULT_WORKSPACE = {
  id: "00000000-0000-0000-0000-000000000000",
  name: "default",
  language: "en",
} as Workspace;

function workspaceWith(language: string): Workspace {
  return { id: "ws-1", name: "Test Workspace", language } as Workspace;
}

function Harness({
  isWorkspaceReady,
  workspace,
}: {
  isWorkspaceReady: boolean;
  workspace: Workspace;
}): null {
  useWorkspaceLanguage({
    isWorkspaceReady,
    activeWorkspace: workspace,
    defaultWorkspace: DEFAULT_WORKSPACE,
  });
  return null;
}

/** Flush the effect + any microtasks the hook schedules. */
async function flush(): Promise<void> {
  await act(async () => {
    await Promise.resolve();
  });
}

describe("useWorkspaceLanguage — server authority without redundant switches (#2229)", () => {
  let store: Map<string, string>;

  beforeEach(() => {
    store = new Map<string, string>();
    Object.defineProperty(window, "localStorage", {
      configurable: true,
      value: {
        getItem: (key: string) => store.get(key) ?? null,
        setItem: (key: string, value: string) => void store.set(key, value),
        removeItem: (key: string) => void store.delete(key),
        clear: () => void store.clear(),
      },
    });
  });

  afterEach(async () => {
    vi.restoreAllMocks();
    await i18next.changeLanguage("en");
    document.documentElement.lang = "en";
  });

  it("does not call changeLanguage when the workspace language already matches", async () => {
    await i18next.changeLanguage("de");
    const changeLanguage = vi.spyOn(i18next, "changeLanguage");

    render(<Harness isWorkspaceReady workspace={workspaceWith("de")} />);
    await flush();

    expect(changeLanguage).not.toHaveBeenCalled();
    expect(i18next.language).toBe("de");
  });

  it("applies the workspace language when it differs, and caches it", async () => {
    await i18next.changeLanguage("en");
    const changeLanguage = vi.spyOn(i18next, "changeLanguage");

    render(<Harness isWorkspaceReady workspace={workspaceWith("de")} />);

    await waitFor(() => {
      expect(i18next.language).toBe("de");
    });

    expect(changeLanguage).toHaveBeenCalledTimes(1);
    expect(changeLanguage).toHaveBeenCalledWith("de");
    // #2229: the applied value survives the next cold start.
    expect(store.get(LANGUAGE_STORAGE_KEY)).toBe("de");
    // WCAG 3.1.1: the document language follows the rendered language.
    expect(document.documentElement.lang).toBe("de");
  });

  it("does nothing while the workspace bootstrap has not resolved yet", async () => {
    await i18next.changeLanguage("en");
    const changeLanguage = vi.spyOn(i18next, "changeLanguage");

    render(<Harness isWorkspaceReady={false} workspace={workspaceWith("de")} />);
    await flush();

    expect(changeLanguage).not.toHaveBeenCalled();
    expect(i18next.language).toBe("en");
  });

  it("does nothing while the DEFAULT_WORKSPACE placeholder is active", async () => {
    await i18next.changeLanguage("en");
    const changeLanguage = vi.spyOn(i18next, "changeLanguage");

    render(<Harness isWorkspaceReady workspace={DEFAULT_WORKSPACE} />);
    await flush();

    expect(changeLanguage).not.toHaveBeenCalled();
  });
});
