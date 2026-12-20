/**
 * ARCH-L1-001 ReactFrontend — attribute confirmation flows (#598 S2).
 *
 * Extracted from `AttributeEditorPage.tsx`: the two destructive confirmations
 * (delete an attribute definition, remove one option value) are independent of
 * the page's draft/loaded state, section layout and save lifecycle.
 *
 * Both keep the same two-phase shape:
 *   1. `request*` opens the dialog and probes the usage count (non-global
 *      definitions only — a global one has no workspace usage to count),
 *   2. `confirm*` performs the action. Deleting hits the API and reloads;
 *      removing an option is a *local* patch, because options are saved
 *      through the page's normal Save button (Task 6 in the page history).
 */

import { useCallback, useRef, useState } from "react";
import { useTranslation } from "react-i18next";

import {
  attributeDefinitionsApi,
  type AttributeItemType,
  type AttributeSpec,
} from "../../api/attribute-definitions";
import { toUserErrorMessage } from "../../utils/userErrorMessage";
import type { WorkspacePreset } from "../../types";

import { patchAttribute } from "./attribute-edits";

export interface UseAttributeConfirmationsOptions {
  workspaceId: string | undefined;
  isGlobal: boolean;
  itemType: AttributeItemType;
  preset: WorkspacePreset;
  /** The attribute whose options are being edited (option removal only). */
  selectedAttribute: AttributeSpec | null;
  /** Draft state setter — option removal is a local, unsaved patch. */
  setAttributes: React.Dispatch<React.SetStateAction<AttributeSpec[]>>;
  /** Re-read after a successful delete. */
  reload: () => Promise<void>;
  /** Surface a failed deletion in the page's error banner. */
  onError: (message: string) => void;
}

export interface UseAttributeConfirmationsResult {
  deleteTarget: string | null;
  deleteUsageCount: number | null;
  deleting: boolean;
  requestDeleteAttribute: (name: string) => void;
  closeDeleteAttribute: () => void;
  confirmDeleteAttribute: () => Promise<void>;

  removeOptionTarget: string | null;
  removeOptionUsageCount: number | null;
  requestRemoveOption: (optionValue: string) => void;
  closeRemoveOption: () => void;
  confirmRemoveOption: () => void;
}

export function useAttributeConfirmations({
  workspaceId,
  isGlobal,
  itemType,
  preset,
  selectedAttribute,
  setAttributes,
  reload,
  onError,
}: UseAttributeConfirmationsOptions): UseAttributeConfirmationsResult {
  const { t } = useTranslation();
  const [deleteTarget, setDeleteTarget] = useState<string | null>(null);
  const [deleteUsageCount, setDeleteUsageCount] = useState<number | null>(null);
  const [deleting, setDeleting] = useState(false);
  const [removeOptionTarget, setRemoveOptionTarget] = useState<string | null>(null);
  const [removeOptionUsageCount, setRemoveOptionUsageCount] = useState<number | null>(null);
  /** M-1182: identifies the latest usage probe per flow. Opening a second
   * target (or closing the dialog) bumps it, so a late answer of the previous
   * probe cannot overwrite the count of the current one. */
  const deleteProbeRef = useRef(0);
  const removeOptionProbeRef = useRef(0);

  const requestDeleteAttribute = useCallback(
    (name: string): void => {
      const probe = ++deleteProbeRef.current;
      setDeleteTarget(name);
      setDeleteUsageCount(null);
      if (!isGlobal && workspaceId) {
        void attributeDefinitionsApi
          .getUsageCount(workspaceId, itemType, name)
          .then((count) => {
            if (deleteProbeRef.current === probe) setDeleteUsageCount(count);
          })
          .catch((exc: unknown) => {
            if (deleteProbeRef.current !== probe) return;
            // M-1183: a failed probe must not masquerade as "0 usages" (and
            // must not leave the dialog stuck on its loading message).
            setDeleteTarget(null);
            setDeleteUsageCount(null);
            onError(toUserErrorMessage(exc, t));
          });
      } else {
        setDeleteUsageCount(0);
      }
    },
    [workspaceId, isGlobal, itemType, onError, t]
  );

  const closeDeleteAttribute = useCallback((): void => {
    deleteProbeRef.current += 1;
    setDeleteTarget(null);
    setDeleteUsageCount(null);
  }, []);

  const confirmDeleteAttribute = useCallback(async (): Promise<void> => {
    if (!deleteTarget) return;
    setDeleting(true);
    try {
      if (isGlobal) {
        await attributeDefinitionsApi.deleteGlobalAttribute(itemType, preset, deleteTarget);
      } else if (workspaceId) {
        await attributeDefinitionsApi.deleteWorkspaceAttribute(workspaceId, itemType, deleteTarget);
      }
      setDeleteTarget(null);
      await reload();
    } catch (exc: unknown) {
      onError(toUserErrorMessage(exc, t));
    } finally {
      setDeleting(false);
    }
  }, [workspaceId, deleteTarget, isGlobal, itemType, reload, preset, onError, t]);

  const requestRemoveOption = useCallback(
    (optionValue: string): void => {
      const probe = ++removeOptionProbeRef.current;
      setRemoveOptionTarget(optionValue);
      setRemoveOptionUsageCount(null);
      if (!isGlobal && workspaceId && selectedAttribute) {
        void attributeDefinitionsApi
          .getUsageCount(workspaceId, itemType, selectedAttribute.name, optionValue)
          .then((count) => {
            if (removeOptionProbeRef.current === probe) setRemoveOptionUsageCount(count);
          })
          .catch((exc: unknown) => {
            if (removeOptionProbeRef.current !== probe) return;
            // M-1183: same rule as the delete probe above.
            setRemoveOptionTarget(null);
            setRemoveOptionUsageCount(null);
            onError(toUserErrorMessage(exc, t));
          });
      } else {
        setRemoveOptionUsageCount(0);
      }
    },
    [workspaceId, isGlobal, itemType, selectedAttribute, onError, t]
  );

  const closeRemoveOption = useCallback((): void => {
    removeOptionProbeRef.current += 1;
    setRemoveOptionTarget(null);
    setRemoveOptionUsageCount(null);
  }, []);

  const confirmRemoveOption = useCallback((): void => {
    if (!removeOptionTarget || !selectedAttribute) return;
    const attributeName = selectedAttribute.name;
    const optionValue = removeOptionTarget;
    setAttributes((current) => {
      // H-136: filter the attribute as it is NOW, not the closure copy from
      // when the dialog opened. Options are a local, unsaved patch, so another
      // edit (added option, concurrent reload) may have moved the list on in
      // the meantime; writing the stale copy would discard it.
      const live = current.find((attribute) => attribute.name === attributeName);
      if (!live) return current;
      return patchAttribute(current, attributeName, {
        options: live.options.filter((option) => option.value !== optionValue),
      });
    });
    setRemoveOptionTarget(null);
  }, [removeOptionTarget, selectedAttribute, setAttributes]);

  return {
    deleteTarget,
    deleteUsageCount,
    deleting,
    requestDeleteAttribute,
    closeDeleteAttribute,
    confirmDeleteAttribute,
    removeOptionTarget,
    removeOptionUsageCount,
    requestRemoveOption,
    closeRemoveOption,
    confirmRemoveOption,
  };
}
