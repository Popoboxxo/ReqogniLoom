import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { resolveLocaleKey } from "./i18n-test-helpers";
// The form reads its quality verdict through TanStack Query, so every mount
// needs a real provider (see the shared helper's doc comment).
import { renderWithQueryClient as render } from "./query-client";
import { assertNoProtectedPatchFields } from "./protected-patch-fields";

// DEVIATION from the plan brief (same class already documented in
// ArtifactForm.test.tsx / ArtifactFormFields.test.tsx / ArtifactFormWidgets.test.tsx):
// the brief's test never mocks react-i18next. The shared i18next singleton is
// never initialised in unit tests, so the literal-brief version crashes on
// `i18n.language.startsWith(...)` inside FieldShell's `helpText` (`i18n.language`
// is `undefined`) the moment `ArtifactForm` actually renders a field — verified
// live, both later `render()`-based tests failed with that exact TypeError
// before this mock was added.
vi.mock("react-i18next", () => ({
  useTranslation: () => ({
    t: (key: string, options?: Record<string, unknown>) => {
      const { defaultValue, ...interpolation } = options ?? {};
      const resolved =
        resolveLocaleKey(key) ?? (typeof defaultValue === "string" ? defaultValue : key);
      return Object.entries(interpolation).reduce(
        (acc, [name, value]) => acc.replace(`{{${name}}}`, String(value)),
        resolved
      );
    },
    i18n: { language: "de" },
  }),
}));

import { risksApi } from "../api/risks";
import { workflowTransitionsApi } from "../api/workflow-transitions";
import {
  RiskArtifactForm,
  formValuesToRiskPatch,
  riskToFormValues,
} from "../components/RiskEditors/RiskArtifactForm";
import { attributeDefinitionsApi } from "../api/attribute-definitions";

vi.mock("../api/risks", () => ({
  risksApi: { update: vi.fn(), delete: vi.fn(), resetOverride: vi.fn() },
}));
vi.mock("../api/workflow-transitions", () => ({
  workflowTransitionsApi: { getTransitions: vi.fn(), transition: vi.fn() },
}));
vi.mock("../api/attribute-definitions", () => ({
  attributeDefinitionsApi: { getWorkspace: vi.fn() },
}));
vi.mock("../context/WorkspaceContext", () => ({
  useWorkspace: () => ({ activeWorkspace: { id: "ws-1", preset: "standard" } }),
  useOptionalWorkspace: () => ({ activeWorkspace: { id: "ws-1", preset: "standard" } }),
}));

const RISK = {
  id: "r-1",
  workspace_id: "ws-1",
  title: "Outage",
  description: "d",
  category: "technical",
  probability: "high",
  impact: "high",
  detection: 4,
  mitigation_strategy: "m",
  custom_fields: { sap_id: "S-1" },
  version: 3,
} as never;

// C-1 fix round: a REALISTIC, full GET-shaped payload — every field
// RiskSerializer actually returns, not the minimal hand-built `RISK` fixture
// above. The minimal fixture is exactly what let `uid` leak into the PATCH
// undetected: it never had a `uid`/`owner_user_display`/`rpn`/`status`/etc.
// key to leak in the first place.
const FULL_RISK_GET_PAYLOAD = {
  id: "r-1",
  workspace_id: "ws-1",
  artifact_id: "art-1",
  title: "Outage",
  description: "d",
  probability: "high",
  impact: "high",
  risk_score: 12,
  detection: 4,
  rpn: 48,
  severity: "high",
  category: "technical",
  owner: "legacy free text",
  owner_user_id: "u-1",
  owner_user_display: "Jane Doe",
  mitigation_strategy: "m",
  status: "open",
  version: 3,
  uid: "RISK-0001",
  created_at: "2026-01-01T00:00:00Z",
  updated_at: "2026-01-02T00:00:00Z",
  custom_fields: { sap_id: "S-1" },
} as never;

describe("RiskArtifactForm", () => {
  beforeEach(() => {
    vi.mocked(attributeDefinitionsApi.getWorkspace).mockResolvedValue({
      item_type: "Risk",
      preset: "standard",
      is_customized: false,
      version: 1,
      origins: {},
      sections: [],
      attributes: [
        {
          name: "title",
          kind: "core",
          type: "text",
          widget_key: null,
          fields: [],
          options: [],
          required: true,
          visible: true,
          locked: false,
          editable: true,
          section: "general",
          order: 1,
          label: { de: "Titel", en: "Title" },
          help_text: { de: "", en: "" },
          default: null,
          validation: {},
          ai_elicit: true,
          export: true,
          audience: "basic",
        },
      ],
    });
    vi.mocked(risksApi.update).mockReset();
    vi.mocked(risksApi.delete).mockReset();
    vi.mocked(risksApi.resetOverride).mockReset();
    vi.mocked(workflowTransitionsApi.getTransitions).mockResolvedValue({
      current_state: "open",
      states: ["open", "Closed"],
      allowed_transitions: [
        { target_state: "Closed", requires_change_reason: false, signature_gate: false },
      ],
      proposed_by: null,
    });
  });

  it("maps a Risk onto form values, nesting extended values", () => {
    const values = riskToFormValues(RISK);
    expect(values.title).toBe("Outage");
    expect(values.detection).toBe(4);
    expect(values.custom_fields).toEqual({ sap_id: "S-1" });
  });

  it("does not send read-only identity fields in the patch", () => {
    const patch = formValuesToRiskPatch(riskToFormValues(RISK));
    expect(patch).not.toHaveProperty("id");
    expect(patch).not.toHaveProperty("workspace_id");
    expect(patch).not.toHaveProperty("version");
    expect(patch.title).toBe("Outage");
  });

  // C-1 regression test: rebuilds the actual patch the component emits
  // (riskToFormValues -> edit -> formValuesToRiskPatch) from a full,
  // realistic GET-shaped payload and asserts zero PATCH-protected keys
  // survive. This is the test class whose absence let `uid` ship as a
  // 100%-failure-rate bug: the sibling test above only ever exercised the
  // minimal `RISK` fixture, which has no `uid` key to leak.
  it("never leaks a PATCH-protected field, from a full realistic GET payload", () => {
    const values = riskToFormValues(FULL_RISK_GET_PAYLOAD);
    // simulate an edit, same as the "saves through risksApi.update" test below
    const edited = { ...values, title: "Outage (updated)" };
    const patch = formValuesToRiskPatch(edited);
    assertNoProtectedPatchFields(patch);
    expect(patch.title).toBe("Outage (updated)");
  });

  // SPEC-reaction-rules 7.4 / A-05: `Risk.severity` is nullable since
  // migration 0173 ("nicht bewertet"). The type has to admit that and no read
  // site may turn the empty value into a literal "null"/"undefined".
  it("renders an unassessed (null) severity without leaking null or undefined", async () => {
    vi.mocked(attributeDefinitionsApi.getWorkspace).mockResolvedValue({
      item_type: "Risk",
      preset: "standard",
      is_customized: false,
      version: 1,
      origins: {},
      sections: [],
      attributes: [
        {
          name: "severity",
          kind: "core",
          type: "enum",
          widget_key: null,
          fields: [],
          options: [
            { value: "low", label_de: "Niedrig", label_en: "Low" },
            { value: "medium", label_de: "Mittel", label_en: "Medium" },
            { value: "high", label_de: "Hoch", label_en: "High" },
          ],
          required: false,
          visible: true,
          locked: false,
          editable: "automation",
          section: "general",
          order: 1,
          label: { de: "Schweregrad", en: "Severity" },
          help_text: { de: "", en: "" },
          default: null,
          validation: {},
          ai_elicit: true,
          export: true,
          audience: "basic",
        },
      ],
    });
    const unassessed = {
      ...(FULL_RISK_GET_PAYLOAD as Record<string, unknown>),
      severity: null,
    } as never;

    render(<RiskArtifactForm risk={unassessed} onSaved={vi.fn()} onDeleted={vi.fn()} />);

    // The label still renders; the empty value stays empty. Pinned concretely:
    // an unassessed value renders NO value node at all (RevealValue draws
    // nothing for an empty label) instead of any placeholder. A wrong fallback
    // of any spelling ("null", "undefined", "–", "N/A", ...) would create the
    // value node and fail here, not only the two literals checked below.
    const label = await screen.findByText("Schweregrad");
    expect(label).toHaveAttribute("id", "artifact-field-severity-label");
    expect(screen.queryByTestId("artifact-field-severity-value")).not.toBeInTheDocument();
    expect(screen.queryByText("null")).not.toBeInTheDocument();
    expect(screen.queryByText("undefined")).not.toBeInTheDocument();
  });

  it("keeps an unassessed severity out of the patch", () => {
    const values = riskToFormValues({
      ...(FULL_RISK_GET_PAYLOAD as Record<string, unknown>),
      severity: null,
    } as never);
    expect(values.severity).toBeNull();
    expect(formValuesToRiskPatch(values)).not.toHaveProperty("severity");
  });

  it("saves through risksApi.update and reports success upward", async () => {
    vi.mocked(risksApi.update).mockResolvedValue(RISK);
    const onSaved = vi.fn();
    render(<RiskArtifactForm risk={RISK} onSaved={onSaved} onDeleted={vi.fn()} />);
    await userEvent.type(await screen.findByTestId("artifact-field-title"), "!");
    await userEvent.click(screen.getByTestId("artifact-form-save"));
    await waitFor(() => expect(risksApi.update).toHaveBeenCalled());
    expect(onSaved).toHaveBeenCalled();
  });

  // REQ-L2-AS-049 AC-5 / Task-15: the AutomationField reset control was
  // previously only wired in the leaf component + a props test; no adapter
  // connected RiskArtifactForm to the backend reset-override route. This pins
  // the full click -> API -> refetch path for a manually overridden severity.
  it("wires the automation reset button to risksApi.resetOverride and refetches", async () => {
    vi.mocked(attributeDefinitionsApi.getWorkspace).mockResolvedValue({
      item_type: "Risk",
      preset: "standard",
      is_customized: false,
      version: 1,
      origins: {},
      sections: [],
      attributes: [
        {
          name: "severity",
          kind: "core",
          type: "enum",
          widget_key: null,
          fields: [],
          options: [
            { value: "low", label_de: "Niedrig", label_en: "Low" },
            { value: "medium", label_de: "Mittel", label_en: "Medium" },
            { value: "high", label_de: "Hoch", label_en: "High" },
          ],
          required: false,
          visible: true,
          locked: false,
          editable: "automation",
          section: "general",
          order: 1,
          label: { de: "Schweregrad", en: "Severity" },
          help_text: { de: "", en: "" },
          default: null,
          validation: {},
          ai_elicit: true,
          export: true,
          audience: "basic",
        },
      ],
    });
    vi.mocked(risksApi.resetOverride).mockResolvedValue(FULL_RISK_GET_PAYLOAD as never);
    const onSaved = vi.fn();
    const overridden = {
      ...(FULL_RISK_GET_PAYLOAD as Record<string, unknown>),
      severity: "high",
      manual_overrides: ["severity"],
    } as never;

    render(<RiskArtifactForm risk={overridden} onSaved={onSaved} onDeleted={vi.fn()} />);

    const resetButton = await screen.findByTestId("artifact-field-severity-reset-override");
    await userEvent.click(resetButton);

    await waitFor(() =>
      expect(risksApi.resetOverride).toHaveBeenCalledWith("r-1", "severity")
    );
    expect(onSaved).toHaveBeenCalled();
  });

  it("marks the risk outdated through the shared confirm dialog", async () => {
    vi.mocked(workflowTransitionsApi.transition).mockResolvedValue({} as never);
    const onDeleted = vi.fn();
    render(<RiskArtifactForm risk={RISK} onSaved={vi.fn()} onDeleted={onDeleted} />);
    await userEvent.click(await screen.findByTestId("artifact-form-deprecate"));
    await userEvent.click(screen.getByTestId("artifact-form-deprecate-confirm"));
    await waitFor(() =>
      expect(workflowTransitionsApi.transition).toHaveBeenCalledWith("risk", "r-1", "Closed", "")
    );
    expect(onDeleted).toHaveBeenCalled();
  });
});
