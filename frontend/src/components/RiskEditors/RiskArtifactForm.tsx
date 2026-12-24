/**
 * Risk editor — first form migrated onto the definition-driven renderer
 * (spec section 6.2, smallest risk first).
 *
 * This file holds only the Risk-specific glue: which API to call and how to map
 * between the REST shape and the form's value bag. Layout, sections, validation
 * display, dirty warning and delete all live in ArtifactForm.
 */

import { risksApi } from "../../api/risks";
import { workflowTransitionsApi } from "../../api/workflow-transitions";
import { useInitialFormValues } from "../../hooks/useInitialFormValues";
import { useQualityBadge } from "../../queries/quality";
import type { Risk } from "../../types";
import {
  ArtifactForm,
  withSaveWarnings,
  withoutWriteWarnings,
  type ArtifactFormValues,
} from "../shared/ArtifactForm";
import { QualityBadge } from "../shared/QualityBadge";
import { QualityPanel } from "../shared/QualityPanel";

/** Kept here (was in the deleted RiskForm) — RiskEditors imports it for its filter. */
export const CATEGORY_OPTIONS = ["technical", "operational", "organizational", "business"] as const;

/**
 * Server-owned fields the form must never send back.
 *
 * DEVIATION from the plan brief: does not include `owner_user_id`. The brief
 * did not name it at all, but the real, bootstrapped Risk definition (verified
 * live via `introspect_core_attributes("Risk", "standard")`) carries a `user`-
 * typed attribute for it — a real, editable field, not a read-only one. It is
 * intentionally absent from this set so an owner assignment actually saves.
 */
const READ_ONLY_KEYS = new Set([
  "id",
  "workspace_id",
  "tenant_id",
  "version",
  "created_at",
  "modified_at",
  "updated_at",
  "risk_score",
  "severity",
  "artifact",
  "artifact_id",
  "status",
  // C-1 fix round: `uid` is a real, visible attribute (bootstrap now marks it
  // editable=false, so ArtifactForm no longer renders an input for it) but
  // was still spread into the PATCH body from `initialValues`, and `uid` is
  // in `_PROTECTED_PATCH_FIELDS` (backend/rest_api/mixins/workflow_transitions.py)
  // — the backend rejects any PATCH carrying it with a 400. This client-side
  // exclude is defense-in-depth on top of the backend fix, since a future
  // widening of the definition must not silently reopen this failure mode.
  "uid",
  // Declared read_only by RiskSerializer; DRF drops them silently, so this is
  // low-priority defensive cleanup rather than a bug fix on its own.
  "owner_user_display",
  "rpn",
  // The write-only reaction-rule envelope (SPEC-reaction-rules 6.4): never a
  // stored field, so it must never be echoed back on a PATCH.
  "warnings",
]);

export function riskToFormValues(risk: Risk): ArtifactFormValues {
  const { custom_fields: customFields, ...rest } = withoutWriteWarnings(
    risk as unknown as Record<string, unknown>
  );
  return {
    ...rest,
    custom_fields: (customFields as Record<string, unknown>) ?? {},
  };
}

export function formValuesToRiskPatch(values: ArtifactFormValues): Record<string, unknown> {
  const patch: Record<string, unknown> = {};
  for (const [key, value] of Object.entries(values)) {
    if (READ_ONLY_KEYS.has(key)) continue;
    patch[key] = value;
  }
  return patch;
}

export interface RiskArtifactFormProps {
  risk: Risk;
  onSaved: () => void;
  onDeleted: () => void;
  onDirtyChange?: (isDirty: boolean) => void;
}

export function RiskArtifactForm({
  risk,
  onSaved,
  onDeleted,
  onDirtyChange,
}: RiskArtifactFormProps): JSX.Element {
  const initialValues = useInitialFormValues(risk, riskToFormValues);
  const quality = useQualityBadge(risk.workspace_id, "Risk", risk.id, risk.version);

  return (
    <>
      <ArtifactForm
        itemType="Risk"
        artifactId={risk.id}
        initialValues={initialValues}
        manualOverrides={risk.manual_overrides}
        // DEVIATION from the plan brief: the brief wrote `"Risk"` here. The two
        // type unions this call straddles use different casing on purpose —
        // `AttributeItemType` mirrors the backend's `item_type` string
        // ("Risk"), `WorkflowArtifactType` mirrors the frontend's own
        // lowercase workflow-route family ("risk", see
        // WorkflowStatusEditor/workflow-transitions.ts and the deleted
        // RiskForm's own `artifactType="risk"`). `"Risk"` is not a member of
        // `WorkflowArtifactType` and fails to compile.
        workflowArtifactType="risk"
        headerActions={
          <QualityBadge
            latest={quality.latest}
            stale={quality.stale}
            open={quality.open}
            onToggle={quality.toggle}
          />
        }
        onDirtyChange={onDirtyChange}
        onSave={async (values) => {
          const saved = await risksApi.update(risk.id, formValuesToRiskPatch(values));
          onSaved();
          return withSaveWarnings(riskToFormValues(saved), saved);
        }}
        onDeprecate={async (targetState, changeReason) => {
          await workflowTransitionsApi.transition("risk", risk.id, targetState, changeReason);
          onDeleted();
        }}
        onResetOverride={async (name: string) => {
          // REQ-L2-AS-049 AC-5 / Task-15: the AutomationField reset button asks
          // the backend to clear the manual_overrides marker for a computed
          // attribute and recompute it through its reaction rule. Refetch via
          // the same onSaved path used after an update so form and list
          // converge on the recomputed value + cleared marker. Errors go
          // through the shared apiClient pipeline (429 bus / auth / envelope).
          await risksApi.resetOverride(risk.id, name);
          onSaved();
        }}
      />
      {quality.open ? (
        <QualityPanel
          workspaceId={risk.workspace_id}
          entityType="Risk"
          entityId={risk.id}
          entityVersion={risk.version}
        />
      ) : null}
    </>
  );
}
