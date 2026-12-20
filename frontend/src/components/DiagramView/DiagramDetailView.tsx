/**
 * ARCH-L1-001 ReactFrontend — DiagramDetailView (Presenter).
 *
 * leaf_id: COMP-RF-005 (DiagramView)
 * req_id:  REQ-L2-DS-001 (DiagramService REST API), REQ-L1-057 (Code/Visual toggle),
 *          REQ-L2-CV-005 (persisted canvas), REQ-L1-095 (ArtifactInspector adoption),
 *          REQ-050 (Container/Presenter decomposition)
 *
 * Right-panel detail view for a single diagram. Data (detail row, persisted
 * canvas, save/delete) is owned by useDiagramDetail; this component keeps only
 * view state (edit mode, source draft, Code/Visual toggle, mermaid render).
 *
 * Phase 6 / decision E2-D4 — preview instead of inline edit detail: the pane
 * answers "what does it look like?", not "how do I change it?". Formats that
 * own a fullscreen editor route render read-only here and their primary
 * action navigates to that route (D3: /diagrams/:id/canvas and
 * /diagrams/:id/mermaid stay fullscreen, without the list):
 *   - canvas_stroke -> server-rendered SVG export (IF-L1-060), NOT a mounted
 *     <CanvasEditor>. Mounting the editable Fabric surface in a 40%-wide
 *     preview pane was both the wrong affordance and the reason this presenter
 *     needed a canvas/WebGL stub in every test that rendered it.
 *   - mermaid -> client-side mermaid.render of the persisted source, with the
 *     Code/Visual toggle kept as a read-only view switch (REQ-L1-057).
 * Formats with NO fullscreen editor (plantuml, json) keep the inline source
 * editor: removing it would drop the only way to edit them at all, which
 * ch. 4 (funktionale Untergrenze) forbids. That fallback is the only path on
 * which `isEditing` can still become true.
 */

import { useEffect, useMemo, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { useNavigate } from "react-router-dom";
import { sanitizeSvg } from "../../utils/sanitizeSvg";
import { InspectorShell } from "../shared/ArtifactInspector";
import type { VersionRef } from "../shared/ArtifactInspector";
import { ConfirmDialog } from "../shared/ConfirmDialog";
import { ArtifactNotFound } from "../shared/ArtifactNotFound/ArtifactNotFound";
import { WorkflowStatusEditor } from "../WorkflowStatusEditor";
import { GraphCanvas } from "../DiagramGraphEditor/GraphCanvas";
import {
  parseNodeGraphContentStrict,
  payloadToFlowEdges,
  payloadToFlowNodes,
} from "../DiagramGraphEditor/useGraphPayload";
import { useDiagramDetail } from "./useDiagramData";
import type { NodeGraphPayload } from "../../types";
import { toUserErrorMessage } from "../../utils/userErrorMessage";
import { diagramVersionLabel } from "./diagram-view-shared";
import styles from "./DiagramDetailView.module.css";

export interface DiagramDetailViewProps {
  diagramId: string;
  onBack: () => void;
  onChanged: () => Promise<void> | void;
}

/**
 * What this pane renders for a given ``payload_format``, and which
 * fullscreen editor route (if any) its primary action navigates to.
 *
 * GH-353 Task 9 / final-review T9: replaces the three independently-computed
 * `isCanvas`/`isNodeGraph`/`canRenderVisual` booleans (each re-deriving
 * `payload_format === "..."`) and the nested `editorRoute` ternary chain with
 * a single lookup keyed by `payload_format` — one place to add a future
 * format instead of three-plus scattered equality checks.
 */
type PreviewKind = "node_graph" | "canvas" | "mermaid" | "source";

interface PayloadFormatPreviewConfig {
  previewKind: PreviewKind;
  /** Fullscreen editor route for this format, or null when it has none
   * (plantuml/json keep the inline source editor — D3/E2-D4). */
  editorRoute: (diagramId: string) => string | null;
}

const PAYLOAD_FORMAT_PREVIEW: Record<string, PayloadFormatPreviewConfig> = {
  node_graph: {
    previewKind: "node_graph",
    editorRoute: (id) => `/diagrams/${id}/graph`,
  },
  canvas_stroke: {
    previewKind: "canvas",
    editorRoute: (id) => `/diagrams/${id}/canvas`,
  },
  mermaid: {
    previewKind: "mermaid",
    editorRoute: (id) => `/diagrams/${id}/mermaid`,
  },
};

/** plantuml/json (and any unrecognised future format) fall back to the
 * inline source editor — no fullscreen route. */
const DEFAULT_PREVIEW_CONFIG: PayloadFormatPreviewConfig = {
  previewKind: "source",
  editorRoute: () => null,
};

function previewConfigFor(payloadFormat: string | null | undefined): PayloadFormatPreviewConfig {
  if (!payloadFormat) return DEFAULT_PREVIEW_CONFIG;
  return PAYLOAD_FORMAT_PREVIEW[payloadFormat] ?? DEFAULT_PREVIEW_CONFIG;
}

export function DiagramDetailView({
  diagramId,
  onBack,
  onChanged,
}: DiagramDetailViewProps): JSX.Element {
  const { t } = useTranslation();
  const navigate = useNavigate();
  const {
    detail,
    isLoading,
    canvasSvg,
    isCanvasLoading,
    saveContent,
    deleteDiagram,
    isSaving,
    saveError,
    resetSaveError,
  } = useDiagramDetail(diagramId);

  // #1762/M7 (mirrors M1–M6): the inspector's programmatic focus targets live
  // in the route, not in the shell — the shell only receives `coveredRef` for
  // the `inert` bracket.
  const detailScrollRef = useRef<HTMLDivElement | null>(null);

  const focusInspectorHeading = (): void => {
    document.getElementById("inspector-heading")?.focus();
  };

  const [isEditing, setIsEditing] = useState(false);
  const [editContent, setEditContent] = useState("");
  // UI-20: unified on the shared ConfirmDialog instead of window.confirm.
  const [showDeleteConfirm, setShowDeleteConfirm] = useState(false);
  // M-1258: a failed delete used to vanish into console.error; the user
  // deserves the same visible alert the container shows for list deletes.
  const [deleteError, setDeleteError] = useState<string | null>(null);

  // Code/Visual toggle (REQ-L1-057) — mermaid sources can be rendered
  // client-side via mermaid.js; other payload formats stay code-only.
  const [viewMode, setViewMode] = useState<"code" | "visual">("visual");
  const [renderedSvg, setRenderedSvg] = useState<string>("");
  const [renderError, setRenderError] = useState<string>("");
  // M-1259: mermaid.render is async, and while it is in flight `renderedSvg`
  // is still empty — without this flag the preview claimed "(no source)" for
  // a source that was merely still rendering.
  const [isRendering, setIsRendering] = useState(false);

  // Node graph payload parsing for read-only preview (GH-353 Task 9)
  const [nodeGraphPayload, setNodeGraphPayload] = useState<NodeGraphPayload | null>(null);
  const [nodeGraphError, setNodeGraphError] = useState<string>("");

  // Reset the view when switching diagrams and seed the source draft once the
  // detail row is (re)loaded.
  useEffect(() => {
    setIsEditing(false);
    setViewMode("visual");
  }, [diagramId]);

  // H-146: `detail` gets a new identity on every background refetch, and
  // seeding unconditionally overwrote whatever the user had typed into the
  // source editor in the meantime. Seed only when the draft cannot hold
  // unsaved edits: the diagram changed, the draft is still clean, or the user
  // is not editing at all.
  const seededRef = useRef<{ diagramId: string | null; content: string }>({
    diagramId: null,
    content: "",
  });
  useEffect(() => {
    if (!detail) return;
    const nextContent = detail.content ?? "";
    const diagramChanged = seededRef.current.diagramId !== diagramId;
    const draftIsClean = editContent === seededRef.current.content;
    if (!diagramChanged && !draftIsClean && isEditing) return;
    seededRef.current = { diagramId, content: nextContent };
    setEditContent(nextContent);
  }, [detail, diagramId, isEditing, editContent]);

  // Parse node_graph payload for read-only preview (GH-353 Task 9).
  // I4 (final review): uses the canonical, shape-validating
  // parseNodeGraphContentStrict (useGraphPayload.ts) instead of a bespoke
  // inline JSON.parse that only caught syntax errors, not e.g. a valid JSON
  // object missing 'nodes'/'edges' arrays — that weaker check let this
  // pane's other read-only-preview bug (C1: raw domain objects handed to
  // GraphCanvas) through a task-scoped review undetected.
  useEffect(() => {
    if (detail?.payload_format === "node_graph" && detail?.content) {
      try {
        const payload = parseNodeGraphContentStrict(detail.content);
        setNodeGraphPayload(payload);
        setNodeGraphError("");
      } catch (err) {
        setNodeGraphPayload(null);
        setNodeGraphError(err instanceof Error ? err.message : String(err));
      }
    } else {
      setNodeGraphPayload(null);
      setNodeGraphError("");
    }
  }, [detail?.payload_format, detail?.content]);

  // Current-version ref for the ArtifactInspector (REQ-L2-RF-035).
  const currentVersion: VersionRef | undefined = useMemo(() => {
    if (!detail || detail.version_number === null || detail.version_number === undefined) {
      return undefined;
    }
    return {
      version: detail.version_number,
      label: `v${detail.version_number}`,
      createdAt: detail.created_at ?? null,
      baselineIds: [],
    };
  }, [detail]);

  // Both SVG strings are rendered via dangerouslySetInnerHTML below, so they
  // pass through DOMPurify first (see utils/sanitizeSvg).
  const safeCanvasSvg = useMemo(() => sanitizeSvg(canvasSvg ?? ""), [canvasSvg]);
  const safeRenderedSvg = useMemo(() => sanitizeSvg(renderedSvg), [renderedSvg]);

  // GH-353 Task 9 / final-review T9: previewKind + editorRoute are both
  // derived from the single PAYLOAD_FORMAT_PREVIEW map above, keyed on
  // `payload_format` (not `diagram_type`: the editors are bound to the
  // payload endpoints — canvas-strokes / mermaid-source / node_graph content
  // — and a diagram of type "flow" may well carry a mermaid payload).
  const previewConfig = previewConfigFor(detail?.payload_format);
  const previewKind = previewConfig.previewKind;
  const isCanvas = previewKind === "canvas";
  const isNodeGraph = previewKind === "node_graph";
  const canRenderVisual = previewKind === "mermaid";
  const activeSource = isEditing ? editContent : (detail?.content ?? "");
  const editorRoute: string | null = previewConfig.editorRoute(diagramId);

  // Client-side Mermaid rendering for the Visual view.
  useEffect(() => {
    if (!canRenderVisual || viewMode !== "visual") {
      setRenderedSvg("");
      setRenderError("");
      setIsRendering(false);
      return;
    }
    if (!activeSource.trim()) {
      setRenderedSvg("");
      setRenderError("");
      setIsRendering(false);
      return;
    }

    let cancelled = false;
    setIsRendering(true);

    async function renderMermaid(): Promise<void> {
      try {
        const mermaid = (await import("mermaid")).default;
        if (cancelled) return;
        mermaid.initialize({
          startOnLoad: false,
          theme: "default",
          securityLevel: "strict",
          // Labels must be plain SVG <text>: the rendered markup passes
          // through sanitizeSvg, which drops <foreignObject> (mXSS vector).
          htmlLabels: false,
          flowchart: { htmlLabels: false },
        });
        const id = `diagram-mermaid-${diagramId}-${Date.now()}`;
        const { svg } = await mermaid.render(id, activeSource);
        if (!cancelled) {
          setRenderedSvg(svg);
          setRenderError("");
        }
      } catch (err) {
        if (cancelled) return;
        setRenderedSvg("");
        setRenderError(err instanceof Error ? err.message : String(err));
      } finally {
        if (!cancelled) setIsRendering(false);
      }
    }

    void renderMermaid();
    return () => {
      cancelled = true;
    };
  }, [canRenderVisual, viewMode, activeSource, diagramId]);

  const handleSave = async (): Promise<void> => {
    if (!detail?.payload_format) return;
    try {
      await saveContent(editContent);
      setIsEditing(false);
      await onChanged();
    } catch {
      // Error surfaced via saveError from the mutation.
    }
  };

  const handleDelete = async (): Promise<void> => {
    try {
      setDeleteError(null);
      await deleteDiagram();
      await onChanged();
      onBack();
    } catch (err) {
      console.error("Failed to delete diagram", err);
      setDeleteError(
        toUserErrorMessage(err, t) || t("diagrams.deleteFailed", "Failed to delete diagram.")
      );
    }
  };

  const confirmDelete = (): void => {
    setShowDeleteConfirm(false);
    void handleDelete();
  };

  if (isLoading) {
    return <p>{t("loading", "Loading...")}</p>;
  }

  if (!detail) {
    // Issue #2299: the pane was a bare <p> with no heading at all. It stays at
    // h2 (the ArtifactNotFound default): `/diagrams/:id` is a split view whose
    // <PageHeader> already renders the screen's single <h1> (DiagramView.tsx
    // PageHeader), so an h1 here would break the "exactly one h1" invariant.
    return <ArtifactNotFound backTo="/diagrams" />;
  }

  return (
    <div className={styles.detailPane}>
      <div className={styles.main} ref={detailScrollRef}>
        {/* Spec §5.1 #1: the skip link is the first focusable element of the
            detail area and the only way into the inspector that does not
            require walking the detail first (#1762 M7). */}
        <a
          href="#inspector-heading"
          className={`btn-ghost ${styles.inspectorSkipLink}`}
          data-testid="inspector-skip-link"
          onClick={(event) => {
            event.preventDefault();
            focusInspectorHeading();
          }}
        >
          {t("sidebar.inspector.skipLink", "Direkt zum Inspektor")}
        </a>
        <h2 className={styles.title}>{detail.name}</h2>

        <div className={styles.metaRow}>
          <span>
            {t("diagrams.type", "Type")}: {detail.diagram_type}
          </span>
          <span>·</span>
          <span>{detail.payload_format ?? "?"}</span>
          {detail.version_number !== null && (
            <>
              <span>·</span>
              {/* issue #947: the rendered version label needs its own testid so
                  E2E can assert the *persisted* version number instead of
                  substring-matching the whole page HTML (which also contains the
                  diagram source — a false-negative trap). */}
              <span data-testid="diagram-version-label">
                v{diagramVersionLabel(detail.version_number)}
              </span>
            </>
          )}
        </div>

        {detail.description && <p className={styles.description}>{detail.description}</p>}

        {/* REQ-173: WorkflowEngine-driven status editor for the diagram. */}
        {diagramId && (
          <div className={styles.workflowSlot}>
            <WorkflowStatusEditor
              artifactType="diagram"
              artifactId={diagramId}
              currentStatus={detail.status ?? undefined}
              disabled={isSaving}
              onTransitionComplete={onChanged}
            />
          </div>
        )}

        <div className={styles.actions}>
          {/* D4: for formats with a fullscreen editor the primary action
              navigates there instead of turning this pane into a form. */}
          {editorRoute ? (
            <button
              type="button"
              data-testid="diagram-open-editor-btn"
              onClick={() => navigate(editorRoute)}
              className={`btn-primary ${styles.formPrimaryButton}`}
            >
              {t("diagrams.openEditor", "Open editor")}
            </button>
          ) : !isEditing ? (
            <button
              type="button"
              data-testid="diagram-edit-btn"
              onClick={() => {
                setIsEditing(true);
                setViewMode("code");
              }}
              className={`btn-primary ${styles.formPrimaryButton}`}
            >
              {t("diagrams.edit", "Edit Source")}
            </button>
          ) : (
            <>
              <button
                type="button"
                data-testid="diagram-save-btn"
                onClick={() => void handleSave()}
                disabled={isSaving}
                className={`btn-primary ${styles.formPrimaryButton} ${
                  isSaving ? styles.formPrimaryButtonDisabled : styles.formPrimaryButtonEnabled
                }`}
              >
                {isSaving ? t("actions.saving", "Saving...") : t("actions.save", "Save")}
              </button>
              <button
                type="button"
                onClick={() => {
                  setIsEditing(false);
                  setEditContent(detail.content ?? "");
                  resetSaveError();
                }}
                className={`btn-secondary ${styles.formCancelButton}`}
              >
                {t("actions.cancel", "Cancel")}
              </button>
            </>
          )}
          <button
            type="button"
            data-testid="diagram-delete-btn"
            onClick={() => setShowDeleteConfirm(true)}
            className={`btn-danger ${styles.formDangerButton}`}
          >
            {t("diagrams.delete", "Delete")}
          </button>
        </div>

        {saveError && (
          <p role="alert" data-testid="diagram-detail-error" className={styles.saveError}>
            {saveError}
          </p>
        )}

        {deleteError && (
          <p role="alert" data-testid="diagram-delete-error" className={styles.saveError}>
            {deleteError}
          </p>
        )}

        {/* GH-353 Task 9: node_graph diagrams show the read-only React Flow
            preview; editing happens on the fullscreen /diagrams/:id/graph route. */}
        {isNodeGraph ? (
          <div data-testid="diagram-node-graph-section" className={styles.previewBox}>
            {nodeGraphError ? (
              <p
                role="alert"
                data-testid="diagram-node-graph-error"
                className={styles.previewError}
              >
                {nodeGraphError}
              </p>
            ) : nodeGraphPayload ? (
              // C1 (final review): GraphCanvas needs React-Flow-shaped nodes
              // (data.node.label, type="graphNode"/"graphEdge") — passing the
              // raw domain NodeGraphPayload.nodes/edges directly both fails
              // `tsc` (GraphCanvasProps expects GraphFlowNode[]/GraphFlowEdge[])
              // and, even where a loose type let it through, renders unlabeled
              // default nodes because React Flow finds no NODE_TYPES/EDGE_TYPES
              // match for a raw domain object.
              <GraphCanvas
                nodes={payloadToFlowNodes(nodeGraphPayload)}
                edges={payloadToFlowEdges(nodeGraphPayload)}
                isLoading={false}
                error={null}
                selection={{ kind: "none" }}
                onSelect={() => {}}
                editMode={false}
                elementsSelectable={false}
                onConnectNodes={() => {}}
                onRenameNode={() => {}}
                onNodeDragStop={() => {}}
                onDeleteSelection={() => {}}
                onAddNode={() => {}}
                onAutoLayout={() => {}}
              />
            ) : (
              <p className={styles.previewEmpty}>{t("diagrams.emptySource", "(no source)")}</p>
            )}
          </div>
        ) : isCanvas ? (
          <div data-testid="diagram-canvas-section" className={styles.previewBox}>
            {isCanvasLoading ? (
              <p role="status">{t("loading", "Loading...")}</p>
            ) : canvasSvg ? (
              <div
                data-testid="diagram-canvas-svg"
                dangerouslySetInnerHTML={{ __html: safeCanvasSvg }}
              />
            ) : (
              <p className={styles.previewEmpty}>
                {t("diagrams.emptyCanvas", "This canvas is still empty.")}
              </p>
            )}
          </div>
        ) : (
          <>
            {canRenderVisual && (
              <div
                role="group"
                aria-label={t("diagrams.viewMode", "View mode")}
                className={styles.viewModeRow}
              >
                <button
                  type="button"
                  data-testid="diagram-viewmode-code-btn"
                  aria-pressed={viewMode === "code"}
                  onClick={() => setViewMode("code")}
                  className={`btn-tab ${styles.viewModeButton} ${
                    viewMode === "code"
                      ? styles.viewModeButtonActive
                      : styles.viewModeButtonInactive
                  }`}
                >
                  {t("diagrams.viewModeLabels.code", "Code")}
                </button>
                <button
                  type="button"
                  data-testid="diagram-viewmode-visual-btn"
                  aria-pressed={viewMode === "visual"}
                  onClick={() => setViewMode("visual")}
                  className={`btn-tab ${styles.viewModeButton} ${
                    viewMode === "visual"
                      ? styles.viewModeButtonActive
                      : styles.viewModeButtonInactive
                  }`}
                >
                  {t("diagrams.viewModeLabels.visual", "Visual")}
                </button>
              </div>
            )}
            {canRenderVisual && viewMode === "visual" ? (
              <div data-testid="diagram-visual-preview" className={styles.previewBox}>
                {isRendering ? (
                  <p role="status" data-testid="diagram-visual-loading">
                    {t("loading", "Loading...")}
                  </p>
                ) : renderError ? (
                  <p
                    role="alert"
                    data-testid="diagram-visual-error"
                    className={styles.previewError}
                  >
                    {renderError}
                  </p>
                ) : renderedSvg ? (
                  <div
                    data-testid="diagram-visual-svg"
                    dangerouslySetInnerHTML={{ __html: safeRenderedSvg }}
                  />
                ) : (
                  <p className={styles.previewEmpty}>{t("diagrams.emptySource", "(no source)")}</p>
                )}
              </div>
            ) : isEditing ? (
              <label className={styles.sourceLabel}>
                <span className={styles.sourceLabelText}>{t("diagrams.source", "Source")}</span>
                <textarea
                  data-testid="diagram-source-textarea"
                  value={editContent}
                  onChange={(e) => setEditContent(e.target.value)}
                  rows={18}
                  className={styles.sourceTextarea}
                />
              </label>
            ) : (
              <pre data-testid="diagram-source-preview" className={styles.sourcePreview}>
                {detail.content || t("diagrams.emptySource", "(no source)")}
              </pre>
            )}
          </>
        )}
      </div>

      {/* #1762/M7: the shared tabbed shell is the right column (REQ-L1-095).
          #1763: `diagramId` stays the entity id for versions/diff; the
          backing Artifact UUID (`detail.artifact_id`, #1374 — or its
          `global_uuid` alias) is what the comments route accepts. A legacy
          diagram without either gets three tabs (spec §4.3). */}
      <InspectorShell
        kind="diagram"
        entityId={diagramId}
        artifactPk={detail.artifact_id ?? detail.global_uuid ?? null}
        currentVersion={currentVersion}
        coveredRef={detailScrollRef}
      />

      {showDeleteConfirm && (
        <ConfirmDialog
          title={t("diagrams.deleteConfirmTitle", "Delete diagram?")}
          message={t("diagrams.deleteConfirm", "Really delete this diagram?")}
          confirmLabel={t("diagrams.delete", "Delete")}
          onConfirm={confirmDelete}
          onCancel={() => setShowDeleteConfirm(false)}
          testId="diagram-delete-confirm"
        />
      )}
    </div>
  );
}
