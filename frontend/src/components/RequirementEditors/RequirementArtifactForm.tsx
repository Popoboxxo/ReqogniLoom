/**
 * Requirement editor on the definition-driven renderer — last of the seven
 * (spec section 6.2), because it carried the most special cases.
 *
 * What is NOT here on purpose: derive, generate-test-case and find-similar are
 * actions on a requirement, not attributes of one. They stay in
 * RequirementEditors as siblings of this form, the same boundary the Need and
 * Architecture migrations drew.
 *
 * change_reason (REQ-162, Task 25): unlike the six prior waves, this is the
 * first adapter to opt into the shared `ArtifactForm`'s own `requiresChangeReason`
 * prop rather than rolling a bespoke sibling field (`NeedArtifactForm`, Task
 * 23) — the capability now lives in the shared renderer so every type can opt
 * in, but only Requirement is wired up to it here.
 *
 * custom_fields (REQ-L2-AS-037): the deleted `RequirementForm` rendered a
 * free-form `<CustomFieldsEditor>` for `custom_fields` — no `kind: "extended"`
 * attribute exists for Requirement, so the definition-driven renderer has no
 * way to draw it. Same scope boundary as `TestCaseArtifactForm`/
 * `NeedArtifactForm` (Tasks 22/23): the editor lives in `RequirementEditors`
 * as a sibling of this form, its current draft comes in via the
 * `customFields` prop, and `onSave` below UNCONDITIONALLY OVERWRITES the
 * patch's `custom_fields` with it — never a merge against a stale baseline
 * (Task 23 fix round 4, F-1: a merge silently resurrects deleted/renamed
 * keys).
 */

import type { AttributeSpec } from "../../api/attribute-definitions";
import { requirementsApi } from "../../api/requirements";
import { workflowTransitionsApi } from "../../api/workflow-transitions";
import { useWorkspace } from "../../context/WorkspaceContext";
import { useInitialFormValues } from "../../hooks/useInitialFormValues";
import { useQualityBadge } from "../../queries/quality";
import { REQ_CATEGORY_OPTIONS, type Requirement } from "../../types";
import {
  ArtifactForm,
  stripNonEditableCustomFields,
  withSaveWarnings,
  withoutWriteWarnings,
  type ArtifactFormValues,
} from "../shared/ArtifactForm";
import { QualityBadge } from "../shared/QualityBadge";
import { QualityPanel } from "../shared/QualityPanel";
import { WorkflowStatusEditor } from "../WorkflowStatusEditor";

/**
 * Server-owned fields the form must never send back.
 *
 * `uid` (Task 19 C-1 fix round, applies to every item type): a real, visible
 * attribute (bootstrap marks it editable=false, so ArtifactForm renders no
 * input for it) but still spread into the PATCH body from `initialValues` —
 * and `uid` is in `_PROTECTED_PATCH_FIELDS`
 * (backend/rest_api/mixins/workflow_transitions.py), which rejects any PATCH
 * carrying it with a 400. This client-side exclude is defense-in-depth on
 * top of the shared backend fix.
 *
 * `parent_id`/`suspect`: the hierarchy is owned by the tree, not by this form.
 * `RequirementService.update_requirement()` *does* accept and apply `parent_id`
 * since P0/P1 (omitted = leave, `None` = detach), and re-derives `level` for the
 * moved subtree — but a generic PATCH is not the way to move an artifact: the
 * move endpoint (`POST /artifacts/{id}/move/`) is the single write path and it
 * also carries the sibling position (`sort_key`). Sending `parent_id` from this
 * form would therefore be a second, positionless write path for the same
 * change, so the field stays excluded. `suspect` is read-only server-side, set
 * only by `TraceLinkService.propagate_suspect_status`.
 *
 * `atomicity_warning`: a `SerializerMethodField` (IEEE 29148 §5.2.4
 * non-blocking hint) — inherently read-only to DRF, silently dropped from
 * `validated_data` regardless, but excluded here too so the PATCH body a real
 * live GET->PATCH round-trip emits does not carry a value the server can
 * never accept back, matching the same defensive-exclude convention every
 * other adapter (`RiskArtifactForm`'s `rpn`, `IssueArtifactForm`'s
 * `assignee`) already applies to its own type's derived/computed fields.
 *
 * `baseline_drift` (#399): an additive, read-only response annotation the
 * requirement `retrieve` view attaches to the GET body for the editor header's
 * drift badge (backend/rest_api/views.py). It is not a serializer field at
 * all, so `RequirementViewSet.partial_update` rejects any PATCH carrying it
 * with `Unknown field 'baseline_drift'`
 * (backend/rest_api/mixins/workflow_transitions.py). It must stay in the GET
 * response — the badge consumes it — but must never ride along on the PATCH,
 * exactly like `TestCaseArtifactForm`'s `baseline_drift` (#424).
 */
const READ_ONLY_KEYS = new Set([
  "id",
  "workspace_id",
  "tenant_id",
  "version",
  "created_at",
  "updated_at",
  "artifact_id",
  "uid",
  "status",
  "parent_id",
  "suspect",
  "atomicity_warning",
  "baseline_drift",
  // The write-only reaction-rule envelope (SPEC-reaction-rules 6.4): never a
  // stored field, so it must never be echoed back on a PATCH.
  "warnings",
]);

/**
 * Issue #889: keep the detail form's `category` on the same enum the create
 * dialog and the list filter use.
 *
 * `Requirement.category` is a `CharField(max_length=64, blank=True)` with no
 * Django `choices`, so introspection produces `type: "text"` with empty
 * `options` and the form rendered a free-text input. A value typed there was
 * unfindable through the list filter, which only recognizes `REQ_CATEGORIES`.
 * The override promotes exactly that one attribute to the shared enum; every
 * other attribute keeps the server's definition untouched. Module-level so the
 * object identity stays stable across renders (see `ArtifactFormProps
 * .attributeOverrides`).
 */
export const REQUIREMENT_ATTRIBUTE_OVERRIDES: Record<string, Partial<AttributeSpec>> = {
  category: { type: "enum", options: REQ_CATEGORY_OPTIONS },
};

export function requirementToFormValues(requirement: Requirement): ArtifactFormValues {
  const { custom_fields: customFields, ...rest } = withoutWriteWarnings(
    requirement as unknown as Record<string, unknown>
  );
  return {
    ...rest,
    custom_fields: (customFields as Record<string, unknown>) ?? {},
  };
}

export function formValuesToRequirementPatch(values: ArtifactFormValues): Record<string, unknown> {
  const patch: Record<string, unknown> = {};
  for (const [key, value] of Object.entries(values)) {
    if (READ_ONLY_KEYS.has(key)) continue;
    patch[key] = value;
  }
  return patch;
}

export interface RequirementArtifactFormProps {
  requirement: Requirement;
  onSaved: () => void;
  onDeleted: () => void;
  onDirtyChange?: (isDirty: boolean) => void;
  /** Current value of the sibling `CustomFieldsEditor` RequirementEditors
   *  renders next to this form. Falls back to `requirement.custom_fields` so
   *  the form still works standalone (e.g. in tests that mount it directly). */
  customFields?: Record<string, unknown>;
  /**
   * #2602: a viewer (no write role) gets the form in read mode instead of a
   * fully editable form with an active Save button. `RequirementEditors`
   * resolves the role (`useHasRole`) and passes the verdict down, so this
   * component stays role-source free and testable without an AuthProvider.
   *
   * Read mode disables every field and drops the Save/Deprecate actions
   * (`ArtifactForm`'s `mode="read"`), which is the same contract the
   * document reading view already uses. It is UX only: the server remains the
   * enforcement point, and a rejected write still surfaces its error banner.
   */
  readOnly?: boolean;
  /**
   * I3: whether the workflow status editor stays interactive. The lifecycle is
   * not a data field: an approver holds no editor role (so `readOnly` locks the
   * fields) but may still run workflow transitions
   * (`hasRole("editor") || hasRole("approver")` is the repo-wide gate, see
   * `ChangeRequestDetailView`).
   *
   * Defaults to `!readOnly`, i.e. exactly the previous behaviour: read mode
   * disabled the embedded editor, edit mode left it enabled. When it is `true`
   * while `readOnly` is `true`, the embedded instance is suppressed and the
   * same editor is mounted once at the top of the form with its own enable
   * decision — `ArtifactForm` disables every control of a read-mode form as a
   * whole, so the two concerns cannot be split through its `mode` prop alone.
   */
  canTransitionWorkflow?: boolean;
}

export function RequirementArtifactForm({
  requirement,
  onSaved,
  onDeleted,
  onDirtyChange,
  customFields,
  readOnly = false,
  canTransitionWorkflow,
}: RequirementArtifactFormProps): JSX.Element {
  const { activeWorkspace } = useWorkspace();
  const initialValues = useInitialFormValues(requirement, requirementToFormValues);
  const quality = useQualityBadge(
    requirement.workspace_id,
    "Requirement",
    requirement.id,
    requirement.version
  );
  const workflowEditable = canTransitionWorkflow ?? !readOnly;
  // I3: `ArtifactForm` renders its `editable: "workflow"` attribute inside the
  // globally disabled read mode, so an approver would lose the transition menu
  // with the data fields. In that one case the embedded editor is suppressed
  // (`workflowArtifactType` omitted → the attribute renders nothing) and the
  // same editor is mounted below with an explicit enabled/disabled decision.
  const mountsStandaloneWorkflow = readOnly && workflowEditable;

  return (
    <>
      <ArtifactForm
        itemType="Requirement"
        artifactId={requirement.id}
        initialValues={initialValues}
        mode={readOnly ? "read" : "edit"}
        manualOverrides={requirement.manual_overrides}
        attributeOverrides={REQUIREMENT_ATTRIBUTE_OVERRIDES}
        workflowArtifactType={mountsStandaloneWorkflow ? undefined : "requirement"}
        requiresChangeReason={activeWorkspace?.preset === "extended"}
        // #2168: the detail instance carries its own root selector, so a check for
        // "the detail editor is mounted" cannot be satisfied by the create dialog.
        testId="artifact-form-detail"
        headerActions={
          <>
            <QualityBadge
              latest={quality.latest}
              stale={quality.stale}
              open={quality.open}
              onToggle={quality.toggle}
            />
            {mountsStandaloneWorkflow ? (
              // I3: data fields are locked by `readOnly`, the lifecycle is not.
              // Same editor the definition would have rendered, with the
              // transition decision made explicitly instead of inheriting the
              // form-wide read mode. A successful move refreshes the artifact so
              // the badge (and the parent's list row) show the new state.
              <WorkflowStatusEditor
                artifactType="requirement"
                artifactId={requirement.id}
                currentStatus={requirement.status}
                onTransitionComplete={() => onSaved()}
              />
            ) : null}
          </>
        }
        onDirtyChange={onDirtyChange}
        onSave={async (values, { attributes }) => {
          const patch = formValuesToRequirementPatch(values);
          // SPEC-reaction-rules 6.4: the sibling editor's draft is written
          // AFTER the shared form stripped its own payload, so it is filtered
          // against the same definition here (extended automation attributes
          // are server-derived and rejected in every payload).
          patch.custom_fields = stripNonEditableCustomFields(
            customFields ?? requirement.custom_fields,
            attributes,
            "update"
          );
          // Issue #2590: the values are seeded from the loaded row, so an
          // untouched `acceptance_criteria_items` echoes straight back into the
          // PATCH. The backend now ignores an empty list next to a non-empty
          // text (that is the guard that stops the data loss), but sending the
          // unchanged list at all is noise the API has to disambiguate — and a
          // *stale* non-empty echo would overwrite a concurrent criteria edit.
          // Only send the list when the user actually changed it.
          const loadedItems = JSON.stringify(requirement.acceptance_criteria_items ?? []);
          if (JSON.stringify(values.acceptance_criteria_items ?? []) === loadedItems) {
            delete patch.acceptance_criteria_items;
          }
          // GH-868 / bundle #923: make the write conditional on the revision the
          // form was opened with. `requirement` comes from the detail GET, so its
          // `version` is the tag the server issued for this exact state; a
          // concurrent edit now surfaces as a 412 the caller can report instead
          // of a silent lost update.
          const expectedVersion =
            typeof values.version === "number" ? values.version : requirement.version;
          const saved = await requirementsApi.update(requirement.id, patch, expectedVersion);
          onSaved();
          return withSaveWarnings(requirementToFormValues(saved), saved);
        }}
        onDeprecate={async (targetState, changeReason) => {
          await workflowTransitionsApi.transition(
            "requirement",
            requirement.id,
            targetState,
            changeReason
          );
          onDeleted();
        }}
      />
      {quality.open ? (
        <QualityPanel
          workspaceId={requirement.workspace_id}
          entityType="Requirement"
          entityId={requirement.id}
          entityVersion={requirement.version}
        />
      ) : null}
    </>
  );
}
