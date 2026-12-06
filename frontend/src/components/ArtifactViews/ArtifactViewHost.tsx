/**
 * REQ-219 (#2214) — resolve a mode descriptor into a layout.
 *
 * The host is deliberately thin and mode-agnostic: it reads the descriptor's
 * `layout` and `selection` and mounts exactly one of the two documented
 * surfaces:
 *
 *  - `layout: "full"` → `SplitView detail={null}` (the documented full-width
 *    contract of UI_KONZEPT §6.2 — no second layout engine, #2212);
 *  - `layout: "split"` → the normal list/detail split.
 *
 * `selection: "overlay"` additionally mounts the detail as the existing
 * `<Dialog>` primitive (focus trap, Escape, focus return), so opening a row in
 * a full-width mode never changes that mode's width. A page that adds a mode
 * never edits this component: the descriptor decides.
 */

import type { ReactNode } from "react";
import { useTranslation } from "react-i18next";

import type { AttributeItemType } from "../../api/attribute-definitions";
import { Dialog } from "../shared/Dialog";
import { SplitView } from "../SplitView/SplitView";
import styles from "./ArtifactViews.module.css";
import type { ViewModeDescriptor } from "./types";

export interface ArtifactViewHostProps {
  itemType: AttributeItemType;
  /** The resolved active descriptor. */
  mode: ViewModeDescriptor;
  /** The page's artifact list (content of `layout: "split"`). */
  list: ReactNode;
  /** The page's detail surface. `null` = nothing selected. */
  detail: ReactNode | null;
  /** Identity of the selected artifact (SplitView mobile state). */
  detailKey?: string | null;
  moduleType?: string;
  treeWidth?: number;
  defaultTreeWidth?: number;
  onTreeWidthChange?: (width: number) => void;
  ratio?: [number, number];
  minWidths?: [number, number];
  /** Row-click in a full-width mode: open the detail as the overlay. */
  onOpenRow?: (id: string) => void;
  /** Overlay dismissal: closes the detail selection. */
  onCloseOverlay?: () => void;
  /** Accessible name of the overlay dialog; defaults to the generic title. */
  overlayTitle?: string;
}

export function ArtifactViewHost({
  itemType,
  mode,
  list,
  detail,
  detailKey,
  moduleType,
  treeWidth,
  defaultTreeWidth,
  onTreeWidthChange,
  ratio,
  minWidths,
  onOpenRow,
  onCloseOverlay,
  overlayTitle,
}: ArtifactViewHostProps): JSX.Element {
  const { t } = useTranslation();

  const isFullWidth = mode.layout === "full";
  const content = mode.render
    ? mode.render({ itemType, list, detail, onOpenRow })
    : list;

  const overlayOpen =
    isFullWidth && mode.selection === "overlay" && detail !== null && detail !== undefined;

  return (
    <>
      <SplitView
        moduleType={moduleType}
        detailOwnScroll
        detailKey={detailKey ?? null}
        treeWidth={treeWidth}
        onTreeWidthChange={onTreeWidthChange}
        defaultTreeWidth={defaultTreeWidth}
        list={
          isFullWidth ? (
            <div className={styles.panel} data-testid={`view-mode-panel-${mode.id}`}>
              {content}
            </div>
          ) : (
            content
          )
        }
        detail={isFullWidth ? null : mode.selection === "pane" ? detail : null}
        ratio={ratio}
        minWidths={minWidths}
      />
      {overlayOpen && (
        <Dialog
          title={overlayTitle || t("viewModes.overlayTitle")}
          onClose={() => onCloseOverlay?.()}
          size="lg"
          testId="view-mode-overlay"
        >
          {detail}
        </Dialog>
      )}
    </>
  );
}
