/**
 * WorkspaceTree — internal search state (300 ms debounce) and the visible-id
 * filter.
 *
 * Decomposed out of `workspace-tree.tsx` (code-health pass): the component
 * keeps the JSX and the interaction wiring, this hook owns the debounce from
 * design doc §4 and the "matching nodes + all their ancestors" computation.
 * Behaviour is unchanged.
 */

import { useEffect, useMemo, useRef, useState } from 'react';
import type { WorkspaceTreeNode } from './workspace-tree';

export interface TreeSearchState {
  /** Current value of the search input (updates on every keystroke). */
  searchInput: string;
  setSearchInput: (value: string) => void;
  /**
   * `null` while no query is active; otherwise the ids of every matching node
   * plus all of its ancestors, so a match deeper in the tree stays visible.
   */
  visibleIds: Set<string> | null;
}

/**
 * Debounced search over the rendered node list.
 *
 * @param renderedNodes the node list actually displayed (group view included)
 */
export function useTreeSearch(
  renderedNodes: WorkspaceTreeNode[],
): TreeSearchState {
  const [searchInput, setSearchInput] = useState('');
  const [searchQuery, setSearchQuery] = useState('');
  const debounceRef = useRef<ReturnType<typeof setTimeout> | null>(null);

  // 300ms debounce on search input (design doc §4 — type_in_search_field).
  useEffect(() => {
    if (debounceRef.current) clearTimeout(debounceRef.current);
    debounceRef.current = setTimeout(() => setSearchQuery(searchInput), 300);
    return () => {
      if (debounceRef.current) clearTimeout(debounceRef.current);
    };
  }, [searchInput]);

  // Compute visible node set: matching nodes + all their ancestors.
  const visibleIds = useMemo((): Set<string> | null => {
    const q = searchQuery.trim().toLowerCase();
    if (!q) return null;
    const idSet = new Set(renderedNodes.map((n) => n.id));
    const parentById = new Map<string, string | null>();
    for (const n of renderedNodes) {
      parentById.set(
        n.id,
        n.parentId && idSet.has(n.parentId) ? n.parentId : null,
      );
    }
    const visible = new Set<string>();
    for (const n of renderedNodes) {
      if (!n.name.toLowerCase().includes(q)) continue;
      let cursor: string | null = n.id;
      while (cursor && !visible.has(cursor)) {
        visible.add(cursor);
        cursor = parentById.get(cursor) ?? null;
      }
    }
    return visible;
  }, [renderedNodes, searchQuery]);

  return { searchInput, setSearchInput, visibleIds };
}
