/**
 * ARCH-L1-001 ReactFrontend — IcdView (REQ-L0-017, REQ-L1-028, REQ-L2-ICD-001) — Container.
 *
 * leaf_id: COMP-RF-001 (NavigationShell — gated by preset)
 * req_id:  REQ-L0-017 (Rekursive Architektur-Hierarchie mit versionierten ICDs),
 *          REQ-L1-028 (ICD-Verwaltung),
 *          REQ-L2-ICD-001 (CRUD + immutable Versioning),
 *          REQ-002 (Split-View Layout),
 *          REQ-050 (Container/Presenter decomposition)
 *
 * Interface Control Document management in a split-view layout:
 *   - Left panel: list of all ICDs in the active workspace (+ create button)
 *   - Divider: 4px resizable
 *   - Right panel: create form OR the IcdDetailPane presenter (version history,
 *     "New Version" flow and traceability sidebar)
 *
 * Data-fetching lives in useIcdData (TanStack Query); this container owns only
 * UI + form state and orchestrates create / new-version.
 *
 * NOTE: Past versions are immutable. There is no DELETE button — the DB
 * trigger `trg_icd_version_immutable` (ADR-ICD-01) makes deletion a
 * privileged trigger-bypassing operation, not exposed in the UI.
 * Use "archive" / "supersede" semantics via the new-version flow.
 */

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { useParams, useNavigate } from "react-router-dom";
import {
  type CreateIcdPayload,
  type Icd,
  type NewVersionPayload,
} from "../../api/icds";
import type { ArchitectureElement } from "../../types";
import { SplitView } from "../SplitView/SplitView";
import { PageHeader } from "../shared/PageHeader";
import { Dialog } from "../shared/Dialog";
import { FormField } from "../shared/FormField";
import { fieldErrorsFromException } from "../shared/ArtifactForm/field-errors";
import { useFieldContract } from "../../hooks/useFieldContract";
import { IcdDetailPane } from "./IcdDetailPane";
import { IcdList } from "./IcdList";
import { useIcdData } from "./useIcdData";
import {
  joinListField,
  parseListField,
  shortId,
} from "./icd-view-shared";
import styles from "./IcdView.module.css";
import { toUserErrorMessage } from "../../utils/userErrorMessage";

export default function IcdView(): JSX.Element {
  const { t } = useTranslation();
  const { id: routeId } = useParams<{ id?: string }>();
  const navigate = useNavigate();

  const {
    icds,
    architectureElements,
    isLoading,
    isLoadingArch,
    isLoadingDetail,
    error,
    selectedDetail,
    createIcd,
    createVersion,
    refreshList,
    refreshDetail,
  } = useIcdData(routeId);

  // ---- UI + form state -----------------------------------------------------
  const [showCreate, setShowCreate] = useState(false);
  const [showNewVersion, setShowNewVersion] = useState(false);
  const [isSaving, setIsSaving] = useState(false);
  const [formError, setFormError] = useState<string | null>(null);
  // GitHub #1392: per-field half of a rejected create (`details[].field`), so
  // the message appears under the control instead of only in the banner.
  const [formFieldErrors, setFormFieldErrors] = useState<Record<string, string[]>>({});
  // GitHub #1393/#1392: required + `maxLength` from the workspace's own
  // configuration (`Icd.name` is required, 500 characters; the two endpoint
  // selections are required too).
  const { field } = useFieldContract('Icd', { enabled: showCreate });

  // Create form fields
  const [formName, setFormName] = useState("");
  const [formSource, setFormSource] = useState("");
  const [formTarget, setFormTarget] = useState("");
  const [formDirection, setFormDirection] = useState<
    "unidirectional" | "bidirectional"
  >("unidirectional");
  const [formInterfaceType, setFormInterfaceType] = useState("");
  const [formContract, setFormContract] = useState("");
  const [formPre, setFormPre] = useState("");
  const [formPost, setFormPost] = useState("");
  const [formInv, setFormInv] = useState("");

  // New-version form fields (pre-filled with current values)
  const [nvDirection, setNvDirection] = useState<
    "unidirectional" | "bidirectional"
  >("unidirectional");
  const [nvInterfaceType, setNvInterfaceType] = useState("");
  const [nvContract, setNvContract] = useState("");
  const [nvPre, setNvPre] = useState("");
  const [nvPost, setNvPost] = useState("");
  const [nvInv, setNvInv] = useState("");

  // Pre-fill the new-version form whenever the selected detail (re)loads.
  useEffect(() => {
    if (!selectedDetail) return;
    setNvDirection(selectedDetail.direction ?? "unidirectional");
    setNvInterfaceType(selectedDetail.interface_type ?? "");
    setNvContract(selectedDetail.semantic_description ?? "");
    setNvPre(joinListField(selectedDetail.preconditions));
    setNvPost(joinListField(selectedDetail.postconditions));
    setNvInv(joinListField(selectedDetail.invariants));
  }, [selectedDetail]);

  // ---- Handlers ------------------------------------------------------------

  const resetCreateForm = (): void => {
    setFormName("");
    setFormSource("");
    setFormTarget("");
    setFormDirection("unidirectional");
    setFormInterfaceType("");
    setFormContract("");
    setFormPre("");
    setFormPost("");
    setFormInv("");
    setFormError(null);
    setFormFieldErrors({});
  };

  const handleSelectIcd = (icd: Icd): void => {
    setShowNewVersion(false);
    setShowCreate(false);
    navigate(`/icds/${icd.id}`);
  };

  const openCreateForm = useCallback((): void => {
    setShowCreate(true);
    setShowNewVersion(false);
    setFormError(null);
    setFormFieldErrors({});
  }, []);

  // F-08 (Dialog migration): Escape / backdrop click / × must discard the
  // draft exactly like the existing Cancel button.
  const handleCancelCreate = useCallback((): void => {
    setShowCreate(false);
    resetCreateForm();
  }, []);

  // F-08: initial-focus target for Dialog's focus trap — the form's first
  // real field (name input), not Dialog's own × close button.
  const icdNameInputRef = useRef<HTMLInputElement | null>(null);

  // REQ-173: a workflow transition mutates the ICD's status server-side, so
  // refresh the detail (badge label) and the list (any status column) after it.
  const handleWorkflowTransition = useCallback((): void => {
    void refreshDetail();
    void refreshList();
  }, [refreshDetail, refreshList]);

  const handleCreate = useCallback(async (): Promise<void> => {
    if (!formName.trim()) {
      setFormError(t("icds.nameRequired"));
      setFormFieldErrors({ name: [t("icds.nameRequired")] });
      return;
    }
    if (!formSource) {
      setFormError(t("icds.sourceRequired"));
      setFormFieldErrors({ source_element_id: [t("icds.sourceRequired")] });
      return;
    }
    if (!formTarget) {
      setFormError(t("icds.targetRequired"));
      setFormFieldErrors({ target_element_id: [t("icds.targetRequired")] });
      return;
    }
    if (formSource === formTarget) {
      setFormError(t("traceability.sameEndpoints"));
      setFormFieldErrors({ target_element_id: [t("traceability.sameEndpoints")] });
      return;
    }

    setIsSaving(true);
    setFormError(null);
    setFormFieldErrors({});
    const payload: Omit<CreateIcdPayload, "workspace_id"> = {
      name: formName.trim(),
      source_element_id: formSource,
      target_element_id: formTarget,
      direction: formDirection,
      interface_type: formInterfaceType.trim(),
      semantic_description: formContract,
      preconditions: parseListField(formPre),
      postconditions: parseListField(formPost),
      invariants: parseListField(formInv),
    };
    try {
      const created = await createIcd(payload);
      setShowCreate(false);
      resetCreateForm();
      navigate(`/icds/${created.id}`);
    } catch (err) {
      const message = toUserErrorMessage(err, t, t("icds.createFailed"));
      setFormError(message);
      setFormFieldErrors(fieldErrorsFromException(err, message));
    } finally {
      setIsSaving(false);
    }
  }, [
    formName,
    formSource,
    formTarget,
    formDirection,
    formInterfaceType,
    formContract,
    formPre,
    formPost,
    formInv,
    t,
    createIcd,
    navigate,
  ]);

  const handleNewVersion = useCallback(async (): Promise<void> => {
    if (!routeId) return;
    setIsSaving(true);
    setFormError(null);
    const payload: NewVersionPayload = {
      direction: nvDirection,
      interface_type: nvInterfaceType.trim(),
      semantic_description: nvContract,
      preconditions: parseListField(nvPre),
      postconditions: parseListField(nvPost),
      invariants: parseListField(nvInv),
    };
    try {
      await createVersion(routeId, payload);
      setShowNewVersion(false);
    } catch (err) {
      setFormError(toUserErrorMessage(err, t, t("icds.newVersionFailed")));
    } finally {
      setIsSaving(false);
    }
  }, [
    routeId,
    nvDirection,
    nvInterfaceType,
    nvContract,
    nvPre,
    nvPost,
    nvInv,
    t,
    createVersion,
  ]);

  // ---- Derived data --------------------------------------------------------

  const architectureById = useMemo(() => {
    const m = new Map<string, ArchitectureElement>();
    for (const el of architectureElements) m.set(el.id, el);
    return m;
  }, [architectureElements]);

  const artifactLabel = useCallback(
    (id: string): string => {
      const el = architectureById.get(id);
      if (el) return `${el.title} (${el.element_type})`;
      return shortId(id);
    },
    [architectureById],
  );

  // ---- Render: loading / error states --------------------------------------

  // Issue #2124: the loading and error states used to replace the whole page,
  // header included — /icds therefore had 0 <h1> until the first list response
  // arrived (and after a failed load). Both keep the <PageHeader> now.
  if (isLoading) {
    return (
      <div data-testid="icd-view">
        <PageHeader title={t("icds.title")} />
        <p
          role="status"
          className={styles.viewLoading}
        >
          {t("loading")}
        </p>
      </div>
    );
  }

  if (error && !routeId) {
    return (
      <div data-testid="icd-view">
        <PageHeader title={t("icds.title")} />
        <div role="alert" className={styles.errorPanel}>
          <p className={styles.errorPanelText}>{error}</p>
          <button
            onClick={() => navigate(0)}
            className={`btn-secondary ${styles.reloadButton}`}
          >
            {t("actions.reload")}
          </button>
        </div>
      </div>
    );
  }

  // ---- Render: split-view ----------------------------------------------------

  return (
    <div
      data-testid="icd-view"
      className={styles.root}
    >
      {/* 12.1: exactly one <h1>, always-visible summary, one primary action
          — replaces the bare <h3>({count}) header that used to live inline
          in the left panel. */}
      <PageHeader
        title={t("icds.title")}
        summary={t("icds.summary", { count: icds.length })}
        primaryAction={{
          label: t("icds.create"),
          prefixWithPlus: true,
          onClick: openCreateForm,
          testId: "create-icd-btn",
        }}
      />

      <div className={styles.splitHost}>
      <SplitView
        minWidths={[280, 520]}
        list={
          <IcdList
            items={icds}
            selectedId={!showCreate ? routeId : undefined}
            onSelect={handleSelectIcd}
            onCreateNew={openCreateForm}
          />
        }
        detail={
          showCreate ? (
          // F-08 (Dialog migration): wrapped in the shared Dialog primitive
          // (GESAMTTEST_BERICHT 2026-08-21 §5 finding 8); form markup unchanged.
          <Dialog
            title={t("icds.create")}
            onClose={handleCancelCreate}
            initialFocusRef={icdNameInputRef}
            size="lg"
            testId="create-icd-dialog"
          >
          <div data-testid="create-icd-form" className={styles.createForm}>
            <h3
              className={styles.createHeading}
            >
              + {t("icds.create")}
            </h3>

            {!isLoadingArch && architectureElements.length < 2 && (
              <p
                data-testid="icd-needs-elements-hint"
                className={styles.needsElementsHint}
              >
                {t("icds.needsElementsHint")}
              </p>
            )}

            {/* #1393: all three are required on the server (the view returns
                `400 … "name, workspace_id, source_element_id,
                target_element_id are required"`); #1392 adds the name's own
                500-character bound. */}
            <FormField
              htmlFor="icd-name"
              label={t("icds.nameLabel")}
              required={field("name").required}
              error={formFieldErrors.name?.join(", ")}
              labelClassName={styles.fieldLabel}
            >
              <input
                id="icd-name"
                data-testid="icd-name-input"
                ref={icdNameInputRef}
                type="text"
                value={formName}
                onChange={(e) => setFormName(e.target.value)}
                placeholder={t("icds.namePlaceholder")}
                className={styles.fieldInput}
                {...field("name").controlProps}
              />
            </FormField>

            <FormField
              htmlFor="icd-source"
              label={t("icds.source")}
              required={field("source_element_id").required}
              error={formFieldErrors.source_element_id?.join(", ")}
              labelClassName={styles.fieldLabel}
            >
              <select
                id="icd-source"
                data-testid="icd-source-select"
                value={formSource}
                onChange={(e) => setFormSource(e.target.value)}
                disabled={isLoadingArch && architectureElements.length === 0}
                className={styles.fieldInput}
                {...field("source_element_id").selectProps}
              >
                <option value="">
                  {isLoadingArch && architectureElements.length === 0
                    ? t("loading")
                    : t("icds.selectSource")}
                </option>
                {architectureElements.map((el) => (
                  <option key={el.id} value={el.id}>
                    {el.title} ({el.element_type})
                  </option>
                ))}
              </select>
            </FormField>

            <FormField
              htmlFor="icd-target"
              label={t("icds.target")}
              required={field("target_element_id").required}
              error={formFieldErrors.target_element_id?.join(", ")}
              labelClassName={styles.fieldLabel}
            >
              <select
                id="icd-target"
                data-testid="icd-target-select"
                value={formTarget}
                onChange={(e) => setFormTarget(e.target.value)}
                disabled={isLoadingArch && architectureElements.length === 0}
                className={styles.fieldInput}
                {...field("target_element_id").selectProps}
              >
                <option value="">
                  {isLoadingArch && architectureElements.length === 0
                    ? t("loading")
                    : t("icds.selectTarget")}
                </option>
                {architectureElements.map((el) => (
                  <option key={el.id} value={el.id}>
                    {el.title} ({el.element_type})
                  </option>
                ))}
              </select>
            </FormField>

            <label htmlFor="icd-direction" className={styles.fieldLabel}>
              {t("icds.direction")}
            </label>
            <select
              id="icd-direction"
              data-testid="icd-direction-select"
              value={formDirection}
              onChange={(e) =>
                setFormDirection(
                  e.target.value as "unidirectional" | "bidirectional",
                )
              }
              className={styles.fieldInput}
            >
              <option value="unidirectional">
                {t("icds.directionUnidirectional")}
              </option>
              <option value="bidirectional">
                {t("icds.directionBidirectional")}
              </option>
            </select>

            <label htmlFor="icd-interface-type" className={styles.fieldLabel}>
              {t("icds.interfaceType")}
            </label>
            <select
              id="icd-interface-type"
              data-testid="icd-interface-type-select"
              value={formInterfaceType}
              onChange={(e) => setFormInterfaceType(e.target.value)}
              className={styles.fieldInput}
            >
              <option value="">{t("icds.selectInterfaceType")}</option>
              <option value="provides">Provides</option>
              <option value="requires">Requires</option>
              <option value="event-in">Event In</option>
              <option value="event-out">Event Out</option>
              <option value="data">Data</option>
              <option value="control">Control</option>
            </select>

            <label htmlFor="icd-contract" className={styles.fieldLabel}>
              {t("icds.contract")}
            </label>
            <textarea
              id="icd-contract"
              data-testid="icd-contract-textarea"
              value={formContract}
              onChange={(e) => setFormContract(e.target.value)}
              placeholder={t("icds.contractPlaceholder")}
              rows={4}
              className={styles.fieldTextarea}
            />

            <label htmlFor="icd-preconditions" className={styles.fieldLabel}>
              {t("icds.preconditions")}
            </label>
            <textarea
              id="icd-preconditions"
              data-testid="icd-preconditions-input"
              value={formPre}
              onChange={(e) => setFormPre(e.target.value)}
              rows={2}
              className={styles.fieldTextarea}
              placeholder={t("icds.onePerLinePlaceholder")}
            />

            <label htmlFor="icd-postconditions" className={styles.fieldLabel}>
              {t("icds.postconditions")}
            </label>
            <textarea
              id="icd-postconditions"
              data-testid="icd-postconditions-input"
              value={formPost}
              onChange={(e) => setFormPost(e.target.value)}
              rows={2}
              className={styles.fieldTextarea}
              placeholder={t("icds.onePerLinePlaceholder")}
            />

            <label htmlFor="icd-invariants" className={styles.fieldLabel}>
              {t("icds.invariants")}
            </label>
            <textarea
              id="icd-invariants"
              data-testid="icd-invariants-input"
              value={formInv}
              onChange={(e) => setFormInv(e.target.value)}
              rows={2}
              className={styles.fieldTextarea}
              placeholder={t("icds.onePerLinePlaceholder")}
            />

            {formError && (
              <p
                role="alert"
                data-testid="create-icd-error"
                className={styles.formError}
              >
                {formError}
              </p>
            )}

            <div
              className={styles.formActions}
            >
              <button
                type="button"
                data-testid="create-icd-submit"
                onClick={() => void handleCreate()}
                disabled={
                  isSaving || isLoadingArch || architectureElements.length < 2
                }
                className={`${styles.submitButton} ${
                  isSaving || isLoadingArch
                    ? styles.submitButtonDisabled
                    : styles.submitButtonEnabled
                }`}
              >
                {isSaving ? t("actions.saving") : t("actions.save")}
              </button>
              <button
                type="button"
                onClick={handleCancelCreate}
                className={styles.cancelButton}
              >
                {t("actions.cancel")}
              </button>
            </div>
          </div>
          </Dialog>
        ) : routeId && isLoadingDetail ? (
          <p
            role="status"
            className={styles.detailLoading}
          >
            {t("loading")}
          </p>
        ) : routeId && selectedDetail ? (
          <IcdDetailPane
            detail={selectedDetail}
            allICDs={icds}
            artifactLabel={artifactLabel}
            onSelectIcd={(id) => navigate(`/icds/${id}`)}
            showNewVersion={showNewVersion}
            setShowNewVersion={setShowNewVersion}
            formError={formError}
            setFormError={setFormError}
            isSaving={isSaving}
            onNewVersion={() => void handleNewVersion()}
            nvDirection={nvDirection}
            setNvDirection={setNvDirection}
            nvInterfaceType={nvInterfaceType}
            setNvInterfaceType={setNvInterfaceType}
            nvContract={nvContract}
            setNvContract={setNvContract}
            nvPre={nvPre}
            setNvPre={setNvPre}
            nvPost={nvPost}
            setNvPost={setNvPost}
            nvInv={nvInv}
            setNvInv={setNvInv}
            onWorkflowTransition={handleWorkflowTransition}
          />
        ) : (
          // #2218: no route selection → no detail pane; the list takes the
          // full content width. The old placeholder occupied 57 % of the page.
          null
          )
        }
      />
      </div>
    </div>
  );
}
