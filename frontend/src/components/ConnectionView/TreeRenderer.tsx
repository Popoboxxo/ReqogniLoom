/**
 * ARCH-L1-001 ReactFrontend — connection view "Baum" renderer (P3 Task 3.3).
 *
 * Architecture tree by `parent_id`/`sort_key` with the requirements allocated
 * to each element as a sub-list and a "Nicht allokiert" drop zone. Interactions:
 *
 * - drag a requirement onto an element -> atomic bulk allocate (re-allocation
 *   included, the backend replaces the existing edge);
 * - drag an allocated requirement onto "Nicht allokiert" -> deallocate;
 * - keyboard path "Allokieren auf …" opens the shared <Dialog> with an element
 *   search;
 * - a frozen requirement (`locked` non-null) is neither draggable nor
 *   allocatable;
 * - a rejected write is shown verbatim in `allocation-error`.
 *
 * V.4: the "Nicht allokiert" **count** is gone (it lives in the header's
 * `counter-unallocated`); every requirement row carries the state as a marker
 * instead — `unallocated-marker-<id>` for "not allocated",
 * `alloc-target-external-<id>` for a target the element filter hides. The
 * section itself stays, because in this renderer it is also the pointer drop
 * zone for deallocating (the keyboard path is the trees renderer's row action).
 */

import { useMemo, useState, type DragEvent } from "react";
import { useTranslation } from "react-i18next";
import { Lock } from "lucide-react";

import type { AllocationRow } from "../../api/allocation-view";
import { isRowLocked, lockStateName } from "../../utils/allocation";
import { toAllocationError } from "../AllocationGraph/errors";
import { Dialog } from "../shared/Dialog";
import styles from "./ConnectionView.module.css";

export interface AllocationRendererProps {
  requirements: AllocationRow[];
  elements: AllocationRow[];
  allocate: (requirementId: string, elementId: string) => Promise<void>;
  deallocate: (allocationTraceLinkId: string) => Promise<void>;
  /** V2 follow-up: failure of the targeted element read (optional for callers). */
  elementsError?: Error | null;
  /** V2 follow-up: loading state of the element read (optional for callers). */
  elementsLoading?: boolean;
  /**
   * Write authority. Without it the rows are neither draggable nor open the
   * allocation picker (the backend still enforces the permission; this gate
   * keeps the UI from offering a write the caller cannot make).
   */
  canEdit?: boolean;
}

interface ElementNode {
  row: AllocationRow;
  children: ElementNode[];
  requirements: AllocationRow[];
}

function compareElementRows(a: AllocationRow, b: AllocationRow): number {
  const keyA = a.sort_key ?? "";
  const keyB = b.sort_key ?? "";
  if (keyA !== keyB) return keyA < keyB ? -1 : 1;
  return a.title.localeCompare(b.title);
}

function buildElementTree(
  elements: AllocationRow[],
  requirements: AllocationRow[]
): { roots: ElementNode[]; unallocated: AllocationRow[] } {
  const nodes = new Map<string, ElementNode>();
  for (const element of elements) {
    nodes.set(element.id, { row: element, children: [], requirements: [] });
  }
  const roots: ElementNode[] = [];
  const parentOf = new Map<string, ElementNode>();
  for (const element of elements) {
    const node = nodes.get(element.id);
    if (!node) continue;
    const parent =
      element.parent_id && nodes.has(element.parent_id) ? nodes.get(element.parent_id) : undefined;
    if (parent) {
      parent.children.push(node);
      parentOf.set(element.id, parent);
    } else {
      roots.push(node);
    }
  }

  // A parent cycle (A -> B -> A) makes every member a child of another node:
  // nothing is a root, so the whole cycle would silently vanish from the tree
  // together with its requirements. Promote each still-unreachable node to a
  // root (detached from its cyclic parent) so every element renders once.
  const reachable = new Set<string>();
  const mark = (node: ElementNode): void => {
    if (reachable.has(node.row.id)) return;
    reachable.add(node.row.id);
    node.children.forEach(mark);
  };
  roots.forEach(mark);
  for (const element of elements) {
    if (reachable.has(element.id)) continue;
    const node = nodes.get(element.id);
    if (!node) continue;
    const cyclicParent = parentOf.get(element.id);
    if (cyclicParent) {
      cyclicParent.children = cyclicParent.children.filter((child) => child !== node);
    }
    roots.push(node);
    mark(node);
  }

  const unallocated: AllocationRow[] = [];
  for (const requirement of requirements) {
    const target = requirement.element_id ? nodes.get(requirement.element_id) : undefined;
    if (target) target.requirements.push(requirement);
    else unallocated.push(requirement);
  }

  const sortNode = (node: ElementNode): void => {
    node.children.sort((a, b) => compareElementRows(a.row, b.row));
    node.requirements.sort((a, b) => compareElementRows(a, b));
    node.children.forEach(sortNode);
  };
  roots.sort((a, b) => compareElementRows(a.row, b.row));
  roots.forEach(sortNode);

  return { roots, unallocated };
}

export function TreeRenderer({
  requirements,
  elements,
  allocate,
  deallocate,
  elementsError = null,
  elementsLoading = false,
  canEdit = false,
}: AllocationRendererProps): JSX.Element {
  const { t } = useTranslation();
  const [draggingRequirementId, setDraggingRequirementId] = useState<string | null>(null);
  const [dropTarget, setDropTarget] = useState<string | null>(null);
  const [pickerRequirement, setPickerRequirement] = useState<AllocationRow | null>(null);
  const [pickerQuery, setPickerQuery] = useState("");
  const [error, setError] = useState<{ code: string; message: string } | null>(null);

  const { roots, unallocated } = useMemo(
    () => buildElementTree(elements, requirements),
    [elements, requirements]
  );

  /** Target resolution for the per-row markers (`allocated_to` = Artifact id). */
  const targetTitleByArtifact = useMemo(() => {
    const map = new Map<string, string>();
    for (const element of elements) {
      // `allocated_to` is the Artifact id in the read object; the entity id is
      // accepted as a fallback so older payloads/fixtures are not mislabelled
      // as "outside the filter".
      if (element.artifact_id && !map.has(element.artifact_id)) {
        map.set(element.artifact_id, element.title);
      }
      if (!map.has(element.id)) map.set(element.id, element.title);
    }
    return map;
  }, [elements]);

  const run = async (action: () => Promise<void>): Promise<boolean> => {
    setError(null);
    try {
      await action();
      return true;
    } catch (err) {
      const info = toAllocationError(err);
      setError({ code: info.code, message: info.message });
      return false;
    }
  };

  const requirementById = (id: string): AllocationRow | undefined =>
    requirements.find((row) => row.id === id);

  const handleDragStart = (row: AllocationRow, event: DragEvent<HTMLElement>): void => {
    if (!canEdit || isRowLocked(row.locked)) {
      event.preventDefault();
      return;
    }
    event.dataTransfer?.setData("text/plain", row.id);
    if (event.dataTransfer) event.dataTransfer.effectAllowed = "move";
    setDraggingRequirementId(row.id);
  };

  const resolveDragged = (event: DragEvent<HTMLElement>): string | null => {
    return event.dataTransfer?.getData("text/plain") || draggingRequirementId;
  };

  const handleDropOnElement = async (
    elementId: string,
    event: DragEvent<HTMLElement>
  ): Promise<void> => {
    event.preventDefault();
    const requirementId = resolveDragged(event);
    setDraggingRequirementId(null);
    setDropTarget(null);
    if (!canEdit || !requirementId) return;
    const requirement = requirementById(requirementId);
    if (!requirement || isRowLocked(requirement.locked)) return;
    await run(() => allocate(requirementId, elementId));
  };

  const handleDropOnUnallocated = async (event: DragEvent<HTMLElement>): Promise<void> => {
    event.preventDefault();
    const requirementId = resolveDragged(event);
    setDraggingRequirementId(null);
    setDropTarget(null);
    if (!canEdit || !requirementId) return;
    const requirement = requirementById(requirementId);
    if (!requirement || isRowLocked(requirement.locked)) return;
    if (!requirement.allocation_trace_link_id) return;
    await run(() => deallocate(requirement.allocation_trace_link_id as string));
  };

  const pickerElements = useMemo(() => {
    const needle = pickerQuery.trim().toLowerCase();
    return elements
      .slice()
      .sort(compareElementRows)
      .filter((element) => !needle || element.title.toLowerCase().includes(needle));
  }, [elements, pickerQuery]);

  const chooseElement = async (element: AllocationRow): Promise<void> => {
    if (!canEdit || !pickerRequirement) return;
    const requirement = pickerRequirement;
    const ok = await run(() => allocate(requirement.id, element.id));
    if (ok) {
      setPickerRequirement(null);
      setPickerQuery("");
    }
  };

  const renderRequirement = (row: AllocationRow): JSX.Element => {
    const locked = isRowLocked(row.locked);
    const lockedState = lockStateName(row.locked);
    // V.4: state lives on the row. "Outside the filter" is a resolved target
    // the element read no longer contains — not the same as "unallocated".
    const targetExternal =
      Boolean(row.allocated_to) && !targetTitleByArtifact.has(row.allocated_to as string);
    return (
      <li
        key={row.id}
        data-testid={`req-row-${row.id}`}
        data-locked={locked ? "true" : "false"}
        className={[styles.reqRow, locked ? styles.reqRowLocked : styles.reqRowDraggable].join(" ")}
        draggable={canEdit && !locked}
        onDragStart={(event) => handleDragStart(row, event)}
        onDragEnd={() => setDraggingRequirementId(null)}
      >
        {!row.allocated_to && (
          <span
            className={styles.unallocatedMarker}
            data-testid={`unallocated-marker-${row.id}`}
            title={t("connectionView.unallocated")}
            aria-hidden="true"
          />
        )}
        <span className={styles.reqTitle} title={row.title}>
          {row.title}
        </span>
        {targetExternal && (
          <span
            className={`${styles.badge} ${styles.targetExternal}`}
            data-testid={`alloc-target-external-${row.id}`}
            title={t("connectionView.targetExternal")}
          >
            {t("connectionView.targetExternal")}
          </span>
        )}
        {row.tier_name && (
          <span className={styles.badge} data-testid={`req-tier-${row.id}`}>
            {row.tier_name}
          </span>
        )}
        {row.state && (
          <span className={styles.badge} data-testid={`req-state-${row.id}`}>
            {row.state}
          </span>
        )}
        {locked && (
          <span
            className={styles.lockIcon}
            data-testid={`req-locked-${row.id}`}
            title={lockedState ?? t("connectionView.locked")}
            aria-label={t("connectionView.lockedTooltip", {
              state: lockedState ?? t("connectionView.locked"),
            })}
          >
            <Lock aria-hidden="true" size={14} />
            {lockedState && <span className={styles.lockState}>{lockedState}</span>}
          </span>
        )}
        <button
          type="button"
          className={`btn-ghost ${styles.actionButton}`}
          data-testid={`allocate-open-${row.id}`}
          disabled={!canEdit || locked}
          onClick={() => {
            setPickerQuery("");
            setPickerRequirement(row);
          }}
        >
          {t("connectionView.allocateTo")}
        </button>
      </li>
    );
  };

  const renderNode = (node: ElementNode): JSX.Element => {
    const isDropTarget = dropTarget === node.row.id;
    return (
      <li key={node.row.id}>
        {/* A drop target is pointer-only by nature; the keyboard path is the
            "Allokieren auf …" button on every requirement row. */}
        {/* eslint-disable-next-line jsx-a11y/no-static-element-interactions */}
        <div
          className={[styles.elementNode, isDropTarget ? styles.elementNodeDropTarget : ""]
            .filter(Boolean)
            .join(" ")}
          data-testid={`element-node-${node.row.id}`}
          onDragOver={(event) => {
            event.preventDefault();
            if (draggingRequirementId) setDropTarget(node.row.id);
          }}
          onDragLeave={() => setDropTarget(null)}
          onDrop={(event) => void handleDropOnElement(node.row.id, event)}
        >
          <div className={styles.elementHeader}>
            <span className={styles.elementTitle}>{node.row.title}</span>
            {isRowLocked(node.row.locked) && (
              <span
                className={styles.lockIcon}
                data-testid={`element-locked-${node.row.id}`}
                title={lockStateName(node.row.locked) ?? t("connectionView.locked")}
                aria-label={t("connectionView.lockedTooltip", {
                  state: lockStateName(node.row.locked) ?? t("connectionView.locked"),
                })}
              >
                <Lock aria-hidden="true" size={14} />
              </span>
            )}
            {node.row.type && <span className={styles.badge}>{node.row.type}</span>}
            <span className={styles.countBadge} data-testid={`element-count-${node.row.id}`}>
              {node.requirements.length}
            </span>
          </div>
          {node.requirements.length > 0 && (
            <ul className={styles.reqList}>{node.requirements.map(renderRequirement)}</ul>
          )}
        </div>
        {node.children.length > 0 && (
          <ul className={styles.treeList}>{node.children.map(renderNode)}</ul>
        )}
      </li>
    );
  };

  return (
    <div className={styles.tree} data-testid="tree-renderer">
      {error && (
        <div
          role="alert"
          className={styles.error}
          data-testid="allocation-error"
          data-error-code={error.code}
        >
          <span className={styles.errorCode}>{error.code}</span>
          <span>{error.message}</span>
        </div>
      )}

      {elementsError ? (
        <div role="alert" className={styles.error} data-testid="connection-element-error">
          {t("connectionView.elementsError", {
            message: elementsError.message,
          })}
        </div>
      ) : elementsLoading ? (
        <p className={styles.status} data-testid="connection-elements-loading">
          {t("connectionView.elementsLoading")}
        </p>
      ) : roots.length === 0 && unallocated.length === 0 ? (
        <p className={styles.empty} data-testid="tree-empty">
          {t("connectionView.empty")}
        </p>
      ) : (
        <ul className={styles.treeList}>{roots.map(renderNode)}</ul>
      )}

      {/* Pointer drop target for deallocating; the keyboard path is the picker
          button on the requirement row. V.4 removed the counted block — the
          number lives in `counter-unallocated`, the state on the row marker. */}
      <section
        className={[
          styles.unallocated,
          dropTarget === "unallocated" ? styles.unallocatedDropTarget : "",
        ]
          .filter(Boolean)
          .join(" ")}
        data-testid="tree-unallocated"
        aria-label={t("connectionView.unallocated")}
        onDragOver={(event) => {
          event.preventDefault();
          if (draggingRequirementId) setDropTarget("unallocated");
        }}
        onDragLeave={() => setDropTarget(null)}
        onDrop={(event) => void handleDropOnUnallocated(event)}
      >
        <h2 className={styles.sectionTitle}>{t("connectionView.unallocated")}</h2>
        {elementsError ? (
          // Without the element read an allocated requirement has no target to
          // resolve against and would be listed here as "Nicht allokiert".
          <div role="alert" className={styles.error} data-testid="tree-unallocated-error">
            {t("connectionView.elementsError", { message: elementsError.message })}
          </div>
        ) : elementsLoading ? (
          <p className={styles.status} data-testid="tree-unallocated-loading">
            {t("connectionView.elementsLoading")}
          </p>
        ) : unallocated.length > 0 ? (
          <ul className={styles.reqList}>{unallocated.map(renderRequirement)}</ul>
        ) : (
          <p className={styles.status}>{t("connectionView.unallocatedEmpty")}</p>
        )}
      </section>

      {pickerRequirement && (
        <Dialog
          title={t("connectionView.pickerTitle", {
            title: pickerRequirement.title,
          })}
          onClose={() => {
            setPickerRequirement(null);
            setPickerQuery("");
          }}
          testId="element-picker"
        >
          <input
            type="search"
            className={styles.pickerSearch}
            data-testid="element-picker-search"
            placeholder={t("connectionView.pickerSearch")}
            aria-label={t("connectionView.pickerSearch")}
            value={pickerQuery}
            onChange={(event) => setPickerQuery(event.target.value)}
          />
          {pickerElements.length === 0 ? (
            <p className={styles.status} data-testid="element-picker-empty">
              {t("connectionView.pickerEmpty")}
            </p>
          ) : (
            <ul className={styles.pickerList}>
              {pickerElements.map((element) => (
                <li key={element.id}>
                  <button
                    type="button"
                    className={`btn-ghost ${styles.pickerOption}`}
                    data-testid={`element-picker-option-${element.id}`}
                    onClick={() => void chooseElement(element)}
                  >
                    {element.title}
                  </button>
                </li>
              ))}
            </ul>
          )}
        </Dialog>
      )}
    </div>
  );
}
