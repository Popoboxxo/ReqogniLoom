/**
 * AttributeEditorPage (Task 26, spec section 6.1).
 *
 * Shell reused from the workflow editor where the two are actually
 * type-compatible: `PresetSegmentedControl` (a plain 3-way
 * `WorkspacePreset` switch, no domain coupling) and the global-scope
 * query-string contract (`entityType`/`preset`) are shared verbatim with
 * `WorkflowEditorPage`.
 *
 * DEVIATION from the plan's literal snippet: the entity-type picker is a
 * small local `<select>`, not the `WorkflowEditor`'s `EntityTypeSelector`.
 * `EntityTypeSelector` is typed to `WorkflowEntityType` (9 members, includes
 * `MainGoal`) while attribute definitions are keyed by `AttributeItemType`
 * (10 members, includes `Icd`/`GlossaryTerm` instead) — the two unions are
 * genuinely incompatible (`attribute-definitions.ts`'s own docstring already
 * flags this as a "silent 404 instead of a compile error" trap). Reusing the
 * real component would also fire one `useWorkflowData` workflow-graph fetch
 * per entity type just to render a "N states" badge that has no meaning in
 * an attribute editor. Only the type-compatible pieces are shared; the
 * type-INcompatible piece gets its own minimal, correctly-typed equivalent.
 *
 * The definition draft itself — state cluster A, the dirty snapshots, the FE-01
 * cancel gate, the optimistic-lock `version`, the save/reset lifecycle and the
 * section/attribute edits — lives in `use-attribute-definition-draft.ts`. This
 * file keeps the route/query-param derivation, the page I/O (export, import,
 * catalog copy), the presentational state and the JSX.
 */

import { useCallback, useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { useMatch, useNavigate, useParams, useSearchParams } from "react-router-dom";

import {
  attributeDefinitionsApi,
  downloadAttributeDefinitionDocument,
  type AttributeDefinitionDocument,
  type AttributeItemType,
  type OnCollision,
} from "../../api/attribute-definitions";
import {
  attributeCatalogApi,
  type AttributeCatalogEntry,
} from "../../api/attributeCatalog";
import type { WorkspacePreset } from "../../types";
import { useAuth } from "../../context/AuthContext";
import { useWorkspace } from "../../context/WorkspaceContext";
import { PageHeader } from "../shared/PageHeader";
import { useToast } from "../shared/Toast/useToast";
import { Toast } from "../shared/Toast/Toast";
import { useAttributeConfirmations } from "./use-attribute-confirmations";
import { useAttributeDefinitionDraft } from "./use-attribute-definition-draft";
import { useAttributeViewMode } from "./use-attribute-view-mode";
import { PresetSegmentedControl } from "../WorkflowEditor/PresetSegmentedControl";
import { WORKFLOW_PRESETS } from "../WorkflowEditor/constants";
import styles from "./AttributeEditor.module.css";
import { AttributeEditorDialogs } from "./AttributeEditorDialogs";
import { AttributeInspector } from "./AttributeInspector";
import { AttributeList } from "./AttributeList";
import { AttributeTable } from "./AttributeTable";
import { LayoutFlowEditor } from "./LayoutFlowEditor";
import { patchAttribute } from "./attribute-edits";
import { toUserErrorMessage } from "../../utils/userErrorMessage";

/** The 10 bootstrapped item types (`AttributeItemType`, see
 * `api/attribute-definitions.ts`) — deliberately its own list, not
 * `WORKFLOW_ENTITY_TYPES` (see module docstring above). */
const ATTRIBUTE_ITEM_TYPES: readonly AttributeItemType[] = [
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

const DEFAULT_ITEM_TYPE: AttributeItemType = "Requirement";

function itemTypeFromSlug(slug: string | undefined): AttributeItemType | null {
  if (!slug) return null;
  const match = ATTRIBUTE_ITEM_TYPES.find((t) => t.toLowerCase() === slug.toLowerCase());
  return match ?? null;
}

export interface AttributeEditorPageProps {
  /** `"workspace"` (default) edits the override; `"global"` the tenant default. */
  scope?: "workspace" | "global";
}

export function AttributeEditorPage({
  scope = "workspace",
}: AttributeEditorPageProps = {}): JSX.Element {
  const { t } = useTranslation();
  const isGlobal = scope === "global";
  const { entityType: entitySlug } = useParams<{ entityType: string }>();
  const [searchParams, setSearchParams] = useSearchParams();
  const navigate = useNavigate();
  const { activeWorkspace } = useWorkspace();
  const { roles } = useAuth();
  const isAdmin = roles.includes("admin");

  // Whether this instance is actually mounted under the routed
  // `/attributes/*` path (standalone page, `NavigationShell.tsx`) as opposed
  // to embedded elsewhere with no `:entityType` route param at all
  // (`WorkspaceSettings.tsx`'s "Attributes" tab, `SystemSettings.tsx`'s
  // "Attribute Defaults" tab). Only the routed case has a slug to read;
  // every embedded mount must carry its selection in a query param instead,
  // or switching types would navigate the host page away entirely (it did,
  // before this check existed — see code-review finding).
  const isRouted = useMatch("/attributes/*") !== null;

  const itemType: AttributeItemType =
    itemTypeFromSlug(isRouted ? entitySlug : searchParams.get("entityType") ?? undefined) ??
    DEFAULT_ITEM_TYPE;
  const preset = (WORKFLOW_PRESETS.find((p) => p === searchParams.get("preset")) ??
    "standard") as WorkspacePreset;

  const toast = useToast();

  // The definition draft — state cluster A plus its whole lifecycle — lives in
  // its own hook. Its docstring names the three contracts that must not drift:
  // the dirty snapshot pair, the FE-01 cancel gate and the optimistic-lock
  // `version`.
  const draft = useAttributeDefinitionDraft({
    workspaceId: activeWorkspace?.id,
    isGlobal,
    itemType,
    preset,
    toast,
  });
  // Destructured back into the names the JSX below already used, so extracting
  // the draft left every rendered element and every prop expression untouched.
  const {
    attributes,
    sections,
    sectionFlow,
    emptySections,
    selected,
    origins,
    isDirty,
    isCustomized,
    saving,
    error,
    pendingUndo,
    setAttributes,
    setError,
    setSelected,
    load,
    save: handleSave,
    reset: resetDefinition,
    createAttribute: handleCreateAttribute,
    createEmptySection,
    renameSection: handleRenameSection,
    deleteSection: handleDeleteSection,
    moveSection: handleMoveSection,
    moveAttribute: handleMoveAttribute,
    undoMove: handleUndoMove,
    toggleSectionVisible: handleToggleSectionVisible,
    setSectionLayout: handleSetSectionLayout,
    setSectionFlow: handleSectionFlowChange,
    setAttributeFlow: handleAttributeFlowChange,
    setInspectorSection: handleInspectorSectionChange,
  } = draft;

  // Purely presentational state — no definition data here (that is the hook's).
  const [showLayout, setShowLayout] = useState(false);
  const [newSection, setNewSection] = useState<string | null>(null);
  const [confirmReset, setConfirmReset] = useState(false);
  const [createSection, setCreateSection] = useState<string | null>(null);
  const [pendingImport, setPendingImport] = useState<{
    document: AttributeDefinitionDocument;
    fileName: string;
  } | null>(null);
  const [showCatalog, setShowCatalog] = useState(false);
  const fileInputRef = useRef<HTMLInputElement>(null);
  const { viewMode, setViewMode } = useAttributeViewMode();

  // Task 11 (spec section 6): download the current definition as a
  // re-importable JSON document -- reuses apiClient (not a raw fetch, unlike
  // api/export.ts's CSV/ReqIF downloads: those need a raw Blob response,
  // export_definition's REST endpoint returns plain JSON apiClient already
  // parses for us).
  const handleExport = useCallback(async (): Promise<void> => {
    setError(null);
    try {
      const document = isGlobal
        ? await attributeDefinitionsApi.exportGlobal(itemType, preset)
        : activeWorkspace?.id
          ? await attributeDefinitionsApi.exportWorkspace(activeWorkspace.id, itemType)
          : null;
      if (!document) return;
      const scope = isGlobal ? preset : "workspace";
      downloadAttributeDefinitionDocument(document, `${itemType}-${scope}-attributes.json`);
    } catch (exc: unknown) {
      setError(toUserErrorMessage(exc, t));
    }
  }, [activeWorkspace?.id, isGlobal, itemType, preset, setError]);

  const handleFileSelected = useCallback(
    (event: React.ChangeEvent<HTMLInputElement>): void => {
      const file = event.target.files?.[0];
      event.target.value = ""; // allow re-selecting the same file next time
      if (!file) return;
      setError(null);
      const reader = new FileReader();
      reader.onload = () => {
        try {
          const document = JSON.parse(String(reader.result)) as AttributeDefinitionDocument;
          setPendingImport({ document, fileName: file.name });
        } catch {
          setError(t("attributes.import.invalidFile"));
        }
      };
      reader.onerror = () => setError(t("attributes.import.invalidFile"));
      reader.readAsText(file);
    },
    // `setError` is a stable useState dispatch (now owned by the draft hook).
    [t, setError]
  );

  const handleConfirmImport = useCallback(
    async (onCollision: OnCollision): Promise<void> => {
      if (!pendingImport) return;
      if (isGlobal) {
        await attributeDefinitionsApi.importGlobal(
          itemType, preset, pendingImport.document, onCollision
        );
      } else if (activeWorkspace?.id) {
        await attributeDefinitionsApi.importWorkspace(
          activeWorkspace.id, itemType, pendingImport.document, onCollision
        );
      }
      await load();
    },
    [activeWorkspace?.id, isGlobal, itemType, load, pendingImport, preset]
  );

  // WS5 #942 (spec section 8): apply one catalog entry to the definition the
  // page currently edits. `add_to_definition` is a one-shot copy — the catalog
  // is a template, not a binding — so after it succeeds the page simply
  // refetches the (server-normalized) definition, exactly like import does.
  const handleAddFromCatalog = useCallback(
    async (entry: AttributeCatalogEntry, onCollision: OnCollision): Promise<void> => {
      if (isGlobal) {
        await attributeCatalogApi.addToDefinition(entry.id, {
          item_type: itemType,
          preset,
          on_collision: onCollision,
        });
      } else {
        if (!activeWorkspace?.id) return;
        await attributeCatalogApi.addToDefinition(entry.id, {
          item_type: itemType,
          workspace_id: activeWorkspace.id,
          on_collision: onCollision,
        });
      }
      await load();
      toast.show(t("attributes.catalog.added", { name: entry.name }));
    },
    [activeWorkspace?.id, isGlobal, itemType, load, preset, t, toast]
  );

  // Selection/scratch state is scoped to one (itemType, preset) view — carrying
  // it across a switch risks matching an unrelated attribute of the same name
  // on the newly loaded type (e.g. both Risk and Issue have a "title"). The
  // hook resets its own half (selection, empty sections, pending undo); the two
  // presentational transients owned here reset on the same trigger.
  useEffect(() => {
    setNewSection(null);
    setShowCatalog(false);
  }, [itemType, preset, isGlobal]);

  const selectedAttribute = attributes.find((a) => a.name === selected) ?? null;
  const {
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
  } = useAttributeConfirmations({
    workspaceId: activeWorkspace?.id,
    isGlobal,
    itemType,
    preset,
    selectedAttribute,
    setAttributes,
    reload: load,
    onError: setError,
  });

  /**
   * The reset dialog's confirm. Guard and close keep the pre-extraction order:
   * the hook's `reset` bails out without a workspace, and in that case the
   * dialog must stay open (`setConfirmReset(false)` only runs past the guard).
   */
  const handleResetConfirmed = useCallback(async (): Promise<void> => {
    if (!activeWorkspace?.id) return;
    setConfirmReset(false);
    await resetDefinition();
  }, [activeWorkspace?.id, resetDefinition]);

  // Delete confirmation (Task 5): fetches the usage count before showing the
  // confirmation so the admin sees "N artifacts use this" instead of
  // deleting blind. Global scope has no single workspace to probe (the
  // backend's count_usages is workspace-scoped only, there is no
  // cross-workspace aggregate) -- the confirmation there shows a plain
  // message with no count, which Task 6's option-removal flow can follow
  // the same way.
  const handleSelectItemType = useCallback(
    (next: AttributeItemType): void => {
      if (isRouted) {
        navigate(`/attributes/${next}`);
      } else {
        setSearchParams((params) => {
          params.set("entityType", next);
          return params;
        });
      }
    },
    [isRouted, navigate, setSearchParams]
  );

  // #1596: the sidebar entry is admin-gated (`requires: "admin"`), but the
  // direct URL was not — a viewer opening /attributes got the whole editor
  // (export/import included, merely disabled). Mirror the
  // WorkspaceSettings/SystemSettings admin-gate notice and render nothing that
  // can be acted on. The guard is deliberately routed-only: the embedded mounts
  // (WorkspaceSettings' "Attributes" tab, SystemSettings' "Attribute Defaults")
  // sit behind their host page's own admin check.
  if (isRouted && !isAdmin) {
    return (
      <div className={styles.page} data-testid="attribute-editor-admin-gate">
        <PageHeader title={t("nav.attributeCatalog")} />
        <p className={styles.error} data-testid="attribute-editor-admin-only">
          {t(
            "attributes.adminOnly",
            "You must be an admin to view or edit the attribute catalog."
          )}
        </p>
      </div>
    );
  }

  return (
    <div className={styles.page} data-testid="attribute-editor">
      {/* #1281: /attributes is a routed page of its own and had no page
          heading at all — no h1, no summary, just the toolbar. It is also
          embedded (unchanged) in WorkspaceSettings' "Attributes" tab and
          SystemSettings' "Attribute Defaults" tab, where the host page already
          renders its own h1 under a PageHeader; rendering a second one there
          would break the "exactly one <h1> per route" rule (UI concept ch.
          12.1). So the heading is gated on the routed mount. */}
      {isRouted && (
        <PageHeader
          title={t("nav.attributeCatalog")}
          summary={t("attributes.pageSummary")}
        />
      )}
      <div className={styles.toolbar}>
        <label className={styles.toolbarField}>
          <span>{t("attributes.entityType")}</span>
          <select
            className={styles.control}
            data-testid="attribute-editor-entity-type"
            value={itemType}
            onChange={(event) =>
              handleSelectItemType(event.target.value as AttributeItemType)
            }
          >
            {ATTRIBUTE_ITEM_TYPES.map((type) => (
              <option key={type} value={type}>
                {t(`attributes.entityTypes.${type}`, { defaultValue: type })}
              </option>
            ))}
          </select>
        </label>
        {isGlobal ? (
          <PresetSegmentedControl
            value={preset}
            onChange={(next) =>
              setSearchParams((params) => {
                params.set("preset", next);
                return params;
              })
            }
          />
        ) : null}
        <span className={styles.spacer} />
        <span className={styles.toolbarField} role="group" aria-label={t("attributes.viewMode.list")}>
          <button
            type="button"
            className="btn-tab"
            data-testid="attribute-editor-view-list"
            aria-pressed={viewMode === "list"}
            disabled={viewMode === "list"}
            onClick={() => setViewMode("list")}
          >
            {t("attributes.viewMode.list")}
          </button>
          <button
            type="button"
            className="btn-tab"
            data-testid="attribute-editor-view-table"
            aria-pressed={viewMode === "table"}
            disabled={viewMode === "table"}
            onClick={() => setViewMode("table")}
          >
            {t("attributes.viewMode.table")}
          </button>
        </span>
        <button
          type="button"
          className="btn-secondary"
          data-testid="attribute-editor-layout-toggle"
          aria-pressed={showLayout}
          onClick={() => setShowLayout((current) => !current)}
        >
          {t("attributes.layout.title")}
        </button>
        <button
          type="button"
          className="btn-secondary"
          data-testid="attribute-editor-export"
          disabled={!isAdmin}
          onClick={() => void handleExport()}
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
          onChange={handleFileSelected}
        />
        {/* WS5 #942: catalog entries are admin-managed tenant configuration
            (the REST layer 403s an editor), so the entry point is not merely
            disabled for non-admins — it is not rendered at all. */}
        {isAdmin ? (
          <button
            type="button"
            className="btn-secondary"
            data-testid="attribute-editor-add-from-catalog"
            onClick={() => setShowCatalog(true)}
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
            onClick={() => setNewSection("")}
          >
            {t("attributes.addSection")}
          </button>
        ) : (
          <input
            className={styles.control}
            data-testid="attribute-editor-new-section-name"
            value={newSection}
            autoFocus
            onChange={(event) => setNewSection(event.target.value)}
            onKeyDown={(event) => {
              if (event.key === "Enter" && newSection.trim()) {
                createEmptySection(newSection);
                setNewSection(null);
              }
              if (event.key === "Escape") setNewSection(null);
            }}
          />
        )}
        {!isGlobal && isCustomized ? (
          <button
            type="button"
            className="btn-danger"
            data-testid="attribute-editor-reset"
            disabled={!isAdmin}
            onClick={() => setConfirmReset(true)}
          >
            {t("attributes.reset")}
          </button>
        ) : null}
        <button
          type="button"
          className="btn-primary"
          data-testid="attribute-editor-save"
          disabled={!isAdmin || saving || !isDirty}
          onClick={() => void handleSave()}
        >
          {t("actions.save")}
        </button>
      </div>

      {error ? (
        <div className={styles.error} role="alert" data-testid="attribute-editor-error">
          {error}
        </div>
      ) : null}
      {toast.message ? (
        // role="status" sits on the toast; the optional undo action is a
        // sibling so it stays reachable. A11Y-10: shared pause/dismiss.
        <Toast
          controller={toast}
          testId="attribute-editor-toast"
          className={styles.toast}
          role="status"
        >
          {pendingUndo ? (
            <button
              type="button"
              className="btn-ghost btn-sm"
              data-testid="attribute-editor-undo"
              onClick={handleUndoMove}
            >
              {t("attributes.reorderUndo")}
            </button>
          ) : null}
        </Toast>
      ) : null}

      {showLayout ? (
        <LayoutFlowEditor
          attributes={attributes}
          sections={sections}
          sectionFlow={sectionFlow}
          emptySections={emptySections}
          readOnly={!isAdmin}
          onSectionFlowChange={handleSectionFlowChange}
          onAttributeFlowChange={handleAttributeFlowChange}
        />
      ) : null}

      <div className={styles.body}>
        {viewMode === "list" ? (
          <AttributeList
            attributes={attributes}
            sections={sections}
            origins={isGlobal ? undefined : origins}
            emptySections={emptySections}
            selected={selected}
            readOnly={!isAdmin}
            onSelect={setSelected}
            onMove={handleMoveAttribute}
            onRenameSection={handleRenameSection}
            onDeleteSection={handleDeleteSection}
            onMoveSection={handleMoveSection}
            onAddAttribute={setCreateSection}
            onDeleteAttribute={requestDeleteAttribute}
            onToggleSectionVisible={handleToggleSectionVisible}
            onSetSectionLayout={handleSetSectionLayout}
          />
        ) : (
          <AttributeTable
            attributes={attributes}
            origins={isGlobal ? undefined : origins}
            selected={selected}
            onSelect={setSelected}
          />
        )}
        {selectedAttribute ? (
          <AttributeInspector
            attribute={selectedAttribute}
            allAttributes={attributes}
            readOnly={!isAdmin}
            onPatch={(patch) =>
              setAttributes((current) =>
                patchAttribute(current, selectedAttribute.name, patch)
              )
            }
            onSectionChange={(nextSection) =>
              handleInspectorSectionChange(selectedAttribute.name, nextSection)
            }
            onRequestRemoveOption={requestRemoveOption}
          />
        ) : null}
      </div>

      <AttributeEditorDialogs
        isAdmin={isAdmin}
        isGlobal={isGlobal}
        itemType={itemType}
        existingAttributeNames={attributes.map((a) => a.name)}
        confirmReset={confirmReset}
        onConfirmReset={() => void handleResetConfirmed()}
        onCancelReset={() => setConfirmReset(false)}
        createSection={createSection}
        onCreateAttribute={handleCreateAttribute}
        onCloseCreateSection={() => setCreateSection(null)}
        deleteTarget={deleteTarget}
        deleteUsageCount={deleteUsageCount}
        deleting={deleting}
        onConfirmDeleteAttribute={() => void confirmDeleteAttribute()}
        onCloseDeleteAttribute={closeDeleteAttribute}
        removeOptionTarget={removeOptionTarget}
        removeOptionUsageCount={removeOptionUsageCount}
        onConfirmRemoveOption={confirmRemoveOption}
        onCloseRemoveOption={closeRemoveOption}
        pendingImport={pendingImport}
        onConfirmImport={handleConfirmImport}
        onCloseImport={() => setPendingImport(null)}
        showCatalog={showCatalog}
        onAddFromCatalog={handleAddFromCatalog}
        onCloseCatalog={() => setShowCatalog(false)}
      />
    </div>
  );
}
