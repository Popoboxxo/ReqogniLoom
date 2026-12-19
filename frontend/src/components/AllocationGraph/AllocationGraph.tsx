/**
 * P5 Task 5.3/5.4 — interactive allocation card graph.
 *
 * Renders the pure `buildGraph` model with React Flow (dagre geometry already
 * computed by the model) and adds only interaction:
 *
 * - **Ansicht** (default) hides every write handle and passes
 *   `nodesConnectable={false}` — no drag can reach `allocate`.
 * - **Bearbeiten** requires write authority (`canEdit`); dragging from a
 *   requirement's right handle onto an element card calls the atomic bulk
 *   endpoint, which also replaces an existing allocation (N:1 re-allocation).
 *   Frozen requirements have no handle at all.
 * - Clicking a card highlights its hierarchy/allocation edges; collapsing a
 *   card hides its descendants but keeps the aggregate count (the model owns
 *   that, not this component).
 * - "Allokieren auf …" on each requirement card is the keyboard path for the
 *   same write.
 * - A rejected write renders the REST envelope's code AND message verbatim
 *   (lock 409 WORKFLOW_FROZEN, cycle 400 VALIDATION_ERROR, N:1 409 CONFLICT).
 *
 * The graph stores nothing of its own: rows come from the read object, card
 * fields from the preference-backed configuration, and every write goes
 * through the caller's mutation (which invalidates the read object).
 */

import { useCallback, useMemo, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import {
  Background,
  BackgroundVariant,
  Controls,
  MiniMap,
  ReactFlow,
  ReactFlowProvider,
  type Connection,
  type OnNodesChange,
  type NodeTypes,
} from "@xyflow/react";

// React Flow ships its layout primitives as a stylesheet, not inline styles.
// Without it `.react-flow__background` loses `pointer-events: none` /
// `z-index: -1` and the full-canvas background `<svg>` paints above the nodes,
// swallowing every card click (and the MiniMap/Controls lose their placement).
// The other React Flow pages import this themselves; this component is the
// only one that did not, so the graph route was rendered unstyled.
import "@xyflow/react/dist/style.css";

import type { AllocationRow as ApiAllocationRow } from "../../api/allocation-view";
import { FIT_VIEW_PADDING } from "../../constants/xyflow";
import { Dialog } from "../shared/Dialog";
import { AllocationCard } from "./AllocationCard";
import {
  buildGraph,
  type AllocationFlowNode,
  type AllocationRow as ModelAllocationRow,
} from "./buildGraph";
import { defaultCardFieldConfigMap, type CardFieldConfigMap } from "./cardFields";
import { toAllocationError, type AllocationErrorInfo } from "./errors";
import styles from "./AllocationGraph.module.css";

// Defined once at module scope — React Flow warns on unstable type maps.
const NODE_TYPES: NodeTypes = { allocationCard: AllocationCard };
// Stable default so an absent `cardFields` prop does not invalidate the
// decorated-node memo on every render.
const DEFAULT_CARD_FIELDS = defaultCardFieldConfigMap();

export interface AllocationGraphProps {
  /** Requirements after the active filters, sorted by `sort_key`. */
  requirements: ApiAllocationRow[];
  /** Full element catalogue. */
  elements: ApiAllocationRow[];
  /** Atomic bulk allocate (also replaces an existing allocation). */
  allocate: (requirementId: string, elementId: string) => Promise<void>;
  /** Write authority for the Bearbeiten mode (server enforces regardless). */
  canEdit: boolean;
  /** Preference-backed card fields; defaults are used when omitted. */
  cardFields?: CardFieldConfigMap;
  /** Marks rows that do not match a filter without removing them. */
  dimmed?: (row: ApiAllocationRow) => boolean;
}

function sortElements(elements: ApiAllocationRow[]): ApiAllocationRow[] {
  return elements.slice().sort((a, b) => {
    const keyA = a.sort_key ?? "";
    const keyB = b.sort_key ?? "";
    if (keyA !== keyB) return keyA < keyB ? -1 : 1;
    return a.title.localeCompare(b.title);
  });
}

function GraphCanvas({
  requirements,
  elements,
  allocate,
  canEdit,
  cardFields,
  dimmed,
}: Required<Pick<AllocationGraphProps, "requirements" | "elements" | "allocate" | "canEdit">> &
  Pick<AllocationGraphProps, "cardFields" | "dimmed">): JSX.Element {
  const { t } = useTranslation();
  const [editMode, setEditMode] = useState(false);
  const [collapsed, setCollapsed] = useState<Set<string>>(() => new Set());
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [pickerRequirement, setPickerRequirement] = useState<ApiAllocationRow | null>(null);
  const [pickerQuery, setPickerQuery] = useState("");
  const [error, setError] = useState<AllocationErrorInfo | null>(null);

  const fields = cardFields ?? DEFAULT_CARD_FIELDS;
  const writeMode = editMode && canEdit;

  const rows = useMemo(
    () => [...requirements, ...elements] as unknown as ModelAllocationRow[],
    [requirements, elements]
  );

  const model = useMemo(
    () =>
      buildGraph(rows, {
        collapsed,
        dimmed: (row) => dimmed?.(row as unknown as ApiAllocationRow) ?? false,
      }),
    [rows, collapsed, dimmed]
  );

  const allocationCounts = useMemo(() => {
    const counts = new Map<string, number>();
    for (const requirement of requirements) {
      if (!requirement.allocated_to) continue;
      // One id space only: `allocated_to` is the element's Artifact id, and
      // the element card looks itself up by its own `artifact_id`. Mixing in
      // the entity id (`element_id`) made unresolved rows count for nothing.
      counts.set(requirement.allocated_to, (counts.get(requirement.allocated_to) ?? 0) + 1);
    }
    return counts;
  }, [requirements]);

  // A write is in flight: drags/clicks that arrive meanwhile are dropped
  // instead of firing a second bulk allocate for the same card.
  const writeInFlight = useRef(false);

  const run = useCallback(async (action: () => Promise<void>): Promise<boolean> => {
    if (writeInFlight.current) return false;
    writeInFlight.current = true;
    setError(null);
    try {
      await action();
      return true;
    } catch (err) {
      setError(toAllocationError(err));
      return false;
    } finally {
      writeInFlight.current = false;
    }
  }, []);

  const toggleCollapse = useCallback((nodeId: string) => {
    setCollapsed((previous) => {
      const next = new Set(previous);
      if (next.has(nodeId)) next.delete(nodeId);
      else next.add(nodeId);
      return next;
    });
  }, []);

  // The nodes are a pure projection of the model (no dragging, no deletes):
  // the only React Flow change worth applying is selection, which drives the
  // highlight. Dropping it silently would leave the controlled flow out of
  // sync with the cards' own `selected` marker.
  //
  // Typed as the React Flow contract of THIS graph's node type (not the bare
  // `NodeChange[]`): the `onNodesChange` prop is `OnNodesChange<AllocationFlowNode>`.
  // Since @xyflow/react 13 the argument is a `NodeChangeset` (an iterable with
  // `toArray()`), not a plain array - flatten it before inspecting it.
  const handleNodesChange: OnNodesChange<AllocationFlowNode> = useCallback((changes) => {
    const selection = changes.toArray().filter((change) => change.type === "select");
    if (selection.length === 0) return;
    const picked = selection.find((change) => change.selected);
    setSelectedId(picked ? picked.id : null);
  }, []);

  const openAllocator = useCallback((row: ApiAllocationRow) => {
    setPickerQuery("");
    setPickerRequirement(row);
  }, []);

  const decoratedNodes = useMemo<AllocationFlowNode[]>(
    () =>
      model.nodes.map((node) => {
        const row = node.data.row as unknown as ApiAllocationRow;
        const allocationCount =
          node.data.kind === "requirement"
            ? row.allocated_to
              ? 1
              : 0
            : (allocationCounts.get(row.artifact_id) ?? 0);
        return {
          ...node,
          data: {
            ...node.data,
            editMode: writeMode,
            cardFields: node.data.kind === "requirement" ? fields.requirement : fields.element,
            allocationCount,
            selected: selectedId === node.id,
            onToggleCollapse: toggleCollapse,
            onOpenAllocator: openAllocator,
          },
        };
      }),
    [model.nodes, writeMode, fields, allocationCounts, selectedId, toggleCollapse, openAllocator]
  );

  const decoratedEdges = useMemo(
    () =>
      model.edges.map((edge) => {
        const highlighted =
          selectedId !== null && (edge.source === selectedId || edge.target === selectedId);
        if (!highlighted) return edge;
        return {
          ...edge,
          className: `${edge.className ?? ""} allocationEdge--highlighted`,
          animated: false,
          style: { ...edge.style, strokeWidth: 2.5 },
        };
      }),
    [model.edges, selectedId]
  );

  const handleConnect = useCallback(
    (connection: Connection) => {
      if (!writeMode) return;
      const source = model.nodes.find((node) => node.id === connection.source);
      const target = model.nodes.find((node) => node.id === connection.target);
      if (!source || !target) return;
      if (source.data.kind !== "requirement" || target.data.kind !== "element") {
        return;
      }
      if (source.data.frozen) return;
      const requirement = source.data.row as unknown as ApiAllocationRow;
      const element = target.data.row as unknown as ApiAllocationRow;
      void run(() => allocate(requirement.id, element.id));
    },
    [writeMode, model.nodes, run, allocate]
  );

  const pickerElements = useMemo(() => {
    const needle = pickerQuery.trim().toLowerCase();
    return sortElements(elements).filter(
      (element) => !needle || element.title.toLowerCase().includes(needle)
    );
  }, [elements, pickerQuery]);

  const chooseElement = async (element: ApiAllocationRow): Promise<void> => {
    if (!pickerRequirement) return;
    const requirement = pickerRequirement;
    const ok = await run(() => allocate(requirement.id, element.id));
    if (ok) {
      setPickerRequirement(null);
      setPickerQuery("");
    }
  };

  const canAllocateNow = writeMode;

  return (
    <div className={styles.graph} data-testid="allocation-graph">
      <div className={styles.toolbar}>
        <div className={styles.modeSwitcher} role="group" aria-label={t("allocationGraph.mode")}>
          <button
            type="button"
            className={`btn-ghost ${styles.modeButton} ${!editMode ? styles.modeButtonActive : ""}`}
            data-testid="graph-mode-view"
            aria-pressed={!editMode}
            onClick={() => setEditMode(false)}
          >
            {t("allocationGraph.viewMode")}
          </button>
          <button
            type="button"
            className={`btn-ghost ${styles.modeButton} ${editMode ? styles.modeButtonActive : ""}`}
            data-testid="graph-mode-edit"
            aria-pressed={editMode}
            disabled={!canEdit}
            title={!canEdit ? t("allocationGraph.readOnly") : undefined}
            onClick={() => setEditMode(true)}
          >
            {t("allocationGraph.editMode")}
          </button>
        </div>
        <p className={styles.modeHint}>
          {canEdit ? t("allocationGraph.modeHint") : t("allocationGraph.readOnly")}
        </p>
      </div>

      {error && (
        <div
          role="alert"
          className={styles.error}
          data-testid="allocation-graph-error"
          data-error-code={error.code}
        >
          <strong className={styles.errorTitle}>{t("allocationGraph.errorTitle")}</strong>
          <span className={styles.errorCode} data-testid="allocation-graph-error-code">
            {error.code}
          </span>
          <span data-testid="allocation-graph-error-message">{error.message}</span>
        </div>
      )}

      {model.nodes.length === 0 ? (
        <p className={styles.empty} data-testid="allocation-graph-empty">
          {t("allocationGraph.empty")}
        </p>
      ) : (
        <div className={styles.canvas} data-testid="allocation-graph-canvas">
          <ReactFlow
            nodes={decoratedNodes}
            edges={decoratedEdges}
            nodeTypes={NODE_TYPES}
            onNodesChange={handleNodesChange}
            onNodeClick={(_event, node) => setSelectedId(node.id)}
            onPaneClick={() => setSelectedId(null)}
            onConnect={handleConnect}
            nodesConnectable={canAllocateNow}
            nodesDraggable={false}
            elementsSelectable
            fitView
            fitViewOptions={{ padding: FIT_VIEW_PADDING }}
            minZoom={0.2}
            maxZoom={2}
            deleteKeyCode={null}
            zoomOnDoubleClick={false}
            proOptions={{ hideAttribution: true }}
          >
            <Background
              variant={BackgroundVariant.Dots}
              gap={20}
              size={1}
              color="var(--color-border)"
            />
            <MiniMap
              pannable
              zoomable
              nodeColor={(node) =>
                node.data?.kind === "requirement"
                  ? "var(--color-primary)"
                  : "var(--color-text-muted)"
              }
            />
            <Controls />
          </ReactFlow>
        </div>
      )}

      {pickerRequirement && (
        <Dialog
          title={t("allocationGraph.pickerTitle", {
            title: pickerRequirement.title,
          })}
          onClose={() => {
            setPickerRequirement(null);
            setPickerQuery("");
          }}
          testId="graph-element-picker"
        >
          <input
            type="search"
            className={styles.pickerSearch}
            data-testid="graph-element-picker-search"
            placeholder={t("allocationGraph.pickerSearch")}
            aria-label={t("allocationGraph.pickerSearch")}
            value={pickerQuery}
            onChange={(event) => setPickerQuery(event.target.value)}
          />
          {pickerElements.length === 0 ? (
            <p className={styles.status} data-testid="graph-element-picker-empty">
              {t("allocationGraph.pickerEmpty")}
            </p>
          ) : (
            <ul className={styles.pickerList}>
              {pickerElements.map((element) => (
                <li key={element.id}>
                  <button
                    type="button"
                    className={`btn-ghost ${styles.pickerOption}`}
                    data-testid={`graph-element-picker-option-${element.id}`}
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

export function AllocationGraph(props: AllocationGraphProps): JSX.Element {
  return (
    <ReactFlowProvider>
      <GraphCanvas {...props} />
    </ReactFlowProvider>
  );
}
