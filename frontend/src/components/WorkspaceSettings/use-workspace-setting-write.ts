/**
 * useWorkspaceSettingWrite — the one write path of the WorkspaceSettings page
 * (frontend code-health plan §2 A4a, 2026-12-07).
 *
 * HONEST SCOPE — derived from the real call sites, not from the plan's wording
 * -------------------------------------------------------------------------
 * `WorkspaceSettings.tsx` carried the same "reset status → write → reload the
 * workspace → mark saved / show the mapped error" sequence seven times:
 *
 *   - 3 × `try/await` over `workspacesApi.setPreset` / `.update` (preset,
 *     terminology profile, interface language),
 *   - 1 × `try/await` around the rename (the only one that also toggles
 *     `isSaving`),
 *   - 3 × a `promise.then(…).then(…).catch(…)` chain (the two Ziele toggles and
 *     the default trace-link type).
 *
 * The two syntaxes are unified here, and that is provable rather than assumed:
 * both variants (a) reset `saveError`/`savedOk` synchronously before the
 * request, (b) await the reload inside the same failure scope (the `try` block
 * contains the `await`, the chain returns the reload promise into `.then`), and
 * (c) map the rejection identically — `err?.error?.message ?? String(err)`.
 * The only difference is that a request which throws *synchronously* (not a
 * rejected promise) escaped the `then` chain and is caught here; every
 * `workspacesApi.*` method returns a promise, so that branch is unreachable.
 *
 * What stays at the call site, deliberately
 * -----------------------------------------
 *   - the no-op guard (`preset === activeWorkspace.preset`, `name.trim() ===
 *     activeWorkspace.name`, …) — it is per-field, not part of the write,
 *   - the `#1732` validation (`useRequiredValidation`) — it must run and focus
 *     the field BEFORE `run()` is called, which is why `run` takes a request
 *     callback instead of a patch,
 *   - `i18n.changeLanguage` + `document.documentElement.lang` — they run before
 *     the no-op guard, i.e. even for a language the workspace already has, and
 *     must therefore not move into the hook.
 *
 * Prop-surface deviations from the plan's proposed list
 * -----------------------------------------------------
 *   - `run` takes an optional second argument `{ trackSaving }`. Only the rename
 *     field renders the busy state (`disabled={isSaving}` + the "…" label); if
 *     `run` toggled `isSaving` for every caller, saving the preset would disable
 *     the rename button — a behaviour change, not an extraction.
 *   - the plan's `resetStatus()` is `resetSaved()`. The only caller resets the
 *     success banner when the user starts editing again; clearing `saveError`
 *     there too would make a failed rename's error disappear on the first
 *     keystroke, which the page does not do today.
 *
 * Not a consumer (deliberate): the child sections (`MemorySettingsSection`,
 * `ContextGraphSettingsSection`, `LlmSettingsSection`, `GlossaryReferenceSection`,
 * `WorkspaceBannerSection`) repeat a similar `savedOk` pattern with their own
 * fields, own CSS modules and own save buttons. Folding them in would mean
 * passing a reload callback into every section for no line win — they are not
 * this page's write path (plan §3: only the 7 page-level writes).
 */

import { useCallback, useMemo, useRef, useState } from "react";

export interface WorkspaceSettingWriteOptions {
  /**
   * Also toggle `isSaving` around the request. Only the rename field renders a
   * busy state; see the header comment.
   */
  trackSaving?: boolean;
}

export interface WorkspaceSettingWrite {
  isSaving: boolean;
  saveError: string | null;
  savedOk: boolean;
  /** Executes one write, reloads the workspace and derives the status flags. */
  run: (
    request: () => Promise<unknown>,
    options?: WorkspaceSettingWriteOptions
  ) => Promise<boolean>;
  /** Drops the "saved" banner — called when the user edits again. */
  resetSaved: () => void;
}

/** `err?.error?.message ?? String(err)` — the page's one error mapping. */
function toErrorMessage(err: unknown): string {
  return (
    (err as { error?: { message?: string } } | null | undefined)?.error?.message ?? String(err)
  );
}

export function useWorkspaceSettingWrite(
  workspaceId: string | undefined,
  reloadWorkspaces: (id: string) => Promise<void>
): WorkspaceSettingWrite {
  const [isSaving, setIsSaving] = useState(false);
  const [saveError, setSaveError] = useState<string | null>(null);
  const [savedOk, setSavedOk] = useState(false);
  // M-317: guard against overlapping writes racing on the status flags.
  const inFlightRef = useRef(false);

  const resetSaved = useCallback((): void => {
    setSavedOk(false);
  }, []);

  const run = useCallback(
    async (
      request: () => Promise<unknown>,
      options?: WorkspaceSettingWriteOptions
    ): Promise<boolean> => {
      // The page only renders these handlers with an active workspace; the
      // guard keeps the hook total instead of crashing on a phantom id.
      if (!workspaceId || inFlightRef.current) return false;
      inFlightRef.current = true;
      setSaveError(null);
      setSavedOk(false);
      if (options?.trackSaving) setIsSaving(true);
      try {
        await request();
        await reloadWorkspaces(workspaceId);
        setSavedOk(true);
        return true;
      } catch (err: unknown) {
        setSaveError(toErrorMessage(err));
        return false;
      } finally {
        inFlightRef.current = false;
        if (options?.trackSaving) setIsSaving(false);
      }
    },
    [workspaceId, reloadWorkspaces]
  );

  return useMemo(
    () => ({ isSaving, saveError, savedOk, run, resetSaved }),
    [isSaving, saveError, savedOk, run, resetSaved]
  );
}
