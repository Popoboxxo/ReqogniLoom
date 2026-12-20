/**
 * useAttributeDefinitionDraft — the buffered attribute-definition draft.
 *
 * Extracted from `AttributeEditorPage.tsx` (frontend code-health plan §4.1,
 * package P9, cluster A + the definition lifecycle). It owns everything the
 * page needs to EDIT a definition and everything that decides when an edit is
 * dirty, including the three contracts that must not drift:
 *
 *  1. the dirty snapshot pair — every write goes through `applyDefinition`,
 *     which stores the same (pruned) shape into BOTH the current and the
 *     `loaded` snapshot, so a prune can never fabricate a dirty state;
 *  2. the FE-01 cancel gate — a workspace/type switch starts a second request
 *     while the first is still in flight; a late response must not overwrite
 *     the newer view (or its `loaded` snapshot, which would make the next Save
 *     PUT one workspace's definition over another's);
 *  3. the optimistic lock — `version` is whatever the last read/write returned
 *     and is the precondition every reorder call sends.
 *
 * Deliberately NOT in here:
 *  - export / import / catalog-add (page I/O, the host owns the file input and
 *    the toast wording for them);
 *  - the two destructive confirmation flows (`useAttributeConfirmations`): the
 *    host keeps them, and they mutate this draft through the documented
 *    `setAttributes` / `setError` seams — moving them would have meant
 *    re-pointing the dialogs' props for no gain in this package;
 *  - presentational state (dialogs, `viewMode`, `showLayout`, the file input,
 *    the route/query params) — P10's `AttributeEditorToolbar` is where the
 *    toolbar gets wired to this return value.
 */

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useTranslation } from "react-i18next";

import {
  attributeDefinitionsApi,
  type AttributeItemType,
  type AttributeOrigin,
  type AttributeReorderConflict,
  type AttributeSpec,
  type LayoutToken,
  type NewAttributeInput,
  type SectionLayout,
  type SectionSpec,
} from "../../api/attribute-definitions";
import type { WorkspacePreset } from "../../types";
import type { ToastController } from "../shared/Toast/useToast";
import {
  deleteSectionToken,
  pruneAttributeFlows,
  pruneSectionFlow,
  renameSectionToken,
} from "../shared/ArtifactForm/layout-flow";
import {
  anchorBefore,
  deleteSection,
  deleteSectionSpec,
  indexAfterAnchor,
  moveAnchor,
  moveAttribute,
  moveSection,
  renameSection,
  renameSectionSpec,
  setSectionAttributeFlow,
  setSectionLayout,
  toggleSectionVisible,
} from "./attribute-edits";
import { toUserErrorMessage } from "../../utils/userErrorMessage";

/** Where one attribute must land, as the atomic reorder call describes it
 * (feature #1260): the section plus the neighbour it follows (`null` = front). */
export interface ReorderTarget {
  name: string;
  section: string;
  after: string | null;
}

export interface UseAttributeDefinitionDraftOptions {
  /** The active workspace, or `undefined` while it is still loading. */
  workspaceId: string | undefined;
  /** `true` edits the tenant default, `false` the workspace override. */
  isGlobal: boolean;
  itemType: AttributeItemType;
  preset: WorkspacePreset;
  /**
   * The page's toast controller. The draft only raises the two messages that
   * belong to a definition write (reorder moved / propagated to N workspaces);
   * the host keeps ownership so it can render the toast and clear it for its
   * own flows.
   */
  toast: ToastController;
}

export interface UseAttributeDefinitionDraftResult {
  attributes: AttributeSpec[];
  sections: SectionSpec[];
  /** WS4 #938: `undefined` = the definition stores NO `section_flow`. */
  sectionFlow: LayoutToken[] | undefined;
  /** Sections the user created that hold no attribute yet (view-only state). */
  emptySections: string[];
  selected: string | null;
  origins: Record<string, AttributeOrigin>;
  isDirty: boolean;
  isCustomized: boolean;
  saving: boolean;
  error: string | null;
  /** The definition `version` this editor last read — the optimistic-lock
   * precondition every reorder call sends. */
  version: number | undefined;
  /** The move that reverses the last drop, or `null` (feature #1260). */
  pendingUndo: ReorderTarget | null;

  /**
   * Raw seams. Both exist for callers that own a *different* slice of the same
   * definition: `useAttributeConfirmations` patches one attribute's options and
   * reports failures, and the inspector's `onPatch` is a straight attribute
   * edit. They are the functional-update setters, exactly as the page used them
   * before the extraction.
   */
  setAttributes: React.Dispatch<React.SetStateAction<AttributeSpec[]>>;
  setError: React.Dispatch<React.SetStateAction<string | null>>;
  setSelected: React.Dispatch<React.SetStateAction<string | null>>;

  /** Re-read the definition (also used after an import/catalog copy). */
  load: (isCancelled?: () => boolean) => Promise<void>;
  /**
   * Persist the buffered definition and adopt the server's response as the new
   * clean baseline. Returns the `version` the write produced (the reorder path
   * needs it as its optimistic-lock precondition when it has to flush first),
   * or `null` when the save failed.
   */
  save: () => Promise<number | null>;
  /** Reset a customized workspace override to the tenant default. */
  reset: () => Promise<void>;
  /** Creation is always an immediate API call, then a re-read. */
  createAttribute: (input: NewAttributeInput) => Promise<void>;
  /** Add a section the user created; it holds no attribute until one is added. */
  createEmptySection: (name: string) => void;

  renameSection: (from: string, to: string) => void;
  deleteSection: (name: string) => void;
  moveSection: (name: string, toIndex: number) => void;
  moveAttribute: (name: string, toSection: string, toIndex: number) => void;
  undoMove: () => void;
  toggleSectionVisible: (name: string) => void;
  setSectionLayout: (name: string, layout: SectionLayout) => void;
  setSectionFlow: (next: LayoutToken[]) => void;
  setAttributeFlow: (name: string, flow: LayoutToken[]) => void;
  setInspectorSection: (attributeName: string, nextSection: string) => void;
}

export function useAttributeDefinitionDraft({
  workspaceId,
  isGlobal,
  itemType,
  preset,
  toast,
}: UseAttributeDefinitionDraftOptions): UseAttributeDefinitionDraftResult {
  const { t } = useTranslation();

  const [attributes, setAttributes] = useState<AttributeSpec[]>([]);
  const [loaded, setLoaded] = useState<AttributeSpec[]>([]);
  const [sections, setSections] = useState<SectionSpec[]>([]);
  const [loadedSections, setLoadedSections] = useState<SectionSpec[]>([]);
  /** WS4 #938: `undefined` = the definition stores NO `section_flow` (the
   * additive default; a save must omit the key), `[]` = a stored empty flow. */
  const [sectionFlow, setSectionFlow] = useState<LayoutToken[] | undefined>(undefined);
  const [loadedSectionFlow, setLoadedSectionFlow] = useState<LayoutToken[] | undefined>(undefined);
  const [isCustomized, setIsCustomized] = useState(false);
  /** Feature #1260: the definition `version` this editor last read — the
   * optimistic-lock precondition every reorder call sends. */
  const [version, setVersion] = useState<number | undefined>(undefined);
  /** The move that reverses the last drop, or `null` (feature #1260). Rendered
   * as the toast's "Undo" action; cleared once the toast is dismissed. */
  const [pendingUndo, setPendingUndo] = useState<ReorderTarget | null>(null);
  const [selected, setSelected] = useState<string | null>(null);
  const [emptySections, setEmptySections] = useState<string[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const [origins, setOrigins] = useState<Record<string, AttributeOrigin>>({});
  /** M-1184: which (scope, itemType, preset) the state currently holds, so a
   * switch can drop the previous definition instead of leaving it editable
   * while the new one is in flight. */
  const loadedScopeRef = useRef<string | null>(null);

  /**
   * Store a definition fetched from the server (or just written back), after
   * pruning layout tokens that no longer point at a real section/attribute —
   * e.g. an attribute delete (an immediate API call, not a buffered edit)
   * leaves a stale token in the stored `attribute_flow`. Pruning keeps both
   * the current and the loaded snapshot identical, so this never fabricates a
   * dirty state; the cleaned flow is persisted by the next Save.
   */
  const applyDefinition = useCallback(
    (
      nextAttributes: AttributeSpec[],
      nextSections: SectionSpec[],
      nextFlow: LayoutToken[] | undefined
    ): void => {
      const prunedSections = pruneAttributeFlows(
        nextSections,
        nextAttributes.map((attribute) => attribute.name)
      );
      const sectionNameList: string[] = [];
      for (const section of prunedSections) {
        if (!sectionNameList.includes(section.name)) sectionNameList.push(section.name);
      }
      for (const attribute of nextAttributes) {
        if (!sectionNameList.includes(attribute.section)) {
          sectionNameList.push(attribute.section);
        }
      }
      const prunedFlow = pruneSectionFlow(nextFlow, sectionNameList);
      setAttributes(nextAttributes);
      setLoaded(nextAttributes);
      setSections(prunedSections);
      setLoadedSections(prunedSections);
      setSectionFlow(prunedFlow);
      setLoadedSectionFlow(prunedFlow);
    },
    []
  );

  const load = useCallback(
    async (isCancelled: () => boolean = () => false): Promise<void> => {
      setError(null);
      setPendingUndo(null);
      // M-1184: a workspace/type switch must not leave the PREVIOUS definition
      // on screen (editable, with its `loaded` snapshot) while the new one is
      // in flight — a late edit would be silently overwritten by the response.
      // Only a changed scope resets: a reload after create/import/delete keeps
      // the current view. The `isCancelled` gate below still drops late
      // responses of a superseded request.
      const scopeKey = `${isGlobal ? "global" : (workspaceId ?? "none")}:${itemType}:${preset}`;
      if (loadedScopeRef.current !== scopeKey) {
        loadedScopeRef.current = scopeKey;
        setAttributes([]);
        setLoaded([]);
        setSections([]);
        setLoadedSections([]);
        setSectionFlow(undefined);
        setLoadedSectionFlow(undefined);
        setOrigins({});
        setIsCustomized(false);
        setVersion(undefined);
      }
      try {
        if (isGlobal) {
          const definition = await attributeDefinitionsApi.getGlobal(itemType, preset);
          // FE-01 (#audit 2026-12-04): a workspace/type switch starts a second
          // request while the first is still in flight. Without this gate the
          // late response overwrites the newer view AND its `loaded` snapshot,
          // so the next Save blindly PUTs one workspace's definition over
          // another's. Drop every late response before it touches state.
          if (isCancelled()) return;
          applyDefinition(definition.attributes, definition.sections, definition.section_flow);
          setIsCustomized(false);
          setOrigins({});
          setVersion(definition.version);
        } else {
          if (!workspaceId) return;
          const definition = await attributeDefinitionsApi.getWorkspace(workspaceId, itemType);
          if (isCancelled()) return;
          applyDefinition(definition.attributes, definition.sections, definition.section_flow);
          setIsCustomized(definition.is_customized);
          setOrigins(definition.origins);
          setVersion(definition.version);
        }
      } catch (exc: unknown) {
        if (isCancelled()) return;
        setError(toUserErrorMessage(exc, t));
      }
    },
    [workspaceId, applyDefinition, isGlobal, itemType, preset, t]
  );

  useEffect(() => {
    let cancelled = false;
    void load(() => cancelled);
    return () => {
      cancelled = true;
    };
  }, [load]);

  // Selection/scratch state is scoped to one (itemType, preset) view — carrying
  // it across a switch risks matching an unrelated attribute of the same name
  // on the newly loaded type (e.g. both Risk and Issue have a "title").
  useEffect(() => {
    setSelected(null);
    setEmptySections([]);
    setPendingUndo(null);
  }, [itemType, preset, isGlobal]);

  const isDirty = useMemo(
    () =>
      JSON.stringify(attributes) !== JSON.stringify(loaded) ||
      JSON.stringify(sections) !== JSON.stringify(loadedSections) ||
      JSON.stringify(sectionFlow) !== JSON.stringify(loadedSectionFlow),
    [attributes, loaded, sections, loadedSections, sectionFlow, loadedSectionFlow]
  );

  /**
   * Persist the buffered definition and adopt the server's response as the new
   * clean baseline.
   *
   * Returns the definition `version` the write produced (the reorder path needs
   * it as its optimistic-lock precondition when it has to flush first), or
   * `null` when the save failed.
   */
  const handleSave = useCallback(async (): Promise<number | null> => {
    setSaving(true);
    setError(null);
    toast.clear();
    try {
      if (isGlobal) {
        // `sectionFlow` is passed only when the definition HAS a flow: passing
        // an explicit `[]` for a definition that never had one would store an
        // empty flow and change what backend consumers derive. Same rule for
        // the workspace branch below.
        const result =
          sectionFlow !== undefined
            ? await attributeDefinitionsApi.putGlobal(
                itemType,
                preset,
                attributes,
                sections,
                sectionFlow
              )
            : await attributeDefinitionsApi.putGlobal(itemType, preset, attributes, sections);
        applyDefinition(result.attributes, result.sections, result.section_flow);
        setVersion(result.version);
        if (typeof result.propagated_workspace_count === "number") {
          toast.show(t("attributes.propagated", { count: result.propagated_workspace_count }));
        }
        return result.version;
      }
      if (!workspaceId) return null;
      const result =
        sectionFlow !== undefined
          ? await attributeDefinitionsApi.putWorkspace(
              workspaceId,
              itemType,
              attributes,
              sections,
              sectionFlow
            )
          : await attributeDefinitionsApi.putWorkspace(workspaceId, itemType, attributes, sections);
      applyDefinition(result.attributes, result.sections, result.section_flow);
      setIsCustomized(result.is_customized);
      setOrigins(result.origins);
      setVersion(result.version);
      return result.version;
    } catch (exc: unknown) {
      setError(toUserErrorMessage(exc, t));
      return null;
    } finally {
      setSaving(false);
    }
  }, [
    workspaceId,
    applyDefinition,
    attributes,
    isGlobal,
    itemType,
    preset,
    sectionFlow,
    sections,
    t,
    toast,
  ]);

  const handleReset = useCallback(async (): Promise<void> => {
    if (!workspaceId) return;
    try {
      const result = await attributeDefinitionsApi.resetWorkspace(workspaceId, itemType);
      applyDefinition(result.attributes, result.sections, result.section_flow);
      setIsCustomized(result.is_customized);
      setOrigins(result.origins);
      setVersion(result.version);
    } catch (exc: unknown) {
      setError(toUserErrorMessage(exc, t));
    }
  }, [workspaceId, applyDefinition, itemType, t]);

  // NOTE (deviation from the plan's literal snippet): `renameSection` and
  // `deleteSection` can throw. Calling them from INSIDE a `setState` updater
  // (`setAttributes((current) => renameSection(current, ...))`, as the plan's
  // own snippet did) does not work — React invokes that updater during its
  // own render pass, outside this function's call stack, so the surrounding
  // try/catch never sees the throw and it becomes an uncaught render-phase
  // error instead of a caught, displayed `attribute-editor-error`
  // (live-reproduced by the "refuses to delete a section that still holds
  // attributes" test). Validating synchronously against the already-known
  // `attributes` state before calling `setAttributes` fixes it.
  const handleRenameSection = useCallback(
    (from: string, to: string): void => {
      setError(null);
      try {
        const next = renameSection(attributes, from, to);
        setAttributes(next);
        setSections((current) => renameSectionSpec(current, from, to));
        // WS4 #938 (scope rule 5): a section rename must rename its
        // `section_flow` token too, or the flow points at a name that no
        // longer exists. Renaming onto an existing section drops the source
        // token (same merge semantics `renameSectionSpec` applies).
        setSectionFlow((current) => renameSectionToken(current, from, to));
        setEmptySections((current) =>
          current.map((s) => (s === from ? to.trim() : s)).filter(Boolean)
        );
      } catch (exc: unknown) {
        setError(exc instanceof Error ? exc.message : String(exc));
      }
    },
    [attributes]
  );

  const handleDeleteSection = useCallback(
    (name: string): void => {
      setError(null);
      try {
        // Throws when the section still holds attributes — spec section 6.1
        // allows deleting an EMPTY section only.
        const next = deleteSection(attributes, name);
        setAttributes(next);
        setSections((current) => deleteSectionSpec(current, name));
        // WS4 #938 (scope rule 5): drop the deleted section's flow token.
        setSectionFlow((current) => deleteSectionToken(current, name));
        setEmptySections((current) => current.filter((s) => s !== name));
      } catch (exc: unknown) {
        setError(exc instanceof Error ? exc.message : String(exc));
      }
    },
    [attributes]
  );

  const handleMoveSection = useCallback((name: string, toIndex: number): void => {
    setAttributes((current) => moveSection(current, name, toIndex));
  }, []);

  const handleCreateEmptySection = useCallback((name: string): void => {
    setEmptySections((current) => [...current, name.trim()]);
  }, []);

  /**
   * Persist one move through the atomic reorder endpoint (feature #1260) and
   * adopt the server's re-normalized definition as the new clean baseline.
   *
   * `undoMove` is the move that reverses this one; it is offered as the toast's
   * "Undo" action (`null` when this call IS the undo).
   *
   * Buffered edits are flushed first: a move hits the server immediately, and
   * adopting the response afterwards would otherwise discard unsaved inspector
   * edits.
   */
  const persistReorder = useCallback(
    async (move: ReorderTarget, undoMove: ReorderTarget | null, toIndex: number): Promise<void> => {
      const snapshot = attributes;
      const optimistic = !isDirty;
      // M-1185: the list this call optimistically wrote, so the rollback below
      // can tell "still exactly our move" from "a concurrent edit landed".
      const optimisticList = optimistic
        ? moveAttribute(snapshot, move.name, move.section, toIndex)
        : null;
      let currentVersion = version;
      if (optimistic && optimisticList) {
        // Instant feedback; the server response below replaces it with the
        // canonical (re-normalized) list.
        setAttributes(optimisticList);
      } else {
        const flushedVersion = await handleSave();
        if (flushedVersion === null) return;
        currentVersion = flushedVersion;
      }

      setError(null);
      toast.clear();
      try {
        if (isGlobal) {
          const result = await attributeDefinitionsApi.reorderGlobal(itemType, preset, {
            ...move,
            version: currentVersion,
          });
          applyDefinition(result.attributes, result.sections, result.section_flow);
          setVersion(result.version);
        } else if (workspaceId) {
          const result = await attributeDefinitionsApi.reorderWorkspace(workspaceId, itemType, {
            ...move,
            version: currentVersion,
          });
          applyDefinition(result.attributes, result.sections, result.section_flow);
          setVersion(result.version);
          setIsCustomized(result.is_customized);
          setOrigins(result.origins);
        } else {
          return;
        }
        setPendingUndo(undoMove);
        toast.show(t("attributes.reorderMoved", { name: move.name }));
      } catch (exc: unknown) {
        if (optimisticList) {
          // M-1185: restore the snapshot only while the list still is exactly
          // the optimistic result. If an edit landed in the meantime, rolling
          // back would discard it — keep the newer state instead.
          setAttributes((current) =>
            JSON.stringify(current) === JSON.stringify(optimisticList) ? snapshot : current
          );
        }
        // 409 with the server state (`current`): someone else moved something
        // in the meantime. Reload that state and say so, instead of pretending
        // the drop landed.
        if ((exc as AttributeReorderConflict | null)?.current) {
          await load();
          setError(t("attributes.reorderConflict"));
        } else {
          setError(toUserErrorMessage(exc, t));
        }
      }
    },
    [
      workspaceId,
      applyDefinition,
      attributes,
      handleSave,
      isDirty,
      isGlobal,
      itemType,
      load,
      preset,
      t,
      toast,
      version,
    ]
  );

  // A drag/drop or an up/down/other-section button on one row (feature #1260).
  // The position travels as the NAME of the neighbour it follows, not as an
  // index: that is what lets the server resolve a sparse key from its own
  // current state (two editors in one section cannot overwrite each other).
  const handleMoveAttribute = useCallback(
    (name: string, toSection: string, toIndex: number): void => {
      const original = attributes.find((a) => a.name === name);
      if (!original) return;
      const undoMove: ReorderTarget = {
        name,
        section: original.section,
        after: anchorBefore(attributes, name),
      };
      const after = moveAnchor(attributes, name, toSection, toIndex);
      void persistReorder({ name, section: toSection, after }, undoMove, toIndex);
    },
    [attributes, persistReorder]
  );

  const handleUndoMove = useCallback((): void => {
    const undoMove = pendingUndo;
    if (!undoMove) return;
    setPendingUndo(null);
    void persistReorder(
      undoMove,
      null,
      indexAfterAnchor(attributes, undoMove.name, undoMove.section, undoMove.after)
    );
  }, [attributes, pendingUndo, persistReorder]);

  const handleToggleSectionVisible = useCallback((name: string): void => {
    setSections((current) => toggleSectionVisible(current, name));
  }, []);

  const handleSetSectionLayout = useCallback((name: string, layout: SectionLayout): void => {
    setSections((current) => setSectionLayout(current, name, layout));
  }, []);

  // WS4 #938: the layout editor's two write paths — both stay local buffered
  // edits (dirty state + normal Save PUT), never an immediate API call.
  const handleSectionFlowChange = useCallback((next: LayoutToken[]): void => {
    setSectionFlow(next);
  }, []);

  const handleAttributeFlowChange = useCallback((name: string, flow: LayoutToken[]): void => {
    setSections((current) => setSectionAttributeFlow(current, name, flow));
  }, []);

  // The inspector's free-text section field moves a single attribute into a
  // (possibly new) section, same as a drag in `AttributeList` — so it must
  // renumber `order` via `moveAttribute` too, not a raw `patchAttribute`
  // (which left the old `order` behind and could tie with an existing
  // attribute in the target section). Reuses the same empty-name guard and
  // error display as `handleRenameSection` for consistency.
  const handleInspectorSectionChange = useCallback(
    (attributeName: string, nextSection: string): void => {
      const clean = nextSection.trim();
      if (!clean) {
        setError(t("attributes.sectionNameRequired"));
        return;
      }
      setError(null);
      setAttributes((current) =>
        moveAttribute(current, attributeName, clean, Number.MAX_SAFE_INTEGER)
      );
    },
    [t]
  );

  // Creation is always an immediate API call (Task 1/2's create endpoints),
  // never a locally-buffered edit like moveAttribute/patchAttribute below —
  // the new attribute needs a real row (workspace-only rows have no
  // source_global counterpart to stage against). Refetches on success so the
  // rest of the page reflects the server's normalized entry.
  const handleCreateAttribute = useCallback(
    async (input: NewAttributeInput): Promise<void> => {
      if (isGlobal) {
        await attributeDefinitionsApi.createGlobalAttribute(itemType, preset, input);
      } else {
        if (!workspaceId) return;
        await attributeDefinitionsApi.createWorkspaceAttribute(workspaceId, itemType, input);
      }
      await load();
    },
    [workspaceId, isGlobal, itemType, preset, load]
  );

  return {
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
    version,
    pendingUndo,

    setAttributes,
    setError,
    setSelected,

    load,
    save: handleSave,
    reset: handleReset,
    createAttribute: handleCreateAttribute,
    createEmptySection: handleCreateEmptySection,

    // The public names follow the plan's proposed return shape; the internal
    // `handle*` names keep the diff against the page readable.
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
  };
}
