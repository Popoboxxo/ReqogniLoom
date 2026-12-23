/**
 * ADR editor on the definition-driven renderer (spec section 6.2, wave 2a).
 *
 * The deleted AdrForm stacked three MarkdownPreview editors (description,
 * context, consequences); the definition now expresses that as one
 * `markdown_tab_group` widget bound to those exact three fields.
 * `Adr.decision` was never part of that group and stays an ordinary textarea,
 * so no content becomes unreachable.
 *
 * The ADR-Supersede-Flow (REQ-L3-ADR-005) is NOT part of this file — it has
 * no equivalent in the generic ArtifactForm renderer, so it stays a
 * standalone sibling (`AdrSupersedePanel`), rendered next to this form by
 * `AdrEditors` — see that component's doc comment for why.
 */

import { adrsApi } from "../../api/adrs";
import { workflowTransitionsApi } from "../../api/workflow-transitions";
import { useInitialFormValues } from "../../hooks/useInitialFormValues";
import { useQualityBadge } from "../../queries/quality";
import type { Adr } from "../../types";
import {
  ArtifactForm,
  withSaveWarnings,
  withoutWriteWarnings,
  type ArtifactFormValues,
} from "../shared/ArtifactForm";
import { QualityBadge } from "../shared/QualityBadge";
import { QualityPanel } from "../shared/QualityPanel";

const READ_ONLY_KEYS = new Set([
  "id",
  "workspace_id",
  "tenant_id",
  "version",
  "created_at",
  "modified_at",
  "updated_at",
  "artifact",
  "artifact_id",
  "uid",
  "status",
  // The write-only reaction-rule envelope (SPEC-reaction-rules 6.4): never a
  // stored field, so it must never be echoed back on a PATCH.
  "warnings",
]);

export function adrToFormValues(adr: Adr): ArtifactFormValues {
  const { custom_fields: customFields, ...rest } = withoutWriteWarnings(
    adr as unknown as Record<string, unknown>
  );
  return {
    ...rest,
    custom_fields: (customFields as Record<string, unknown>) ?? {},
  };
}

export function formValuesToAdrPatch(values: ArtifactFormValues): Record<string, unknown> {
  const patch: Record<string, unknown> = {};
  for (const [key, value] of Object.entries(values)) {
    if (READ_ONLY_KEYS.has(key)) continue;
    patch[key] = value;
  }
  return patch;
}

export interface AdrArtifactFormProps {
  adr: Adr;
  /** Receives the saved entity so the host can write it into the detail cache synchronously. */
  onSaved: (adr: Adr) => void;
  onDeleted: () => void;
  onDirtyChange?: (isDirty: boolean) => void;
}

export function AdrArtifactForm({
  adr,
  onSaved,
  onDeleted,
  onDirtyChange,
}: AdrArtifactFormProps): JSX.Element {
  const initialValues = useInitialFormValues(adr, adrToFormValues);
  const quality = useQualityBadge(adr.workspace_id, "Adr", adr.id, adr.version);

  return (
    <>
      <ArtifactForm
        itemType="Adr"
        artifactId={adr.id}
        initialValues={initialValues}
        manualOverrides={adr.manual_overrides}
        // DEVIATION from the plan brief (same class as RiskArtifactForm/
        // IssueArtifactForm, Tasks 19/20): `AttributeItemType` uses "Adr";
        // `WorkflowArtifactType` mirrors the frontend's own lowercase
        // workflow-route family ("adr", see WorkflowStatusEditor/workflow-
        // transitions.ts and the deleted AdrForm's own `artifactType="adr"`).
        workflowArtifactType="adr"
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
          const saved = await adrsApi.update(adr.id, formValuesToAdrPatch(values));
          onSaved(saved);
          return withSaveWarnings(adrToFormValues(saved), saved);
        }}
        onDeprecate={async (targetState, changeReason) => {
          await workflowTransitionsApi.transition("adr", adr.id, targetState, changeReason);
          onDeleted();
        }}
      />
      {quality.open ? (
        <QualityPanel
          workspaceId={adr.workspace_id}
          entityType="Adr"
          entityId={adr.id}
          entityVersion={adr.version}
        />
      ) : null}
    </>
  );
}
