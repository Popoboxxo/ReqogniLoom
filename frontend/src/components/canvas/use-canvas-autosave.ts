/**
 * ARCH-L1-001 ReactFrontend — CanvasEditor auto-save lifecycle (IF-L1-058).
 *
 * leaf_id: COMP-RF-005 (CanvasEditor)
 * req_id:  IF-L1-058, REQ-L1-029, REQ-L2-CV-005, REQ-050 (state-hook extraction)
 *
 * Extracted verbatim from CanvasEditor: the dirty flag, `performAutoSave`, the
 * 2s "saved -> idle" status timer (FE-04), the 5s interval and the
 * `beforeunload` guard (FE-05). The editor keeps the canvas and the history;
 * this hook owns the persistence state machine.
 */

import { useCallback, useEffect, useRef, useState, type RefObject } from "react";
import type { QueryClient } from "@tanstack/react-query";
import { diagramsApi } from "../../api/diagrams";
import { diagramKeys } from "../DiagramView/useDiagramData";
import type { CanvasStroke, CanvasStrokeData, FabricCanvasJson } from "../../types";
import { extractStrokeData } from "./canvas-geometry";

/** 5s autosave cadence; the manual save button shares the same code path. */
export const AUTO_SAVE_INTERVAL_MS = 5000;
/** How long "saved" stays visible before the status falls back to idle. */
const SAVED_STATUS_RESET_MS = 2000;

export type CanvasSaveStatus = "idle" | "saving" | "saved" | "error";

/** Minimal canvas surface persistence needs. */
export interface CanvasAutosaveHost {
  toJSON: (propertiesToInclude?: string[]) => unknown;
}

export interface UseCanvasAutosaveOptions<C extends CanvasAutosaveHost> {
  /** Live Fabric canvas ref (stable object; the instance is read per save). */
  canvasRef: RefObject<C | null>;
  diagramId: string;
  onAutoSave?: (strokes: CanvasStroke[]) => void;
  queryClient: QueryClient;
  /** When false the 5s interval is not scheduled (canvas not initialised yet). */
  enabled: boolean;
}

export interface CanvasAutosave {
  isDirty: boolean;
  /** Stable callback marking the document dirty (used by canvas handlers). */
  markDirty: () => void;
  saveStatus: CanvasSaveStatus;
  performAutoSave: () => Promise<void>;
}

export function useCanvasAutosave<C extends CanvasAutosaveHost>({
  canvasRef,
  diagramId,
  onAutoSave,
  queryClient,
  enabled,
}: UseCanvasAutosaveOptions<C>): CanvasAutosave {
  const [isDirty, setIsDirty] = useState(false);
  const [saveStatus, setSaveStatus] = useState<CanvasSaveStatus>("idle");
  // FE-04: the 2s "saved -> idle" reset must be tracked so unmount clears it.
  const saveStatusTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  // FE-05 (audit 2026-12-04): a save that takes longer than the 5s autosave
  // interval must not start a second POST with the same (or an older) snapshot.
  const savingRef = useRef(false);
  // H-123: monotonic edit counter. A save only clears the dirty flag when no
  // edit happened while its request was in flight (the saved snapshot is then
  // still the newest state).
  const editGenerationRef = useRef(0);

  // Stable: captured by the once-bound Fabric handlers at canvas init.
  const markDirty = useCallback((): void => {
    editGenerationRef.current += 1;
    setIsDirty(true);
  }, []);

  // FE-04: clear the pending save-status reset on unmount so the timer can
  // never fire against an unmounted editor.
  useEffect(() => {
    return () => {
      if (saveStatusTimerRef.current) clearTimeout(saveStatusTimerRef.current);
      saveStatusTimerRef.current = null;
    };
  }, []);

  const performAutoSave = useCallback(async (): Promise<void> => {
    const canvas = canvasRef.current;
    if (!canvas || !isDirty || savingRef.current) return;

    savingRef.current = true;
    setSaveStatus("saving");
    try {
      const strokeData = extractStrokeData(canvas);
      // REQ-L2-CV-005: primary persistence is the full Fabric serialization.
      // The ["data"] allowlist keeps custom connector anchor metadata. The
      // legacy `strokes` array is still sent for backward compatibility.
      const canvasJson = canvas.toJSON(["data"]) as FabricCanvasJson;

      // H-123: remember which edit this request persists.
      const generationAtStart = editGenerationRef.current;

      await diagramsApi.saveCanvasStrokes(diagramId, {
        strokes: strokeData.strokes,
        width: strokeData.width,
        height: strokeData.height,
        canvas_json: canvasJson,
      } as CanvasStrokeData);

      // H-123: an edit made while the request was in flight is NOT part of the
      // saved snapshot. Clearing dirty here would silently mark it as saved;
      // only clear when the canvas did not change since the request started.
      if (editGenerationRef.current === generationAtStart) {
        setIsDirty(false);
        setSaveStatus("saved");

        // FE-04: track the reset timer and never stack a second one.
        if (saveStatusTimerRef.current) clearTimeout(saveStatusTimerRef.current);
        saveStatusTimerRef.current = setTimeout(() => {
          saveStatusTimerRef.current = null;
          setSaveStatus("idle");
        }, SAVED_STATUS_RESET_MS);
      } else {
        // Still dirty: fall back to idle so the status bar shows the pending
        // changes and the next interval/manual save picks them up.
        setSaveStatus("idle");
      }
      onAutoSave?.(strokeData.strokes);

      // REQ-L1-029 / B-DIAG-001: this save goes straight through
      // diagramsApi, bypassing useDiagramDetail's mutation and the
      // invalidation it normally triggers. Without this, the detail pane's
      // react-query cache (30s staleTime) keeps serving the pre-save
      // version — the backend has already created the new immutable
      // version, the UI just never asks for it again within that window.
      void queryClient.invalidateQueries({
        queryKey: diagramKeys.detail(diagramId),
      });
    } catch (err) {
      console.error("Canvas auto-save failed", err);
      setSaveStatus("error");
    } finally {
      savingRef.current = false;
    }
  }, [canvasRef, diagramId, isDirty, onAutoSave, queryClient]);

  // Auto-save interval.
  useEffect(() => {
    if (!enabled) return;
    const timerId = setInterval(() => {
      void performAutoSave();
    }, AUTO_SAVE_INTERVAL_MS);
    return () => clearInterval(timerId);
  }, [enabled, performAutoSave]);

  // FE-05: the 5s autosave window leaves unsaved strokes at risk on a reload
  // or tab close. Register the standard guard only while the canvas is dirty,
  // mirroring PermissionMatrixEditor / useGraphAutosave.
  useEffect(() => {
    if (!isDirty) return undefined;

    function handleBeforeUnload(event: BeforeUnloadEvent): void {
      event.preventDefault();
      event.returnValue = "";
    }

    window.addEventListener("beforeunload", handleBeforeUnload);
    return () => window.removeEventListener("beforeunload", handleBeforeUnload);
  }, [isDirty]);

  return { isDirty, markDirty, saveStatus, performAutoSave };
}
