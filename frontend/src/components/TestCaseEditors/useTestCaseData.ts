import { useState, useEffect, useCallback, useRef } from "react";
import { testcasesApi, type TestCase } from "../../api/testcases";
import { asError, isNotFoundError } from "../../queries/query-error";
import { useWorkspace } from "../../context/WorkspaceContext";

export function useTestCaseData(selectedId?: string, includeDeleted = false) {
  const { activeWorkspace, isLoadingWorkspace } = useWorkspace();
  const [items, setItems] = useState<TestCase[]>([]);
  const [item, setItem] = useState<TestCase | null>(null);
  const [isLoading, setIsLoading] = useState(false);
  const [error, setError] = useState<Error | null>(null);
  // G5.2 (FE-04): a 404 on the detail request is a terminal state, not a
  // generic error — the editor renders <ArtifactNotFound> for it.
  const [notFound, setNotFound] = useState(false);
  // #2518/H-147: monotonic request tokens. Only the newest list/detail request
  // may write state; a slow answer for the previous selection or workspace
  // used to land last and overwrite the newer one.
  const listRequestRef = useRef(0);
  const detailRequestRef = useRef(0);

  const loadList = useCallback(async () => {
    const requestId = ++listRequestRef.current;
    // Issue B: activeWorkspace starts as the DEFAULT_WORKSPACE placeholder
    // (truthy fake UUID) until isLoadingWorkspace flips to false, so a bare
    // `!activeWorkspace` guard fires against the fake id (401).
    if (!activeWorkspace || isLoadingWorkspace) return;
    setIsLoading(true);
    try {
      // Issue C: list() only returned page 1 (PAGE_SIZE=25) — listAll()
      // follows pagination until exhaustion.
      const results = await testcasesApi.listAll(activeWorkspace.id, includeDeleted, (rows) => {
        if (listRequestRef.current !== requestId) return;
        // #2514: paint page 1 immediately and drop the loading hint while the
        // remaining pages are still streaming in.
        setItems([...rows]);
        setIsLoading(false);
      });
      if (listRequestRef.current !== requestId) return;
      setItems(results);
    } catch (err) {
      if (listRequestRef.current === requestId) setError(asError(err));
    } finally {
      if (listRequestRef.current === requestId) setIsLoading(false);
    }
  }, [activeWorkspace, isLoadingWorkspace, includeDeleted]);

  const loadDetail = useCallback(async () => {
    const requestId = ++detailRequestRef.current;
    if (!selectedId) {
      setItem(null);
      setNotFound(false);
      return;
    }
    setIsLoading(true);
    setNotFound(false);
    try {
      const resp = await testcasesApi.get(selectedId);
      if (detailRequestRef.current !== requestId) return;
      setItem(resp);
    } catch (err) {
      if (detailRequestRef.current !== requestId) return;
      setNotFound(isNotFoundError(err));
      setError(asError(err));
    } finally {
      if (detailRequestRef.current === requestId) setIsLoading(false);
    }
  }, [selectedId]);

  useEffect(() => {
    loadList();
  }, [loadList]);
  useEffect(() => {
    loadDetail();
  }, [loadDetail]);

  return {
    items,
    item,
    isLoading,
    error,
    notFound,
    refresh: () => {
      loadList();
      loadDetail();
    },
  };
}
