/**
 * ARCH-L1-001 ReactFrontend — CanvasEditor object deletion (REQ-L2-CV-001..004).
 *
 * leaf_id: COMP-RF-005 (CanvasEditor)
 * req_id:  REQ-L2-CV-001, REQ-L2-CV-004, REQ-L2-DS-006,
 *          REQ-050 (Container/Presenter decomposition — pure-helper extraction)
 *
 * Extracted verbatim from CanvasEditor's former `deleteActiveObjects`. Deleting
 * a shape must not leave dangling connectors: every fabric.Line whose
 * `data.fromId`/`data.toId` references a removed shape is removed too, along
 * with the arrowhead Triangle carrying the matching `data.connectorId` and any
 * label with a matching `data.labelFor`.
 *
 * No React state: the stack snapshot is supplied by `pushUndo`, and the dirty
 * flag is the caller's business via the boolean return value.
 */

/** Minimal shape of a Fabric object this cascade inspects. */
export interface CanvasObjectLike {
  data?: CanvasObjectData;
}

interface CanvasObjectData {
  type?: string;
  id?: string;
  fromId?: string;
  toId?: string;
  connectorId?: string;
  labelFor?: string;
}

/** Minimal canvas surface the cascade needs. */
export interface CanvasDeleteHost {
  getActiveObjects?: () => CanvasObjectLike[];
  getObjects: () => CanvasObjectLike[];
  remove: (object: CanvasObjectLike) => unknown;
  discardActiveObject: () => void;
  renderAll: () => unknown;
}

/**
 * Remove the current selection and any connectors/arrowheads/labels anchored
 * to it.
 *
 * Returns `true` when something was removed — the caller marks the document
 * dirty then (`setIsDirty(true)` used to run inside the cascade; moving it
 * after the single `renderAll()` is a no-op for React batching and keeps this
 * helper free of component state). Returns `false` for an empty selection.
 */
export function deleteCanvasObjects<C extends CanvasDeleteHost>(
  canvas: C,
  pushUndo: (canvas: C) => void
): boolean {
  const active = canvas.getActiveObjects?.() ?? [];
  if (active.length === 0) return false;

  const toRemove = new Set<CanvasObjectLike>(active);
  const removedShapeIds = new Set<string>(
    active.map((o) => o.data?.id).filter((id: string | undefined): id is string => Boolean(id))
  );

  // Cascade: connectors referencing a removed shape (or selected directly).
  for (const obj of canvas.getObjects()) {
    const data = obj.data;
    if (
      data?.type === "connector" &&
      ((data.fromId && removedShapeIds.has(data.fromId)) ||
        (data.toId && removedShapeIds.has(data.toId)))
    ) {
      toRemove.add(obj);
    }
  }

  // Cascade: arrowheads whose connector is being removed.
  const removedConnectorIds = new Set<string>(
    [...toRemove]
      .map((o) => o.data)
      .filter((d): d is CanvasObjectData & { type: "connector" } => d?.type === "connector")
      .map((d) => d.id)
      .filter((id): id is string => Boolean(id))
  );
  for (const obj of canvas.getObjects()) {
    const data = obj.data;
    if (
      data?.type === "arrowHead" &&
      data.connectorId &&
      removedConnectorIds.has(data.connectorId)
    ) {
      toRemove.add(obj);
    }
    if (data?.type === "label" && data.labelFor && removedShapeIds.has(data.labelFor)) {
      toRemove.add(obj);
    }
  }

  toRemove.forEach((obj) => canvas.remove(obj));
  canvas.discardActiveObject();
  pushUndo(canvas);
  canvas.renderAll();
  return true;
}
