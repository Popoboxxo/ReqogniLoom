/**
 * P5 Task 5.2 — resolve the workspace's card-field configuration for the graph.
 *
 * The graph itself stores nothing: this hook only reads the preference-backed
 * configuration and falls back to the built-in defaults (see `cardFields.ts`).
 */

import { useEffect, useState } from "react";

import { isPlaceholderWorkspaceId } from "../../utils/workspaceId";
import { cardFieldsApi, defaultCardFieldConfigMap, type CardFieldConfigMap } from "./cardFields";

export function useCardFields(workspaceId: string | null | undefined): CardFieldConfigMap {
  // The caller's id is the one the preference route is loaded with, so the
  // placeholder gate must be derived from THAT id (M-294): checking the
  // workspace-context id instead skipped a load for a real id while the
  // context was still the placeholder, and loaded the placeholder itself
  // when the caller passed it but the context had already resolved.
  const isPlaceholder = isPlaceholderWorkspaceId(workspaceId);
  const [config, setConfig] = useState<CardFieldConfigMap>(() => defaultCardFieldConfigMap());

  useEffect(() => {
    let active = true;
    setConfig(defaultCardFieldConfigMap());
    // The caller's id is the truthy DEFAULT_WORKSPACE placeholder until a real
    // workspace resolves; loading it would hit a 404 preference route.
    if (!workspaceId || isPlaceholder) {
      return () => {
        active = false;
      };
    }
    void cardFieldsApi.load(workspaceId).then((next) => {
      if (active) setConfig(next);
    });
    return () => {
      active = false;
    };
  }, [workspaceId, isPlaceholder]);

  return config;
}
