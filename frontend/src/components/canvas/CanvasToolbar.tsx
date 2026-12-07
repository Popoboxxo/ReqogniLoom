/**
 * ARCH-L1-001 ReactFrontend — CanvasEditor toolbar (COMP-RF-005 Canvas).
 *
 * leaf_id: COMP-RF-005 (CanvasEditor)
 * req_id:  REQ-L1-056, REQ-L2-CV-001..004, REQ-L2-DS-006,
 *          REQ-050 (Container/Presenter decomposition)
 *
 * Extracted verbatim from CanvasEditor's render. The rendered DOM (classes,
 * `data-testid` attributes, ordering) is unchanged — `CanvasEditor.test.tsx` and
 * `CanvasEditor.tools.test.tsx` query those test ids directly.
 */

import type { CSSProperties, Dispatch, SetStateAction } from "react";
import { useTranslation } from "react-i18next";
import type { CanvasTool } from "../../types";
import styles from "../../styles/components/CanvasEditor.module.css";
import { ICONS } from "./canvas-icons";
import type { LineStyle } from "./use-canvas-tool-settings";
import type { CanvasSaveStatus } from "./use-canvas-autosave";

/**
 * Swatch fill for the `strokeColors`/`fillColors` palettes (#876, Etappe 7
 * batch 3). The palettes stay in `CanvasEditor` because their literal hex
 * values are a documented Fabric.js exception in the colour ratchets.
 *
 * A genuinely per-instance runtime colour: the value comes from the palette
 * array at render time and cannot be a static class, so it stays on the `style`
 * prop as a hoisted identifier (the rule does not flag `style={identifier}`).
 * Mirrors the Etappe 5 `MetricsDashboard.helpToggleStyle` precedent.
 *
 * The `data-testid` still derives from the raw hex (`canvas-color-<hex>`), so
 * the swatch identity used by `CanvasEditor.tools.test.tsx` is unchanged. A
 * CSS-variable override was rejected: it would have to inject `--swatch-bg`
 * per button and move the colour out of `background`, risking exactly that
 * test-id/attribute contract for no benefit.
 *
 * `transparent` is passed through verbatim — the fill swatch loop omits the
 * style entirely in that case (`.swatchTransparent` supplies the slash
 * overlay), which the call site mirrors by only calling this factory for
 * non-transparent entries.
 */
function swatchStyle(background: string): CSSProperties {
  return { background };
}

export interface CanvasToolbarProps {
  activeTool: CanvasTool;
  setActiveTool: Dispatch<SetStateAction<CanvasTool>>;
  /** Stroke swatch palette (literal hex; Fabric.js rejects CSS variables). */
  strokeColors: readonly string[];
  color: string;
  setColor: Dispatch<SetStateAction<string>>;
  /** Fill swatch palette, `transparent` first. */
  fillColors: readonly string[];
  fillColor: string;
  setFillColor: Dispatch<SetStateAction<string>>;
  lineStyle: LineStyle;
  setLineStyle: Dispatch<SetStateAction<LineStyle>>;
  strokeWidth: number;
  setStrokeWidth: Dispatch<SetStateAction<number>>;
  snapEnabled: boolean;
  setSnapEnabled: Dispatch<SetStateAction<boolean>>;
  zoom: number;
  onZoomIn: () => void;
  onZoomOut: () => void;
  onZoomFit: () => void;
  onUndo: () => void;
  onRedo: () => void;
  canUndo: boolean;
  canRedo: boolean;
  isDirty: boolean;
  saveStatus: CanvasSaveStatus;
  onSave: () => void;
}

export function CanvasToolbar({
  activeTool,
  setActiveTool,
  strokeColors,
  color,
  setColor,
  fillColors,
  fillColor,
  setFillColor,
  lineStyle,
  setLineStyle,
  strokeWidth,
  setStrokeWidth,
  snapEnabled,
  setSnapEnabled,
  zoom,
  onZoomIn,
  onZoomOut,
  onZoomFit,
  onUndo,
  onRedo,
  canUndo,
  canRedo,
  isDirty,
  saveStatus,
  onSave,
}: CanvasToolbarProps): JSX.Element {
  const { t } = useTranslation();

  const toolButton = (
    tool: CanvasTool,
    icon: JSX.Element,
    label: string,
    extraClass = ""
  ): JSX.Element => (
    <button
      type="button"
      data-testid={`canvas-tool-${tool}`}
      className={`btn-icon ${styles.toolButton} ${extraClass} ${activeTool === tool ? styles.toolButtonActive : ""}`}
      onClick={() => setActiveTool(tool)}
      title={label}
      aria-label={label}
      aria-pressed={activeTool === tool}
    >
      {icon}
    </button>
  );

  return (
    <div className={styles.toolbar} data-testid="canvas-toolbar">
      <div className={styles.toolGroup}>
        {toolButton("select", ICONS.select, t("canvas.toolbar.select", "Select / Move"))}
        {toolButton("pen", ICONS.pen, t("canvas.toolbar.pen", "Pen"))}
        {toolButton("eraser", ICONS.eraser, t("canvas.toolbar.eraser", "Eraser"))}
      </div>

      {/* Shape / text tools (REQ-L2-CV-001..003) */}
      <div className={styles.toolGroup}>
        {toolButton("rect", ICONS.rect, t("canvas.toolbar.rect"), styles.shapeTool)}
        {toolButton("ellipse", ICONS.ellipse, t("canvas.toolbar.ellipse"), styles.shapeTool)}
        {toolButton("text", ICONS.text, t("canvas.toolbar.text"), styles.shapeTool)}
      </div>

      {/* Trace / connector tool (REQ-L2-CV-004): drag from node to node */}
      <div className={styles.toolGroup}>
        {toolButton(
          "connector",
          ICONS.connector,
          t("canvas.toolbar.connector"),
          styles.shapeTool
        )}
        <button
          type="button"
          data-testid="canvas-line-style"
          className={`btn-icon ${styles.toolButton}`}
          onClick={() => setLineStyle((s) => (s === "solid" ? "dashed" : "solid"))}
          title={t("canvas.toolbar.lineStyle")}
          aria-label={t("canvas.toolbar.lineStyle")}
          aria-pressed={lineStyle === "dashed"}
        >
          {lineStyle === "dashed" ? ICONS.dashed : ICONS.solid}
        </button>
      </div>

      {/* Stroke color + fill */}
      <div className={styles.toolGroup}>
        <input
          type="color"
          data-testid="canvas-color-picker"
          className={styles.colorPicker}
          value={color}
          onChange={(e) => setColor(e.target.value)}
          title={t("canvas.toolbar.color", "Stroke color")}
          aria-label={t("canvas.toolbar.color", "Stroke color")}
        />
        {strokeColors.map((c) => (
          <button
            key={c}
            type="button"
            data-testid={`canvas-color-${c.replace("#", "")}`}
            className={`btn-icon ${styles.swatch} ${color === c ? styles.swatchActive : ""}`}
            style={swatchStyle(c)}
            onClick={() => setColor(c)}
            title={`Stroke ${c}`}
            aria-label={`Color ${c}`}
          />
        ))}
      </div>

      <div className={styles.toolGroup}>
        <span className={styles.groupLabel}>{t("canvas.toolbar.fill")}</span>
        {fillColors.map((c) => (
          <button
            key={c}
            type="button"
            data-testid={`canvas-fill-${c.replace("#", "")}`}
            className={`btn-icon ${styles.swatch} ${c === "transparent" ? styles.swatchTransparent : ""} ${
              fillColor === c ? styles.swatchActive : ""
            }`}
            style={c === "transparent" ? undefined : { background: c }}
            onClick={() => setFillColor(c)}
            title={c === "transparent" ? t("canvas.toolbar.noFill") : `Fill ${c}`}
            aria-label={`Fill ${c}`}
          />
        ))}
      </div>

      {/* Stroke width */}
      <div className={styles.toolGroup}>
        <input
          type="range"
          data-testid="canvas-width-slider"
          className={styles.widthSlider}
          min={1}
          max={20}
          value={strokeWidth}
          onChange={(e) => setStrokeWidth(Number(e.target.value))}
          title={t("canvas.toolbar.width", "Stroke width")}
          aria-label={t("canvas.toolbar.width", "Stroke width")}
        />
        <span className={styles.widthLabel} data-testid="canvas-width-label">
          {strokeWidth}px
        </span>
      </div>

      {/* Grid snap + zoom */}
      <div className={styles.toolGroup}>
        <button
          type="button"
          data-testid="canvas-snap-toggle"
          className={`btn-icon ${styles.toolButton} ${snapEnabled ? styles.toolButtonActive : ""}`}
          onClick={() => setSnapEnabled((v) => !v)}
          title={t("canvas.toolbar.snap")}
          aria-label={t("canvas.toolbar.snap")}
          aria-pressed={snapEnabled}
        >
          {ICONS.grid}
        </button>
        <button
          type="button"
          data-testid="canvas-zoom-out"
          className={`btn-icon ${styles.toolButton}`}
          onClick={onZoomOut}
          title={t("canvas.toolbar.zoomOut")}
          aria-label={t("canvas.toolbar.zoomOut")}
        >
          {ICONS.zoomOut}
        </button>
        <span className={styles.zoomLabel} data-testid="canvas-zoom-label">
          {Math.round(zoom * 100)}%
        </span>
        <button
          type="button"
          data-testid="canvas-zoom-in"
          className={`btn-icon ${styles.toolButton}`}
          onClick={onZoomIn}
          title={t("canvas.toolbar.zoomIn")}
          aria-label={t("canvas.toolbar.zoomIn")}
        >
          {ICONS.zoomIn}
        </button>
        <button
          type="button"
          data-testid="canvas-zoom-fit"
          className={`btn-icon ${styles.toolButton}`}
          onClick={onZoomFit}
          title={t("canvas.toolbar.zoomFit")}
          aria-label={t("canvas.toolbar.zoomFit")}
        >
          {ICONS.fit}
        </button>
      </div>

      {/* Undo / Redo */}
      <div className={styles.toolGroup}>
        <button
          type="button"
          data-testid="canvas-undo"
          className={`btn-icon ${styles.toolButton}`}
          onClick={onUndo}
          disabled={!canUndo}
          title={t("canvas.toolbar.undo", "Undo (Ctrl+Z)")}
          aria-label={t("canvas.toolbar.undo", "Undo")}
        >
          {ICONS.undo}
        </button>
        <button
          type="button"
          data-testid="canvas-redo"
          className={`btn-icon ${styles.toolButton}`}
          onClick={onRedo}
          disabled={!canRedo}
          title={t("canvas.toolbar.redo", "Redo (Ctrl+Y)")}
          aria-label={t("canvas.toolbar.redo", "Redo")}
        >
          {ICONS.redo}
        </button>
      </div>

      {/* Manual save */}
      <button
        type="button"
        data-testid="canvas-save-btn"
        className={`btn-primary ${styles.saveButton}`}
        onClick={onSave}
        disabled={!isDirty || saveStatus === "saving"}
        title={t("canvas.toolbar.save", "Save")}
        aria-label={t("canvas.toolbar.save", "Save")}
      >
        {saveStatus === "saving"
          ? t("actions.saving", "Saving...")
          : t("actions.save", "Save")}
      </button>
    </div>
  );
}
