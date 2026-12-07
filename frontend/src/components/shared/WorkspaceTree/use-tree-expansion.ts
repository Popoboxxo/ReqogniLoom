/**
 * WorkspaceTree — expand/collapse state, persistence and selection reveal.
 *
 * Decomposed out of `workspace-tree.tsx` (code-health pass). The hook owns:
 *   - the local `expanded` set and its optional persistence via
 *     `WorkspaceTreeStateProvider` (issue #665),
 *   - the one-time auto-expand of the roots (design doc §7 step 1),
 *   - revealing a selection made outside the tree (issue #665),
 *   - the "selection is hidden in here" ancestor marker (issue #668),
 *   - opening the synthetic group folders of the group view (P6).
 *
 * Behaviour is unchanged; the effects keep their original relative order
 * (auto-expand before reveal), which the reveal logic depends on.
 */

import {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  type Dispatch,
  type MutableRefObject,
  type SetStateAction,
} from 'react';
import { useWorkspaceTreeState } from '../../../context/WorkspaceTreeStateContext';
import { collectAncestorIds } from './tree-hierarchy';
import { groupFolderNodeId, type WorkspaceTreeGroup } from './tree-groups';
import type { InternalNode } from './workspace-tree.logic';
import type { WorkspaceTreeNode } from './workspace-tree';

export interface TreeExpansionOptions {
  /** Internal hierarchy built from the rendered nodes. */
  tree: InternalNode[];
  renderedNodes: WorkspaceTreeNode[];
  selectedId?: string;
  stateKey?: string;
  groups: WorkspaceTreeGroup[] | undefined;
  groupViewActive: boolean;
  /** Active search filter, or null when no query is running. */
  visibleIds: Set<string> | null;
  onToggle?: (id: string) => void;
}

export interface TreeExpansionState {
  expanded: Set<string>;
  setExpanded: Dispatch<SetStateAction<Set<string>>>;
  toggleExpand: (id: string) => void;
  /** Ancestors of the selection, used to mark collapsed rows (#668). */
  selectedAncestorIds: Set<string>;
  /** Set by the reveal effect; consumed by the scroll-into-view effect. */
  pendingRevealScrollRef: MutableRefObject<string | null>;
  /**
   * Re-arms the one-time group-folder expansion. The component calls this
   * when the "show groups" toggle is switched on again.
   */
  resetGroupFoldersExpansion: () => void;
}

/**
 * Ancestors of `selectedId` in the rendered list.
 *
 * P6: a grouped requirement only exists as a clone of its own node, so the
 * folder of a grouped selection counts as an ancestor too.
 */
function collectSelectionAncestors(
  nodes: WorkspaceTreeNode[],
  selectedId: string,
): Set<string> {
  const ancestors = new Set(collectAncestorIds(nodes, selectedId));
  for (const node of nodes) {
    if (node.sourceNodeId === selectedId && node.parentId) {
      ancestors.add(node.parentId);
    }
  }
  return ancestors;
}

export function useTreeExpansion({
  tree,
  renderedNodes,
  selectedId,
  stateKey,
  groups,
  groupViewActive,
  visibleIds,
  onToggle,
}: TreeExpansionOptions): TreeExpansionState {
  // Issue #665: persisted expand state for `stateKey`, if a caller opted in via
  // <WorkspaceTreeStateProvider>. Outside a provider this is a no-op store, so
  // the restore below finds nothing and behaviour is unchanged.
  const { getExpanded, setExpanded: persistExpanded } = useWorkspaceTreeState();
  const [expanded, setExpanded] = useState<Set<string>>(
    () => new Set((stateKey ? getExpanded(stateKey) : null) ?? []),
  );
  // Whether a snapshot (even an empty one — the user collapsed every root)
  // existed at mount. Distinguishes "restore this" from "auto-expand roots".
  const restoredStateRef = useRef(
    stateKey !== undefined && getExpanded(stateKey) !== null,
  );
  const didInitRef = useRef(false);
  const revealedSelectionRef = useRef<string | null>(null);
  const pendingRevealScrollRef = useRef<string | null>(null);
  const groupFoldersExpandedRef = useRef(false);

  // Auto-expand root nodes on first data load (design doc §7 step 1), unless
  // issue #665 restored a persisted expand state for this `stateKey` — that is
  // the whole point of the store, so it wins over the default.
  useEffect(() => {
    if (didInitRef.current || tree.length === 0) return;
    didInitRef.current = true;
    if (restoredStateRef.current) return;
    setExpanded(new Set(tree.map((n) => n.node.id)));
  }, [tree]);

  // Issue #665: mirror every expand/collapse — user-driven or auto-reveal —
  // back into the store, so the next mount of `stateKey` restores it. No-op
  // without a provider or a `stateKey`.
  useEffect(() => {
    if (stateKey === undefined) return;
    persistExpanded(stateKey, [...expanded]);
  }, [stateKey, expanded, persistExpanded]);

  // Issue #665: reveal a selection that was made outside this tree (sidebar
  // search hit, trace jump, back/forward, pasted deep link). Deliberately keyed
  // on the selection *changing*, not on every render. `revealedSelectionRef`
  // stays unset until the node is actually present in `renderedNodes`, so a
  // selection that arrives before its list has loaded is revealed by the retry
  // on the next data change instead of being silently marked as handled.
  useEffect(() => {
    if (!selectedId || revealedSelectionRef.current === selectedId) return;
    // P6: a grouped requirement only exists as a clone of its own node, so
    // presence is checked in the artifact id space (`sourceNodeId`).
    const present = renderedNodes.some(
      (n) => n.id === selectedId || n.sourceNodeId === selectedId,
    );
    if (!present) return;
    revealedSelectionRef.current = selectedId;
    pendingRevealScrollRef.current = selectedId;
    const ancestors = collectSelectionAncestors(renderedNodes, selectedId);
    if (ancestors.size === 0) return;
    setExpanded((prev) => {
      // Returning the identical Set keeps React from re-rendering when the
      // path was already open (the common case for an in-tree click).
      if ([...ancestors].every((id) => prev.has(id))) return prev;
      const next = new Set(prev);
      for (const id of ancestors) next.add(id);
      return next;
    });
  }, [renderedNodes, selectedId]);

  // P6: the group folders open once when the toggle is switched on (or when
  // the groups arrive after the toggle). A manual collapse afterwards is the
  // user's decision and is not overridden.
  useEffect(() => {
    if (!groupViewActive || !groups) return;
    if (groupFoldersExpandedRef.current) return;
    groupFoldersExpandedRef.current = true;
    setExpanded((prev) => {
      const next = new Set(prev);
      for (const group of groups) next.add(groupFolderNodeId(group.id));
      return next;
    });
  }, [groupViewActive, groups]);

  /**
   * Issue #668: ancestors of the selected node, so a *collapsed* one can be
   * marked as "the selection is in here".
   *
   * Empty while searching: `flattenVisible` force-expands every matched
   * subtree, so nothing is hidden and no row could carry the marker.
   */
  const selectedAncestorIds = useMemo((): Set<string> => {
    if (!selectedId || visibleIds !== null) return new Set<string>();
    return collectSelectionAncestors(renderedNodes, selectedId);
  }, [renderedNodes, selectedId, visibleIds]);

  const toggleExpand = useCallback((id: string): void => {
    setExpanded((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
    onToggle?.(id);
  }, [onToggle]);

  const resetGroupFoldersExpansion = useCallback((): void => {
    groupFoldersExpandedRef.current = false;
  }, []);

  return {
    expanded,
    setExpanded,
    toggleExpand,
    selectedAncestorIds,
    pendingRevealScrollRef,
    resetGroupFoldersExpansion,
  };
}
