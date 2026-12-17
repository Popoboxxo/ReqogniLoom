/**
 * REQ-219 (#2214) — resolve the active view mode for one artifact page.
 *
 * Resolution order (first valid wins):
 *   1. `?view=<id>` deep link (REQ-VM-06),
 *   2. the user preference (`ui.view_mode.by_item_type`, REQ-VM-07),
 *   3. the device-local cache (first paint),
 *   4. the page's default (`explorer`).
 *
 * Unknown / removed / unavailable IDs degrade to the default without an error
 * state (REQ-VM-09) — a stale bookmark must never render a blank page.
 *
 * On selection the hook writes all three surfaces: the URL via
 * `history.replaceState` semantics (`setSearchParams(..., { replace: true })`,
 * so switching modes adds no history entry), the local cache synchronously and
 * the server preference (merged, not replaced).
 */

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useSearchParams } from "react-router-dom";

import type { AttributeItemType } from "../../api/attribute-definitions";
import { preferenceValuesApi } from "../../api/preference-values";
import { PREFERENCE_KEYS } from "../../constants/preferenceKeys";
import { usePatchPreferenceLevel, usePreferenceValue } from "../../queries/preferences";
import { DEFAULT_VIEW_MODE_ID, getAvailableViewModes, resolveViewMode } from "./registry";
import {
  VIEW_MODE_QUERY_PARAM,
  readAssignedViewMode,
  readCachedViewMode,
  withViewModeAssignment,
  writeCachedViewMode,
} from "./storage";
import type { ViewModeDescriptor } from "./types";

/** Stable fallback so `usePreferenceValue` does not change identity each render. */
const EMPTY_ASSIGNMENTS: string[] = [];

export interface UseViewModeOptions {
  itemType: AttributeItemType;
  workspaceId?: string;
  /** Modes declared for this page (from the registry). Keep the array stable. */
  modes: readonly ViewModeDescriptor[];
  defaultModeId?: string;
}

export interface ViewModeSelection {
  /** The descriptor that layouts and the switch render. Never undefined. */
  activeMode: ViewModeDescriptor;
  activeModeId: string;
  /** Modes the switch offers (`implemented` and available in this context). */
  availableModes: ViewModeDescriptor[];
  /** Switch to a mode by ID; unknown/unavailable IDs are ignored. */
  selectMode(id: string): void;
}

export function useViewMode({
  itemType,
  workspaceId,
  modes,
  defaultModeId = DEFAULT_VIEW_MODE_ID,
}: UseViewModeOptions): ViewModeSelection {
  const [searchParams, setSearchParams] = useSearchParams();
  const urlModeId = searchParams.get(VIEW_MODE_QUERY_PARAM);

  // The Q1 preference is the per-user authority; `usePreferenceValue` falls
  // back to the registry default until the (workspace-scoped) read answers.
  const storedAssignments = usePreferenceValue<unknown>(
    PREFERENCE_KEYS.viewModeByItemType,
    EMPTY_ASSIGNMENTS
  );

  const context = useMemo(() => ({ itemType, workspaceId }), [itemType, workspaceId]);
  const availableModes = useMemo(() => getAvailableViewModes(modes, context), [modes, context]);

  const [modeId, setModeId] = useState<string>(() => {
    const candidates = [
      urlModeId,
      readAssignedViewMode(storedAssignments, itemType, workspaceId),
      readCachedViewMode(itemType),
    ];
    for (const candidate of candidates) {
      if (!candidate) continue;
      // Only adopt a value that resolves to itself; an unknown ID falls
      // through to the next source instead of being stored as-is.
      if (resolveViewMode(candidate, availableModes, defaultModeId).id === candidate) {
        return candidate;
      }
    }
    return resolveViewMode(null, availableModes, defaultModeId).id;
  });

  // The user has switched on this page: later async sources must not override
  // an explicit choice (the URL is authoritative from then on anyway).
  const touchedRef = useRef(false);

  // Server value arriving after first paint (cache miss / fresh device).
  useEffect(() => {
    if (touchedRef.current) return;
    if (urlModeId && availableModes.some((mode) => mode.id === urlModeId)) return;
    const serverMode = readAssignedViewMode(storedAssignments, itemType, workspaceId);
    if (!serverMode) return;
    if (!availableModes.some((mode) => mode.id === serverMode)) return;
    setModeId(serverMode);
    writeCachedViewMode(itemType, serverMode);
  }, [storedAssignments, urlModeId, itemType, workspaceId, availableModes]);

  // A deep link that changes after mount (in-app navigation, back/forward).
  const previousUrlModeId = useRef(urlModeId);
  useEffect(() => {
    if (urlModeId === previousUrlModeId.current) return;
    previousUrlModeId.current = urlModeId;
    if (!urlModeId) return;
    if (!availableModes.some((mode) => mode.id === urlModeId)) return;
    touchedRef.current = true;
    setModeId(urlModeId);
    writeCachedViewMode(itemType, urlModeId);
  }, [urlModeId, availableModes, itemType]);

  const { mutate: patchPreferences } = usePatchPreferenceLevel("user");

  const selectMode = useCallback(
    (nextId: string): void => {
      // Unknown or unavailable IDs are not a switch — the current mode stays.
      if (resolveViewMode(nextId, availableModes, defaultModeId).id !== nextId) {
        return;
      }
      touchedRef.current = true;
      setModeId(nextId);
      writeCachedViewMode(itemType, nextId);
      // `replace`, not `push`: switching a view is not a navigation step.
      setSearchParams(
        (previous) => {
          const next = new URLSearchParams(previous);
          next.set(VIEW_MODE_QUERY_PARAM, nextId);
          return next;
        },
        { replace: true }
      );
      // Merge into the stored assignments so other pages' modes survive.
      // The PATCH replaces the whole assignment list, so the merge base must
      // be the freshest server state read at write time: the snapshot this
      // render closed over can be empty (the preference read has not
      // answered yet) or stale (another page or tab wrote in between), and
      // merging into either one deletes the other item types' modes (H-37).
      void preferenceValuesApi
        .getLevel("user")
        .then((level) =>
          patchPreferences({
            [PREFERENCE_KEYS.viewModeByItemType]: withViewModeAssignment(
              level.values[PREFERENCE_KEYS.viewModeByItemType],
              itemType,
              workspaceId,
              nextId
            ),
          })
        )
        .catch(() => {
          // Without the read there is no safe merge base: leaving the stored
          // list untouched beats overwriting it with a possibly partial one.
          // The URL and the local cache still carry this choice on this device.
        });
    },
    [availableModes, defaultModeId, itemType, workspaceId, setSearchParams, patchPreferences]
  );

  const activeMode = resolveViewMode(modeId, availableModes, defaultModeId);

  return {
    activeMode,
    activeModeId: activeMode.id,
    availableModes,
    selectMode,
  };
}
