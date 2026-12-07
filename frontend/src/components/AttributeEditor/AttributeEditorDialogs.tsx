/**
 * AttributeEditorDialogs — the six modal surfaces of the attribute editor.
 *
 * HONEST SCOPE
 * ============
 * P8 of the AttributeEditorPage decomposition. This is a PURE JSX move of the
 * page's dialog tail: reset confirmation, attribute creation, attribute delete,
 * option delete, import confirmation and the catalog picker.
 *
 * It owns no state and makes no decisions. Every flag it reads (`confirmReset`,
 * `createSection`, `deleteTarget`, `pendingImport`, `showCatalog`) and every
 * handler it calls stay in the host, because the host's save/reset/dirty
 * contract and the `useAttributeConfirmations` hook own those transitions. The
 * component exists so that the page's `return` reads as layout + one dialog
 * slot instead of six trailing conditionals.
 *
 * DELIBERATELY NOT MOVED (deviation list):
 *   - `useAttributeConfirmations` stays in the host: it is shared with the
 *     list/inspector `onDeleteAttribute` / `onRequestRemoveOption` wiring, not
 *     only with the dialogs.
 *   - The usage-count wording stays in the host's `condition`-free props: this
 *     component renders the message it is given, it does not fetch the count.
 *   - `pendingImport` is passed whole (the host keeps the parsed document); only
 *     `fileName` is read here.
 *
 * The markup is a byte-identical move; the host CSS module is not used here
 * (none of the six dialogs carried a class from it), so no style import exists.
 */

import { useTranslation } from "react-i18next";
import type { AttributeItemType } from "../../api/attribute-definitions";
import type { NewAttributeInput } from "../../api/attribute-definitions";
import type { OnCollision } from "../../api/attribute-definitions";
import type { AttributeCatalogEntry } from "../../api/attributeCatalog";
import { ConfirmDialog } from "../shared/ConfirmDialog";
import { AttributeCatalogDialog } from "./AttributeCatalogDialog";
import { AttributeCreateDialog } from "./AttributeCreateDialog";
import { AttributeImportDialog } from "./AttributeImportDialog";

export interface AttributeEditorDialogsProps {
  isAdmin: boolean;
  isGlobal: boolean;
  itemType: AttributeItemType;
  /** Attribute names for the create dialog's client-side collision pre-check. */
  existingAttributeNames: string[];

  confirmReset: boolean;
  onConfirmReset: () => void;
  onCancelReset: () => void;

  createSection: string | null;
  onCreateAttribute: (attribute: NewAttributeInput) => Promise<void>;
  onCloseCreateSection: () => void;

  deleteTarget: string | null;
  deleteUsageCount: number | null;
  deleting: boolean;
  onConfirmDeleteAttribute: () => void;
  onCloseDeleteAttribute: () => void;

  removeOptionTarget: string | null;
  removeOptionUsageCount: number | null;
  onConfirmRemoveOption: () => void;
  onCloseRemoveOption: () => void;

  pendingImport: { fileName: string } | null;
  onConfirmImport: (onCollision: OnCollision) => Promise<void>;
  onCloseImport: () => void;

  showCatalog: boolean;
  onAddFromCatalog: (
    entry: AttributeCatalogEntry,
    onCollision: OnCollision,
  ) => Promise<void>;
  onCloseCatalog: () => void;
}

export function AttributeEditorDialogs({
  isAdmin,
  isGlobal,
  itemType,
  existingAttributeNames,
  confirmReset,
  onConfirmReset,
  onCancelReset,
  createSection,
  onCreateAttribute,
  onCloseCreateSection,
  deleteTarget,
  deleteUsageCount,
  deleting,
  onConfirmDeleteAttribute,
  onCloseDeleteAttribute,
  removeOptionTarget,
  removeOptionUsageCount,
  onConfirmRemoveOption,
  onCloseRemoveOption,
  pendingImport,
  onConfirmImport,
  onCloseImport,
  showCatalog,
  onAddFromCatalog,
  onCloseCatalog,
}: AttributeEditorDialogsProps): JSX.Element {
  const { t } = useTranslation();

  return (
    <>
      {confirmReset ? (
        <ConfirmDialog
          title={t("attributes.reset")}
          message={t("attributes.resetConfirm")}
          confirmLabel={t("attributes.reset")}
          testId="attribute-editor-reset"
          confirmTestId="attribute-editor-reset-confirm"
          cancelTestId="attribute-editor-reset-cancel"
          onConfirm={onConfirmReset}
          onCancel={onCancelReset}
        />
      ) : null}

      {createSection !== null ? (
        <AttributeCreateDialog
          scope={isGlobal ? "global" : "workspace"}
          section={createSection}
          existingNames={existingAttributeNames}
          onCreate={onCreateAttribute}
          onClose={onCloseCreateSection}
        />
      ) : null}

      {deleteTarget !== null ? (
        <ConfirmDialog
          title={t("attributes.deleteAttribute.title")}
          message={
            deleteUsageCount === null
              ? t("attributes.deleteAttribute.loading")
              : deleteUsageCount > 0
                ? t("attributes.deleteAttribute.confirmWithUsage", {
                    name: deleteTarget,
                    count: deleteUsageCount,
                  })
                : t("attributes.deleteAttribute.confirmPlain", { name: deleteTarget })
          }
          confirmLabel={t("actions.delete")}
          testId="attribute-delete-confirm"
          isSubmitting={deleting || deleteUsageCount === null}
          onConfirm={onConfirmDeleteAttribute}
          onCancel={onCloseDeleteAttribute}
        />
      ) : null}

      {removeOptionTarget !== null ? (
        <ConfirmDialog
          title={t("attributes.options.deleteConfirmTitle")}
          message={
            removeOptionUsageCount === null
              ? t("attributes.options.deleteConfirmLoading")
              : removeOptionUsageCount > 0
                ? t("attributes.options.deleteConfirmWithUsage", {
                    value: removeOptionTarget,
                    count: removeOptionUsageCount,
                  })
                : t("attributes.options.deleteConfirmPlain", { value: removeOptionTarget })
          }
          confirmLabel={t("actions.delete")}
          testId="attribute-option-delete-confirm"
          isSubmitting={removeOptionUsageCount === null}
          onConfirm={onConfirmRemoveOption}
          onCancel={onCloseRemoveOption}
        />
      ) : null}

      {pendingImport !== null ? (
        <AttributeImportDialog
          fileName={pendingImport.fileName}
          onConfirm={onConfirmImport}
          onClose={onCloseImport}
        />
      ) : null}

      {showCatalog && isAdmin ? (
        <AttributeCatalogDialog
          itemType={itemType}
          onAdd={onAddFromCatalog}
          onClose={onCloseCatalog}
        />
      ) : null}
    </>
  );
}
