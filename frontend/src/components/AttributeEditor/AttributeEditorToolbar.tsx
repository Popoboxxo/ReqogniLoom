/**
 * AttributeEditorToolbar — the attribute editor's control bar.
 *
 * Extracted from `AttributeEditorPage.tsx` (frontend code-health plan §4.1,
 * package P10). It is a pure move of the page's toolbar JSX: every value it
 * renders comes in as a prop and every control only reports the intent back,
 * so no state ownership moved with it. In particular the "new section" input is
 * still host-owned, because the host closes it when the item type, preset or
 * scope changes — an ownership change would have quietly changed that reset.
 *
 * `draft` is the `useAttributeDefinitionDraft` return value (the plan
 * deliberately passes the hook's result instead of a dozen scalar props); this
 * component reads only `isDirty`, `saving` and `isCustomized` from it.
 */

import { useRef } from "react";
import { useTranslation } from "react-i18next";

import type { AttributeItemType } from "../../api/attribute-definitions";
import type { WorkflowPresetKey } from "../../api/workflows";
import type { WorkspacePreset } from "../../types";
import { PresetSegmentedControl } from "../WorkflowEditor/PresetSegmentedControl";
import styles from "./AttributeEditor.module.css";
import type { UseAttributeDefinitionDraftResult } from "./use-attribute-definition-draft";
import type { AttributeViewMode } from "./use-attribute-view-mode";

/** The 10 bootstrapped item types (`AttributeItemType`, see
 * `api/attribute-definitions.ts`) — deliberately its own list, not
 * `WORKFLOW_ENTITY_TYPES` (see the page's module docstring). It lives next to
 * the `<select>` that renders it; the page imports it back for its slug
 * lookup. */
export const ATTRIBUTE_ITEM_TYPES: readonly AttributeItemType[] = [
  "Requirement",
  "StakeholderNeed",
  "ArchitectureElement",
  "TestCase",
  "Adr",
  "Risk",
  "Issue",
  "Goal",
  "Icd",
  "GlossaryTerm",
  "ChangeRequest",
];

export interface AttributeEditorToolbarProps {
  /** The definition draft — only `isDirty`, `saving` and `isCustomized` are read. */
  draft: UseAttributeDefinitionDraftResult;
  isGlobal: boolean;
  isAdmin: boolean;
  itemType: AttributeItemType;
  onSelectItemType: (next: AttributeItemType) => void;
  /** Global scope only: the preset segment the page is editing. */
  preset: WorkspacePreset;
  onPresetChange: (next: WorkflowPresetKey) => void;
  viewMode: AttributeViewMode;
  onViewMode: (mode: AttributeViewMode) => void;
  showLayout: boolean;
  onToggleLayout: () => void;
  onExport: () => void;
  /** The hidden file input is rendered here; the host reads the chosen file. */
  onImportFileSelected: (event: React.ChangeEvent<HTMLInputElement>) => void;
  onAddFromCatalog: () => void;
  /** `null` = not naming a section yet, `""` = the input just opened. */
  newSection: string | null;
  onNewSectionChange: (value: string) => void;
  onStartNewSection: () => void;
  onSectionNameKeyDown: (event: React.KeyboardEvent<HTMLInputElement>) => void;
  onReset: () => void;
  onSave: () => void;
}

export function AttributeEditorToolbar({
  draft,
  isGlobal,
  isAdmin,
  itemType,
  onSelectItemType,
  preset,
  onPresetChange,
  viewMode,
  onViewMode,
  showLayout,
  onToggleLayout,
  onExport,
  onImportFileSelected,
  onAddFromCatalog,
  newSection,
  onNewSectionChange,
  onStartNewSection,
  onSectionNameKeyDown,
  onReset,
  onSave,
}: AttributeEditorToolbarProps): JSX.Element {
  const { t } = useTranslation();
  const fileInputRef = useRef<HTMLInputElement>(null);

  return (
    <div className={styles.toolbar}>
      <label className={styles.toolbarField}>
        <span>{t("attributes.entityType")}</span>
        <select
          className={styles.control}
          data-testid="attribute-editor-entity-type"
          value={itemType}
          onChange={(event) => onSelectItemType(event.target.value as AttributeItemType)}
        >
          {ATTRIBUTE_ITEM_TYPES.map((type) => (
            <option key={type} value={type}>
              {t(`attributes.entityTypes.${type}`, { defaultValue: type })}
            </option>
          ))}
        </select>
      </label>
      {isGlobal ? <PresetSegmentedControl value={preset} onChange={onPresetChange} /> : null}
      <span className={styles.spacer} />
      <span
        className={styles.toolbarField}
        role="group"
        aria-label={t("attributes.viewMode.group")}
      >
        <button
          type="button"
          className="btn-tab"
          data-testid="attribute-editor-view-list"
          aria-pressed={viewMode === "list"}
          disabled={viewMode === "list"}
          onClick={() => onViewMode("list")}
        >
          {t("attributes.viewMode.list")}
        </button>
        <button
          type="button"
          className="btn-tab"
          data-testid="attribute-editor-view-table"
          aria-pressed={viewMode === "table"}
          disabled={viewMode === "table"}
          onClick={() => onViewMode("table")}
        >
          {t("attributes.viewMode.table")}
        </button>
      </span>
      <button
        type="button"
        className="btn-secondary"
        data-testid="attribute-editor-layout-toggle"
        aria-pressed={showLayout}
        onClick={onToggleLayout}
      >
        {t("attributes.layout.title")}
      </button>
      <button
        type="button"
        className="btn-secondary"
        data-testid="attribute-editor-export"
        disabled={!isAdmin}
        onClick={onExport}
      >
        {t("actions.exportAttributes")}
      </button>
      <button
        type="button"
        className="btn-secondary"
        data-testid="attribute-editor-import"
        disabled={!isAdmin}
        onClick={() => fileInputRef.current?.click()}
      >
        {t("actions.importAttributes")}
      </button>
      <input
        ref={fileInputRef}
        type="file"
        accept="application/json"
        data-testid="attribute-editor-import-file"
        hidden
        onChange={onImportFileSelected}
      />
      {/* WS5 #942: catalog entries are admin-managed tenant configuration
          (the REST layer 403s an editor), so the entry point is not merely
          disabled for non-admins — it is not rendered at all. */}
      {isAdmin ? (
        <button
          type="button"
          className="btn-secondary"
          data-testid="attribute-editor-add-from-catalog"
          onClick={onAddFromCatalog}
        >
          {t("attributes.catalog.addButton")}
        </button>
      ) : null}
      {newSection === null ? (
        <button
          type="button"
          className="btn-secondary"
          data-testid="attribute-editor-add-section"
          disabled={!isAdmin}
          onClick={onStartNewSection}
        >
          {t("attributes.addSection")}
        </button>
      ) : (
        <input
          className={styles.control}
          data-testid="attribute-editor-new-section-name"
          aria-label={t("attributes.newSectionName")}
          value={newSection}
          autoFocus
          onChange={(event) => onNewSectionChange(event.target.value)}
          onKeyDown={onSectionNameKeyDown}
        />
      )}
      {!isGlobal && draft.isCustomized ? (
        <button
          type="button"
          className="btn-danger"
          data-testid="attribute-editor-reset"
          disabled={!isAdmin}
          onClick={onReset}
        >
          {t("attributes.reset")}
        </button>
      ) : null}
      <button
        type="button"
        className="btn-primary"
        data-testid="attribute-editor-save"
        disabled={!isAdmin || draft.saving || !draft.isDirty}
        onClick={onSave}
      >
        {t("actions.save")}
      </button>
    </div>
  );
}
