/**
 * ARCH-L1-001 ReactFrontend — connection view "Zwei Spalten" renderer
 * (P3 Task 3.4, renderer A).
 *
 * Requirements on the left, architecture elements on the right. Selecting one
 * side highlights the counterpart(s): a requirement highlights the element it
 * is allocated to, an element highlights every requirement allocated to it.
 * Dragging a requirement from the left onto an element on the right performs
 * the atomic bulk allocate (which also re-allocates).
 */

import { useMemo, useState, type DragEvent } from "react";
import { useTranslation } from "react-i18next";
import { Lock } from "lucide-react";

import type { AllocationRow } from "../../api/allocation-view";
import { isRowLocked, lockStateName } from "../../utils/allocation";
import { toAllocationError } from "../AllocationGraph/errors";
import styles from "./ConnectionView.module.css";
import type { AllocationRendererProps } from "./TreeRenderer";

function sortRows(a: AllocationRow, b: AllocationRow): number {
  const keyA = a.sort_key ?? "";
  const keyB = b.sort_key ?? "";
  if (keyA !== keyB) return keyA < keyB ? -1 : 1;
  return a.title.localeCompare(b.title);
}

export function TwoColumnRenderer({
  requirements,
  elements,
  allocate,
  elementsError = null,
  elementsLoading = false,
}: AllocationRendererProps): JSX.Element {
  const { t } = useTranslation();
  const [selectedRequirementId, setSelectedRequirementId] = useState<string | null>(null);
  const [selectedElementId, setSelectedElementId] = useState<string | null>(null);
  const [draggingRequirementId, setDraggingRequirementId] = useState<string | null>(null);
  const [dropTarget, setDropTarget] = useState<string | null>(null);
  const [error, setError] = useState<{ code: string; message: string } | null>(null);

  const sortedRequirements = useMemo(() => requirements.slice().sort(sortRows), [requirements]);
  const sortedElements = useMemo(() => elements.slice().sort(sortRows), [elements]);

  /** V.4: target resolution for the row markers (`allocated_to` = Artifact id). */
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

  const highlightedElementId = selectedRequirementId
    ? (sortedRequirements.find((row) => row.id === selectedRequirementId)?.allocated_to ?? null)
    : null;

  const handleDragStart = (row: AllocationRow, event: DragEvent<HTMLElement>): void => {
    if (isRowLocked(row.locked)) {
      event.preventDefault();
      return;
    }
    event.dataTransfer?.setData("text/plain", row.id);
    if (event.dataTransfer) event.dataTransfer.effectAllowed = "move";
    setDraggingRequirementId(row.id);
    setSelectedRequirementId(row.id);
    setSelectedElementId(null);
  };

  const handleDrop = async (elementId: string, event: DragEvent<HTMLElement>): Promise<void> => {
    event.preventDefault();
    const requirementId = event.dataTransfer?.getData("text/plain") || draggingRequirementId;
    setDraggingRequirementId(null);
    setDropTarget(null);
    if (!requirementId) return;
    const requirement = sortedRequirements.find((row) => row.id === requirementId);
    if (!requirement || isRowLocked(requirement.locked)) return;
    setError(null);
    try {
      await allocate(requirementId, elementId);
    } catch (err) {
      const info = toAllocationError(err);
      setError({ code: info.code, message: info.message });
    }
  };

  return (
    <div className={styles.twoColumn} data-testid="two-column-renderer">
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

      <section className={styles.column} aria-label={t("connectionView.requirements")}>
        <h2 className={styles.columnTitle}>{t("connectionView.requirements")}</h2>
        <ul className={styles.columnList}>
          {sortedRequirements.map((row) => {
            const locked = isRowLocked(row.locked);
            const lockedState = lockStateName(row.locked);
            const highlighted = selectedElementId
              ? (row.element_id ?? row.allocated_to) === selectedElementId
              : undefined;
            // V.4: "outside the filter" ≠ "unallocated" (design §5.6).
            const targetExternal =
              Boolean(row.allocated_to) && !targetTitleByArtifact.has(row.allocated_to as string);
            return (
              <li
                key={row.id}
                data-testid={`twocol-req-${row.id}`}
                data-highlighted={highlighted === undefined ? undefined : String(highlighted)}
                data-locked={locked ? "true" : "false"}
                className={[
                  styles.listItem,
                  highlighted ? styles.listItemHiglighted : "",
                  locked ? styles.reqRowLocked : "",
                ]
                  .filter(Boolean)
                  .join(" ")}
                draggable={!locked}
                onDragStart={(event) => handleDragStart(row, event)}
                onDragEnd={() => setDraggingRequirementId(null)}
              >
                <button
                  type="button"
                  className={`btn-ghost ${styles.savedViewName}`}
                  data-testid={`twocol-req-select-${row.id}`}
                  onClick={() => {
                    setSelectedRequirementId(row.id);
                    setSelectedElementId(null);
                  }}
                >
                  {row.title}
                </button>
                {!row.allocated_to && (
                  <span
                    className={styles.unallocatedMarker}
                    data-testid={`unallocated-marker-${row.id}`}
                    title={t("connectionView.unallocated")}
                    aria-hidden="true"
                  />
                )}
                {targetExternal && (
                  <span
                    className={`${styles.badge} ${styles.targetExternal}`}
                    data-testid={`alloc-target-external-${row.id}`}
                    title={t("connectionView.targetExternal")}
                  >
                    {t("connectionView.targetExternal")}
                  </span>
                )}
                {locked && (
                  <span
                    className={styles.lockIcon}
                    data-testid={`twocol-locked-${row.id}`}
                    title={lockedState ?? t("connectionView.locked")}
                    aria-label={t("connectionView.lockedTooltip", {
                      state: lockedState ?? t("connectionView.locked"),
                    })}
                  >
                    <Lock aria-hidden="true" size={14} />
                  </span>
                )}
              </li>
            );
          })}
        </ul>
      </section>

      <section className={styles.column} aria-label={t("connectionView.elements")}>
        <h2 className={styles.columnTitle}>{t("connectionView.elements")}</h2>
        {elementsError ? (
          <div role="alert" className={styles.error} data-testid="connection-element-error">
            {t("connectionView.elementsError", {
              message: elementsError.message,
            })}
          </div>
        ) : elementsLoading ? (
          // A pending element read must not look like an empty element column.
          <p className={styles.status} data-testid="connection-elements-loading">
            {t("connectionView.elementsLoading")}
          </p>
        ) : sortedElements.length === 0 ? (
          <p className={styles.empty} data-testid="two-column-elements-empty">
            {t("connectionView.elementsEmpty")}
          </p>
        ) : (
          <ul className={styles.columnList}>
            {sortedElements.map((element) => {
              // H-80: `highlightedElementId` comes from a requirement row's
              // `allocated_to`, which is the element's **Artifact** id, while
              // `element.id` is the entity id. Match both id spaces or the
              // selected requirement never highlights its element.
              const highlighted =
                highlightedElementId === element.id ||
                highlightedElementId === element.artifact_id;
              const isDropTarget = dropTarget === element.id;
              return (
                <li
                  key={element.id}
                  data-testid={`twocol-element-${element.id}`}
                  data-highlighted={String(highlighted)}
                  className={[
                    styles.listItem,
                    highlighted ? styles.listItemHiglighted : "",
                    isDropTarget ? styles.listItemDropTarget : "",
                  ]
                    .filter(Boolean)
                    .join(" ")}
                  onDragOver={(event) => {
                    event.preventDefault();
                    if (draggingRequirementId) setDropTarget(element.id);
                  }}
                  onDragLeave={() => setDropTarget(null)}
                  onDrop={(event) => void handleDrop(element.id, event)}
                >
                  <button
                    type="button"
                    className={`btn-ghost ${styles.listItemButton}`}
                    data-testid={`twocol-element-select-${element.id}`}
                    onClick={() => {
                      setSelectedElementId(element.id);
                      setSelectedRequirementId(null);
                    }}
                  >
                    {element.title}
                  </button>
                </li>
              );
            })}
          </ul>
        )}
      </section>
    </div>
  );
}
