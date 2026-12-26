/**
 * Read the workflow transitions allowed for one artifact.
 *
 * The three states are deliberately separate (AUD-049): a failed read used to
 * collapse into "no transitions", which rendered a workflow bar with zero
 * actions and no error — indistinguishable from a genuinely terminal artifact.
 * A caller can now tell a 403/404/500 from "nothing left to do".
 */
import { useEffect, useState } from "react";

import {
  workflowTransitionsApi,
  type WorkflowAllowedTransition,
  type WorkflowArtifactType,
} from "../api/workflow-transitions";

export interface AllowedTransitionsState {
  transitions: WorkflowAllowedTransition[];
  /** The raw rejection, so the caller formats it with its own translator. */
  error: unknown | null;
  isLoading: boolean;
}

export function useAllowedTransitions(
  artifactType: WorkflowArtifactType | undefined,
  artifactId: string | null
): AllowedTransitionsState {
  const [transitions, setTransitions] = useState<WorkflowAllowedTransition[]>([]);
  const [error, setError] = useState<unknown | null>(null);
  const [isLoading, setIsLoading] = useState(false);

  useEffect(() => {
    if (!artifactType || !artifactId) {
      setTransitions([]);
      setError(null);
      setIsLoading(false);
      return;
    }
    let cancelled = false;
    // M-158: never show the previous artifact's transitions while the next
    // artifact is still loading.
    setTransitions([]);
    setIsLoading(true);
    setError(null);
    const load = async (): Promise<void> => {
      try {
        const response = await workflowTransitionsApi.getTransitions(artifactType, artifactId);
        if (!cancelled) setTransitions(response?.allowed_transitions ?? []);
      } catch (err: unknown) {
        if (!cancelled) {
          setTransitions([]);
          setError(err);
        }
      } finally {
        if (!cancelled) setIsLoading(false);
      }
    };
    void load();
    return () => {
      cancelled = true;
    };
  }, [artifactType, artifactId]);

  return { transitions, error, isLoading };
}
