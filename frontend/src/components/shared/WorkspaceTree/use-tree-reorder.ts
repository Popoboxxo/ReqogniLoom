/**
 * WorkspaceTree — optimistic reorder / group-membership moves.
 *
 * Decomposed out of `workspace-tree.tsx` (code-health pass). This hook is the
 * single entry point for every move gesture (drag & drop, Alt+↑/↓, the
 * "Move…" dialog): it applies the optimistic order, forwards the move, rolls
 * the prediction back on rejection and announces the outcome.
 *
 * Behaviour is unchanged.
 */

import {
  useCallback,
  useMemo,
  useState,
  type Dispatch,
  type SetStateAction,
} from 'react';
import type { TFunction } from 'i18next';
import { extractApiErrorMessage } from '../../../api/client';
import type { TreeGroupDropOptions } from './tree-drag';
import {
  artifactNodeId,
  groupFolderNodeId,
  resolveGroupReorderAfterId,
  type WorkspaceTreeGroup,
} from './tree-groups';
import {
  orderedSiblingIds,
  predictReorder,
  resolveStepTarget,
  type TreeStepDirection,
} from './tree-reorder';
import { describeMoveTarget } from './workspace-tree.logic';
import type { WorkspaceTreeNode } from './workspace-tree';

export interface TreeReorderOptions {
  /** The caller's node list (the optimistic prediction is pinned to it). */
  nodes: WorkspaceTreeNode[];
  groupsValue: WorkspaceTreeGroup[] | null;
  groups: WorkspaceTreeGroup[] | undefined;
  /** The plain (or group-view) node list before the optimistic override. */
  displayNodes: WorkspaceTreeNode[];
  onReorder?: (
    id: string,
    newParentId: string | null,
    afterId: string | null | undefined,
  ) => Promise<void>;
  onReorderGroupMember?: (
    groupId: string,
    id: string,
    afterId: string | null | undefined,
  ) => Promise<void>;
  onAddToGroup?: (groupId: string, nodeId: string) => Promise<void>;
  /** Surfaces a rejected move (the tree's single error surface). */
  showTreeError: (message: string) => void;
  t: TFunction;
}

export interface TreeReorderState {
  /**
   * The node list actually rendered: the optimistic prediction while it is
   * still pinned to the current props, `displayNodes` otherwise.
   */
  renderedNodes: WorkspaceTreeNode[];
  /**
   * Applies a positional move optimistically, forwards it and rolls back on
   * failure. Returns whether the move was forwarded (i.e. was not a no-op).
   */
  forwardReorder: (
    nodeId: string,
    newParentId: string | null,
    afterId: string | null | undefined,
  ) => boolean;
  /** Alt+↑ / Alt+↓: one step inside the current sibling block. */
  stepReorder: (nodeId: string, direction: TreeStepDirection) => void;
  handleAddToGroup: (groupId: string, nodeId: string) => void;
  /** Drag wiring for memberships, only when the consumer offers the add. */
  groupDrop: TreeGroupDropOptions | undefined;
  /** Text of the tree's polite live region. */
  moveAnnouncement: string;
  setMoveAnnouncement: Dispatch<SetStateAction<string>>;
}

export interface PendingReorder {
  base: WorkspaceTreeNode[];
  baseGroups: WorkspaceTreeGroup[] | null;
  nodes: WorkspaceTreeNode[];
}

export function useTreeReorder({
  nodes,
  groupsValue,
  groups,
  displayNodes,
  onReorder,
  onReorderGroupMember,
  onAddToGroup,
  showTreeError,
  t,
}: TreeReorderOptions): TreeReorderState {
  // P1 Task 1.7: optimistic order. `base` pins the prediction to the exact
  // `nodes` array it was derived from, so the first prop update after a
  // successful move (the caller's refetch) discards it automatically.
  // `baseGroups` does the same for the group view.
  const [pendingReorder, setPendingReorder] = useState<PendingReorder | null>(
    null,
  );
  // H-1: text of the polite live region that announces a successful move.
  const [moveAnnouncement, setMoveAnnouncement] = useState('');

  // A pending prediction was derived from exactly this list, so it replaces it
  // wholesale (never re-wrapped by `buildGroupNodes`).
  const renderedNodes =
    pendingReorder &&
    pendingReorder.base === nodes &&
    pendingReorder.baseGroups === groupsValue
      ? pendingReorder.nodes
      : displayNodes;

  /**
   * P1 Task 1.7: applies a positional move optimistically, forwards it to the
   * caller and rolls the prediction back if the request fails.
   *
   * This is the single entry point for the drag drop, the Alt+↑/↓ step and the
   * "Move…" dialog, so all three share the same no-op/cycle guards (they live
   * in `predictReorder`) and the same error handling.
   */
  const forwardReorder = useCallback(
    (
      nodeId: string,
      newParentId: string | null,
      afterId: string | null | undefined,
    ): boolean => {
      const moved = renderedNodes.find((node) => node.id === nodeId);

      // P4.4: a workflow-locked artifact is position/parent read-only. This is
      // the single entry point of all three move gestures (drop, Alt+↑/↓ and
      // "Move…"), so the guard here keeps them consistent; the backend still
      // answers 409 for anything that bypasses the UI.
      if (moved?.locked) return false;

      // P6 Task 6.3: a member clone reorders *inside its group* — its order is
      // the membership `sort_key`, never the artifact hierarchy. Dropping it
      // on another group or out of the tree is not a group move and is
      // swallowed here rather than silently reparenting the artifact.
      if (moved?.groupId) {
        if (moved.isGroupFolder) return false;
        if (!onReorderGroupMember) return false;
        const groupId = moved.groupId;
        const folderId = groupFolderNodeId(groupId);
        let afterCloneId = afterId;

        if (newParentId === null) return false;
        if (newParentId !== folderId) {
          const target = renderedNodes.find(
            (node) => node.id === newParentId,
          );
          // "inside" a member has no meaning for a flat group order; read it
          // as "directly behind that member" so the gesture still does the
          // obvious thing.
          if (!target || target.groupId !== groupId) return false;
          afterCloneId = newParentId;
        }

        const predicted = predictReorder(
          renderedNodes,
          nodeId,
          folderId,
          afterCloneId,
        );
        if (!predicted) return false;

        setPendingReorder({
          base: nodes,
          baseGroups: groupsValue,
          nodes: predicted,
        });

        const movedMemberId = moved.sourceNodeId ?? moved.id;
        const afterMemberId = resolveGroupReorderAfterId(
          renderedNodes,
          afterCloneId,
        );
        const position =
          orderedSiblingIds(predicted, folderId).indexOf(nodeId) + 1;
        setMoveAnnouncement(
          t('editor.reorderDone', {
            name: describeMoveTarget(moved, t('editor.moveNodeRoot')),
            position,
          }),
        );

        void (async (): Promise<void> => {
          try {
            await onReorderGroupMember(
              groupId,
              movedMemberId,
              afterMemberId,
            );
          } catch (err: unknown) {
            setPendingReorder(null);
            showTreeError(
              extractApiErrorMessage(err) ?? t('editor.reorderFailed'),
            );
          }
        })();
        return true;
      }

      if (!onReorder) return false;
      // P6: a synthetic group folder is not an artifact — an artifact move can
      // never target it.
      if (
        newParentId !== null &&
        renderedNodes.some(
          (node) => node.id === newParentId && node.isGroupFolder,
        )
      ) {
        return false;
      }
      const predicted = predictReorder(
        renderedNodes,
        nodeId,
        newParentId,
        afterId,
      );
      if (!predicted) return false;

      setPendingReorder({
        base: nodes,
        baseGroups: groupsValue,
        nodes: predicted,
      });

      // Announce the move with its 1-based position in the new sibling block:
      // a repeated move of the same node produces a different text, which the
      // single live region below needs in order to re-announce (F-01).
      const position =
        orderedSiblingIds(predicted, newParentId).indexOf(nodeId) + 1;
      setMoveAnnouncement(
        t('editor.reorderDone', {
          name: describeMoveTarget(moved, t('editor.moveNodeRoot')),
          position,
        }),
      );

      void (async (): Promise<void> => {
        try {
          await onReorder(nodeId, newParentId, afterId);
        } catch (err: unknown) {
          setPendingReorder(null);
          showTreeError(
            extractApiErrorMessage(err) ?? t('editor.reorderFailed'),
          );
        }
      })();
      return true;
    },
    [
      nodes,
      groupsValue,
      onReorder,
      onReorderGroupMember,
      renderedNodes,
      showTreeError,
      t,
    ],
  );

  /**
   * G3 (spec §4.5.4/6): applies a membership add and reports the outcome.
   *
   * The classification — "a non-member was dropped on a group folder" — already
   * happened in `classifyTreeDrop`; this is the only place that forwards it, so
   * the tree keeps a single error surface and a single live region for every
   * drag gesture.
   */
  const handleAddToGroup = useCallback(
    (groupId: string, nodeId: string): void => {
      if (!onAddToGroup) return;
      const moved = renderedNodes.find(
        (node) => artifactNodeId(node) === nodeId,
      );
      const groupTitle =
        groups?.find((candidate) => candidate.id === groupId)?.title ?? '';
      void (async (): Promise<void> => {
        try {
          await onAddToGroup(groupId, nodeId);
          setMoveAnnouncement(
            t('editor.groupAddDone', {
              name: describeMoveTarget(moved, t('editor.moveNodeRoot')),
              group: groupTitle,
            }),
          );
        } catch (err: unknown) {
          showTreeError(
            extractApiErrorMessage(err) ?? t('editor.groupAddFailed'),
          );
        }
      })();
    },
    [groups, onAddToGroup, renderedNodes, showTreeError, t],
  );

  /**
   * G3: `useTreeDrag` only gets the group wiring when the consumer actually
   * offers a membership add — without it the drag state machine is exactly the
   * one every pre-G3 consumer had.
   */
  const groupDrop = useMemo(
    () =>
      onAddToGroup && groups
        ? { groups, onAddToGroup: handleAddToGroup }
        : undefined,
    [groups, handleAddToGroup, onAddToGroup],
  );

  /** Alt+↑ / Alt+↓: one step inside the current sibling block. */
  const stepReorder = useCallback(
    (nodeId: string, direction: TreeStepDirection): void => {
      if (!onReorder) return;
      const target = resolveStepTarget(renderedNodes, nodeId, direction);
      if (!target) return;
      forwardReorder(nodeId, target.newParentId, target.afterId);
    },
    [forwardReorder, onReorder, renderedNodes],
  );

  return {
    renderedNodes,
    forwardReorder,
    stepReorder,
    handleAddToGroup,
    groupDrop,
    moveAnnouncement,
    setMoveAnnouncement,
  };
}
