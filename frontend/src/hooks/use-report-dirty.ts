/**
 * Issue #2234 — report a section's staged-edit state to its host page.
 *
 * The settings pages mix autosaving controls with explicit "Save" buttons.
 * Only the sections that keep a local draft until Save is clicked are a
 * silent-loss risk; they report that state through this hook so the host can
 * run one unsaved-changes guard over its tabs and route exits.
 *
 * The callback is kept in a ref so an inline arrow function from the host
 * (which changes identity on every render) cannot re-fire the effect and
 * cause a render loop. The external callback therefore only runs when the
 * *value* changes.
 */

import { useEffect, useRef } from "react";

export function useReportDirty(dirty: boolean, onChange?: (dirty: boolean) => void): void {
  const callbackRef = useRef(onChange);
  callbackRef.current = onChange;

  useEffect(() => {
    callbackRef.current?.(dirty);
  }, [dirty]);

  // M-161: a section that unmounts while dirty must clear the host's flag,
  // otherwise the unsaved-changes guard stays armed for a section that is gone.
  useEffect(() => {
    return () => {
      callbackRef.current?.(false);
    };
  }, []);
}
