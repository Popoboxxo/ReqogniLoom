import { useState, useEffect, useCallback } from "react";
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

  const loadList = useCallback(async () => {
    // Issue B: activeWorkspace starts as the DEFAULT_WORKSPACE placeholder
    // (truthy fake UUID) until isLoadingWorkspace flips to false, so a bare
    // `!activeWorkspace` guard fires against the fake id (401).
    if (!activeWorkspace || isLoadingWorkspace) return;
    setIsLoading(true);
    try {
      // Issue C: list() only returned page 1 (PAGE_SIZE=25) — listAll()
      // follows pagination until exhaustion.
      const results = await testcasesApi.listAll(activeWorkspace.id, includeDeleted, (rows) => {
        // #2514: paint page 1 immediately and drop the loading hint while the
        // remaining pages are still streaming in.
        setItems([...rows]);
        setIsLoading(false);
      });
      setItems(results);
    } catch (err) {
      setError(asError(err));
    } finally {
      setIsLoading(false);
    }
  }, [activeWorkspace, isLoadingWorkspace, includeDeleted]);

  const loadDetail = useCallback(async () => {
    if (!selectedId) {
      setItem(null);
      setNotFound(false);
      return;
    }
    setIsLoading(true);
    setNotFound(false);
    try {
      const resp = await testcasesApi.get(selectedId);
      setItem(resp);
    } catch (err) {
      setNotFound(isNotFoundError(err));
      setError(asError(err));
    } finally {
      setIsLoading(false);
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
