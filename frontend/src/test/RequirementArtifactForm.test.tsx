import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { resolveLocaleKey } from "./i18n-test-helpers";
// The form reads its quality verdict through TanStack Query, so every mount
// needs a real provider (see the shared helper's doc comment).
import { renderWithQueryClient as render } from "./query-client";
import { assertNoProtectedPatchFields } from "./protected-patch-fields";

// Same convention as Risk/Issue/Need/TestCase (Tasks 19/20/23): the real
// `useTranslation()` hook needs a real i18next instance (`i18n.language` set)
// to avoid `FieldShell`'s `helpText`/`attributeLabel` crashing on
// `undefined.startsWith` — verified live, every `render()`-based test below
// failed with that exact TypeError before this mock was added (the plan
// brief's version of this test never mocks react-i18next).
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

import { requirementsApi } from "../api/requirements";
import { ForbiddenError } from "../api/errors";
import { workflowTransitionsApi } from "../api/workflow-transitions";
import { attributeDefinitionsApi } from "../api/attribute-definitions";
import {
  RequirementArtifactForm,
  formValuesToRequirementPatch,
  requirementToFormValues,
} from "../components/RequirementEditors/RequirementArtifactForm";
import { REQ_CATEGORIES } from "../types";

const workspace = { current: { id: "ws-1", preset: "standard" } };

vi.mock("../api/requirements", () => ({
  requirementsApi: { update: vi.fn(), delete: vi.fn() },
}));
vi.mock("../api/workflow-transitions", () => ({
  workflowTransitionsApi: { getTransitions: vi.fn(), transition: vi.fn() },
}));
vi.mock("../api/attribute-definitions", () => ({
  attributeDefinitionsApi: { getWorkspace: vi.fn() },
}));
vi.mock("../context/WorkspaceContext", () => ({
  useWorkspace: () => ({ activeWorkspace: workspace.current }),
  useOptionalWorkspace: () => ({ activeWorkspace: workspace.current }),
}));

const REQUIREMENT = {
  id: "req-1",
  workspace_id: "ws-1",
  title: "Login",
  description: "d",
  acceptance_criteria: "ac",
  category: "functional",
  verification_method: "test",
  uid: "REQ-1",
  custom_fields: {},
  version: 7,
} as never;

// Full, realistic GET-shaped payload — every field `RequirementSerializer`
// actually returns (backend/rest_api/serializers.py), not the minimal
// hand-built `REQUIREMENT` fixture above. Task 19's C-1 fix round found that a
// minimal fixture with no `uid` key is exactly what let a protected field
// leak into a PATCH ship undetected.
const FULL_REQUIREMENT_GET_PAYLOAD = {
  id: "req-1",
  workspace_id: "ws-1",
  artifact_id: "art-1",
  parent_id: null,
  title: "Login",
  description: "d",
  acceptance_criteria: "ac",
  category: "functional",
  type: "SyReq",
  complexity_fibonacci: 3,
  verification_method: "Test",
  level: 1,
  suspect: false,
  uid: "REQ-1",
  version: 7,
  change_reason: "",
  created_at: "2026-01-01T00:00:00Z",
  updated_at: "2026-01-02T00:00:00Z",
  atomicity_warning: null,
  status: "draft",
  custom_fields: {},
} as never;

function attr(over: Record<string, unknown>) {
  return {
    name: "title",
    kind: "core",
    type: "text",
    widget_key: null,
    fields: [],
    options: [],
    required: false,
    visible: true,
    locked: false,
    editable: true,
    section: "general",
    order: 1,
    label: { de: "", en: "" },
    help_text: { de: "", en: "" },
    default: null,
    validation: {},
    ai_elicit: false,
    export: true,
    audience: "basic",
    ...over,
  };
}

describe("RequirementArtifactForm", () => {
  beforeEach(() => {
    workspace.current = { id: "ws-1", preset: "standard" };
    vi.mocked(attributeDefinitionsApi.getWorkspace).mockResolvedValue({
      item_type: "Requirement",
      preset: "standard",
      is_customized: false,
      version: 1,
      attributes: [
        attr({ name: "title", required: true }),
        attr({ name: "acceptance_criteria", type: "textarea", order: 2 }),
        attr({
          name: "verification_method",
          type: "enum",
          section: "classification",
          order: 1,
          audience: "expert",
          options: [{ value: "test", label_de: "Test", label_en: "Test" }],
        }),
        // `audience: "expert"` (bootstrap default is "basic", but the real
        // definition marks a read-only identity field like this one expert so
        // it starts collapsed, same as `artifactForm.lockedHint`'s
        // "system-critical" framing) — needed so the section actually starts
        // COLLAPSED, matching what the "renders an editable=false attribute
        // as disabled" test below exercises (click-to-reveal). With the
        // bootstrap default of "basic" this single-attribute section would
        // already be open, and the test's own click would collapse it instead.
        attr({
          name: "uid",
          section: "change_control",
          order: 1,
          editable: false,
          audience: "expert",
        }),
      ],
    } as never);
    vi.mocked(requirementsApi.update).mockReset();
    vi.mocked(requirementsApi.delete).mockReset();
    vi.mocked(workflowTransitionsApi.getTransitions).mockResolvedValue({
      current_state: "draft",
      states: ["draft", "deprecated"],
      allowed_transitions: [
        { target_state: "deprecated", requires_change_reason: false, signature_gate: false },
      ],
      proposed_by: null,
    });
  });

  it("maps a Requirement onto form values", () => {
    const values = requirementToFormValues(REQUIREMENT);
    expect(values.acceptance_criteria).toBe("ac");
    expect(values.custom_fields).toEqual({});
  });

  it("strips server-owned fields from the patch", () => {
    const patch = formValuesToRequirementPatch(requirementToFormValues(REQUIREMENT));
    expect(patch).not.toHaveProperty("version");
    expect(patch).not.toHaveProperty("id");
    expect(patch).not.toHaveProperty("uid");
    expect(patch.title).toBe("Login");
  });

  // C-1-class regression test (Task 19 lesson): rebuilds the actual patch the
  // component emits from a full, realistic GET-shaped payload and asserts
  // zero PATCH-protected keys survive.
  it("never leaks a PATCH-protected field, from a full realistic GET payload", () => {
    const values = requirementToFormValues(FULL_REQUIREMENT_GET_PAYLOAD);
    const edited = { ...values, title: "Login (updated)" };
    const patch = formValuesToRequirementPatch(edited);
    assertNoProtectedPatchFields(patch);
    // Live-verification finding: `atomicity_warning` is a SerializerMethodField
    // (read-only, DRF silently drops it) but not in `_PROTECTED_PATCH_FIELDS`
    // (it never rejects the PATCH) — excluded anyway so the emitted body
    // never carries a value the server can never accept back.
    expect(patch).not.toHaveProperty("atomicity_warning");
    expect(patch.title).toBe("Login (updated)");
  });

  // #399: the requirement `retrieve` view attaches an additive, read-only
  // `baseline_drift` annotation to the response (backend/rest_api/views.py)
  // that the editor header's drift badge consumes — but it is not a serializer
  // field, so a PATCH carrying it is rejected with `Unknown field
  // 'baseline_drift'`. Same read-only-key exclusion the TestCase adapter
  // already applies to the identical annotation (#424).
  it("keeps the baseline_drift annotation out of the PATCH payload (#399)", () => {
    const patch = formValuesToRequirementPatch({
      title: "T",
      baseline_drift: { drifted: true, count: 1 },
      custom_fields: {},
    });
    expect(patch).not.toHaveProperty("baseline_drift");
    expect(patch.title).toBe("T");
  });

  // The actual production regression this pins: `requirementToFormValues`
  // spreads the whole GET payload into the form bag, so the additive
  // `baseline_drift` from the detail response reached the emitted PATCH and the
  // server answered 400 — the form's save was dead for any requirement the
  // drift badge rendered on. Exercises the full mount -> save -> PATCH path.
  it("does not send the baseline_drift annotation back on save (#399)", async () => {
    vi.mocked(requirementsApi.update).mockResolvedValue(REQUIREMENT);
    render(
      <RequirementArtifactForm
        requirement={
          Object.assign({}, FULL_REQUIREMENT_GET_PAYLOAD, {
            baseline_drift: { drifted: true, count: 1 },
          }) as never
        }
        onSaved={vi.fn()}
        onDeleted={vi.fn()}
      />
    );
    await userEvent.click(await screen.findByTestId("artifact-form-save"));
    await waitFor(() => expect(requirementsApi.update).toHaveBeenCalled());
    const patch = vi.mocked(requirementsApi.update).mock.calls[0][1] as Record<string, unknown>;
    expect(patch).not.toHaveProperty("baseline_drift");
  });

  it("does not send an unchanged acceptance_criteria_items list (#2590)", async () => {
    // The form seeds its values from the loaded row, so an untouched
    // `acceptance_criteria_items` echoed straight back into the PATCH. Sent
    // next to an edited `acceptance_criteria` text that was the reported data
    // loss (#2590: PATCH 200, version+1, text gone). The list is not a form
    // field here — only a separate criteria editor changes it — so an
    // unchanged echo never has to be sent.
    vi.mocked(requirementsApi.update).mockResolvedValue(REQUIREMENT);
    render(
      <RequirementArtifactForm
        requirement={
          Object.assign({}, FULL_REQUIREMENT_GET_PAYLOAD, {
            acceptance_criteria_items: [],
          }) as never
        }
        onSaved={vi.fn()}
        onDeleted={vi.fn()}
      />
    );
    await userEvent.click(await screen.findByTestId("artifact-form-save"));
    await waitFor(() => expect(requirementsApi.update).toHaveBeenCalled());
    const patch = vi.mocked(requirementsApi.update).mock.calls[0][1] as Record<string, unknown>;
    expect(patch).not.toHaveProperty("acceptance_criteria_items");
  });

  it("does not send an unchanged NON-empty acceptance_criteria_items list either (#2590)", async () => {
    // A stale non-empty echo would overwrite a concurrent criteria edit with
    // the list this form was opened with, so the rule is "unchanged ⇒ omit",
    // not "empty ⇒ omit".
    vi.mocked(requirementsApi.update).mockResolvedValue(REQUIREMENT);
    render(
      <RequirementArtifactForm
        requirement={
          Object.assign({}, FULL_REQUIREMENT_GET_PAYLOAD, {
            acceptance_criteria_items: [{ text: "Kriterium 1", fulfilled: false }],
          }) as never
        }
        onSaved={vi.fn()}
        onDeleted={vi.fn()}
      />
    );
    await userEvent.click(await screen.findByTestId("artifact-form-save"));
    await waitFor(() => expect(requirementsApi.update).toHaveBeenCalled());
    const patch = vi.mocked(requirementsApi.update).mock.calls[0][1] as Record<string, unknown>;
    expect(patch).not.toHaveProperty("acceptance_criteria_items");
  });

  it("renders the classification and change-control sections", async () => {
    render(
      <RequirementArtifactForm requirement={REQUIREMENT} onSaved={vi.fn()} onDeleted={vi.fn()} />
    );
    expect(await screen.findByTestId("artifact-section-toggle-classification")).toBeInTheDocument();
    expect(screen.getByTestId("artifact-section-toggle-change_control")).toBeInTheDocument();
  });

  // GitHub #803: the Requirement detail form used to show its SE attributes as
  // two sections followed by a loose field list. The grouping is
  // definition-driven — `ArtifactForm` renders one labelled section per
  // `attribute.section` — so this mounts the canonical section layout the
  // bootstrap command emits (identification/content/classification/
  // verification/traceability, in that order) and asserts every group is
  // labelled in the active language and owns its own fields.
  it("renders the SE attributes in labelled, ordered sections (#803)", async () => {
    vi.mocked(attributeDefinitionsApi.getWorkspace).mockResolvedValue({
      item_type: "Requirement",
      preset: "standard",
      is_customized: false,
      version: 1,
      attributes: [
        attr({ name: "title", required: true, section: "identification", order: 1 }),
        attr({ name: "uid", section: "identification", order: 2, editable: false }),
        attr({ name: "description", type: "textarea", section: "content", order: 1 }),
        attr({ name: "acceptance_criteria", type: "textarea", section: "content", order: 2 }),
        attr({
          name: "category",
          type: "enum",
          section: "classification",
          order: 1,
          options: [{ value: "functional", label_de: "Funktional", label_en: "Functional" }],
        }),
        attr({
          name: "verification_method",
          type: "enum",
          section: "verification",
          order: 1,
          options: [{ value: "test", label_de: "Test", label_en: "Test" }],
        }),
        attr({ name: "origin_link", section: "traceability", order: 1 }),
      ],
    } as never);

    render(
      <RequirementArtifactForm requirement={REQUIREMENT} onSaved={vi.fn()} onDeleted={vi.fn()} />
    );

    // Labelled groups, in the definition's canonical order — not raw section
    // keys ("attribution", "verification") and not one flat field list.
    const toggles = await screen.findAllByTestId(/^artifact-section-toggle-/);
    expect(toggles.map((toggle) => toggle.textContent?.trim())).toEqual([
      "Identifikation",
      "Inhalt",
      "Klassifikation",
      "Verifikation",
      "Traceability",
    ]);

    const inSection = (section: string, field: string): HTMLElement =>
      within(screen.getByTestId(`artifact-section-body-${section}`)).getByTestId(
        `artifact-field-${field}`
      );

    expect(inSection("identification", "title")).toBeInTheDocument();
    expect(inSection("identification", "uid")).toBeInTheDocument();
    expect(inSection("content", "description")).toBeInTheDocument();
    expect(inSection("content", "acceptance_criteria")).toBeInTheDocument();
    expect(inSection("classification", "category")).toBeInTheDocument();
    expect(inSection("verification", "verification_method")).toBeInTheDocument();
    expect(inSection("traceability", "origin_link")).toBeInTheDocument();
  });

  // Issue #889: `Requirement.category` has no Django `choices`, so the
  // introspected definition declares it as `type: "text"` — the detail form
  // used to render a free-text input while the create dialog and the list
  // filter only recognize the six `REQ_CATEGORIES` values. The adapter now
  // promotes that one attribute to the shared enum, so create and edit use the
  // same options and only ever emit a canonical value.
  it("renders category as the create dialog's enum, never free text", async () => {
    vi.mocked(attributeDefinitionsApi.getWorkspace).mockResolvedValue({
      item_type: "Requirement",
      preset: "standard",
      is_customized: false,
      version: 1,
      attributes: [
        attr({ name: "title", required: true }),
        // The exact shape introspection produces today: text, no options.
        attr({ name: "category", type: "text", section: "classification", order: 1 }),
      ],
    } as never);
    render(
      <RequirementArtifactForm requirement={REQUIREMENT} onSaved={vi.fn()} onDeleted={vi.fn()} />
    );
    const control = await screen.findByTestId("artifact-field-category");
    expect(control.tagName).toBe("SELECT");
    expect(Array.from(control.querySelectorAll("option")).map((option) => option.value)).toEqual([
      "",
      ...REQ_CATEGORIES,
    ]);
    expect(control).toHaveValue("functional");
    // The old free-text control is gone.
    expect(screen.getByTestId("artifact-field-category").tagName).not.toBe("INPUT");
  });

  it("saves a category chosen from the shared enum", async () => {
    vi.mocked(attributeDefinitionsApi.getWorkspace).mockResolvedValue({
      item_type: "Requirement",
      preset: "standard",
      is_customized: false,
      version: 1,
      attributes: [
        attr({ name: "title", required: true }),
        attr({ name: "category", type: "text", section: "classification", order: 1 }),
      ],
    } as never);
    vi.mocked(requirementsApi.update).mockResolvedValue(REQUIREMENT);
    render(
      <RequirementArtifactForm requirement={REQUIREMENT} onSaved={vi.fn()} onDeleted={vi.fn()} />
    );
    const control = await screen.findByTestId("artifact-field-category");
    await userEvent.selectOptions(control, "api");
    await userEvent.click(screen.getByTestId("artifact-form-save"));
    await waitFor(() =>
      expect(requirementsApi.update).toHaveBeenCalledWith(
        "req-1",
        expect.objectContaining({ category: "api" }),
        // GH-868: the save now carries the last-read version as the If-Match
        // precondition (`requirement.version`, fixture value 7).
        7
      )
    );
  });

  it("renders an editable=false attribute as disabled", async () => {
    render(
      <RequirementArtifactForm requirement={REQUIREMENT} onSaved={vi.fn()} onDeleted={vi.fn()} />
    );
    await userEvent.click(await screen.findByTestId("artifact-section-toggle-change_control"));
    expect(screen.getByTestId("artifact-field-uid")).toBeDisabled();
  });

  it("does not ask for a change reason outside the extended preset", async () => {
    render(
      <RequirementArtifactForm requirement={REQUIREMENT} onSaved={vi.fn()} onDeleted={vi.fn()} />
    );
    await screen.findByTestId("artifact-field-title");
    expect(screen.queryByTestId("artifact-form-change-reason")).not.toBeInTheDocument();
  });

  it("requires a change reason in the extended preset before saving", async () => {
    workspace.current = { id: "ws-1", preset: "extended" };
    vi.mocked(requirementsApi.update).mockResolvedValue(REQUIREMENT);
    render(
      <RequirementArtifactForm requirement={REQUIREMENT} onSaved={vi.fn()} onDeleted={vi.fn()} />
    );
    const save = await screen.findByTestId("artifact-form-save");
    expect(screen.getByTestId("artifact-form-change-reason")).toBeInTheDocument();
    await userEvent.click(save);
    expect(requirementsApi.update).not.toHaveBeenCalled();

    await userEvent.type(screen.getByTestId("artifact-form-change-reason"), "clarified wording");
    await userEvent.click(save);
    await waitFor(() =>
      expect(requirementsApi.update).toHaveBeenCalledWith(
        "req-1",
        expect.objectContaining({ change_reason: "clarified wording" }),
        // GH-868: If-Match precondition (see the note on the category test).
        7
      )
    );
  });

  it("saves and clears the dirty state", async () => {
    vi.mocked(requirementsApi.update).mockResolvedValue(REQUIREMENT);
    const onDirtyChange = vi.fn();
    render(
      <RequirementArtifactForm
        requirement={REQUIREMENT}
        onSaved={vi.fn()}
        onDeleted={vi.fn()}
        onDirtyChange={onDirtyChange}
      />
    );
    await userEvent.type(await screen.findByTestId("artifact-field-title"), "!");
    await userEvent.click(screen.getByTestId("artifact-form-save"));
    await waitFor(() => expect(onDirtyChange).toHaveBeenLastCalledWith(false));
  });

  it("marks the requirement outdated through the shared confirm dialog", async () => {
    vi.mocked(workflowTransitionsApi.transition).mockResolvedValue({} as never);
    const onDeleted = vi.fn();
    render(
      <RequirementArtifactForm requirement={REQUIREMENT} onSaved={vi.fn()} onDeleted={onDeleted} />
    );
    await userEvent.click(await screen.findByTestId("artifact-form-deprecate"));
    await userEvent.click(screen.getByTestId("artifact-form-deprecate-confirm"));
    await waitFor(() =>
      expect(workflowTransitionsApi.transition).toHaveBeenCalledWith(
        "requirement",
        "req-1",
        "deprecated",
        ""
      )
    );
    expect(onDeleted).toHaveBeenCalled();
  });

  it("sends the typed change reason with a deprecate under the extended preset", async () => {
    workspace.current = { id: "ws-1", preset: "extended" };
    vi.mocked(workflowTransitionsApi.getTransitions).mockResolvedValue({
      current_state: "draft",
      states: ["draft", "deprecated"],
      allowed_transitions: [
        { target_state: "deprecated", requires_change_reason: true, signature_gate: false },
      ],
      proposed_by: null,
    });
    vi.mocked(workflowTransitionsApi.transition).mockResolvedValue({} as never);
    const onDeleted = vi.fn();
    render(
      <RequirementArtifactForm requirement={REQUIREMENT} onSaved={vi.fn()} onDeleted={onDeleted} />
    );
    await userEvent.click(await screen.findByTestId("artifact-form-deprecate"));
    await userEvent.type(screen.getByTestId("artifact-form-deprecate-reason"), "no longer needed");
    await userEvent.click(screen.getByTestId("artifact-form-deprecate-confirm"));
    await waitFor(() =>
      expect(workflowTransitionsApi.transition).toHaveBeenCalledWith(
        "requirement",
        "req-1",
        "deprecated",
        "no longer needed"
      )
    );
    expect(onDeleted).toHaveBeenCalled();
  });

  it("blocks a deprecate under the extended preset when no change reason was typed", async () => {
    workspace.current = { id: "ws-1", preset: "extended" };
    vi.mocked(workflowTransitionsApi.getTransitions).mockResolvedValue({
      current_state: "draft",
      states: ["draft", "deprecated"],
      allowed_transitions: [
        { target_state: "deprecated", requires_change_reason: true, signature_gate: false },
      ],
      proposed_by: null,
    });
    render(
      <RequirementArtifactForm requirement={REQUIREMENT} onSaved={vi.fn()} onDeleted={vi.fn()} />
    );
    await userEvent.click(await screen.findByTestId("artifact-form-deprecate"));
    expect(screen.getByTestId("artifact-form-deprecate-confirm")).toBeDisabled();
    await userEvent.click(screen.getByTestId("artifact-form-deprecate-confirm"));
    expect(workflowTransitionsApi.transition).not.toHaveBeenCalled();
  });

  // #2602: a viewer (no write role) must not get a fully editable form with an
  // active Save button. `readOnly` is the page-resolved role verdict; read mode
  // disables every field and drops the save/deprecate actions.
  it("locks the form for a viewer: fields disabled, no Save action (#2602)", async () => {
    render(
      <RequirementArtifactForm
        requirement={REQUIREMENT}
        onSaved={vi.fn()}
        onDeleted={vi.fn()}
        readOnly
      />
    );
    expect(await screen.findByTestId("artifact-field-title")).toBeDisabled();
    expect(screen.getByTestId("artifact-field-acceptance_criteria")).toBeDisabled();
    expect(screen.queryByTestId("artifact-form-save")).not.toBeInTheDocument();
    expect(screen.queryByTestId("artifact-form-deprecate")).not.toBeInTheDocument();
  });

  it("keeps the form editable for a write role (#2602)", async () => {
    render(
      <RequirementArtifactForm requirement={REQUIREMENT} onSaved={vi.fn()} onDeleted={vi.fn()} />
    );
    expect(await screen.findByTestId("artifact-field-title")).toBeEnabled();
    expect(screen.getByTestId("artifact-form-save")).toBeEnabled();
  });

  // I3: `readOnly` locks the DATA fields, not the lifecycle. An approver holds
  // no editor role, but approving/rejecting IS their job — read mode used to
  // disable the embedded WorkflowStatusEditor along with everything else, so
  // the transition menu vanished for exactly the role it exists for.
  describe("workflow editing is decoupled from the data read mode (I3)", () => {
    beforeEach(() => {
      vi.mocked(attributeDefinitionsApi.getWorkspace).mockResolvedValue({
        item_type: "Requirement",
        preset: "standard",
        is_customized: false,
        version: 1,
        attributes: [
          attr({ name: "title", required: true }),
          attr({
            name: "status",
            type: "enum",
            editable: "workflow",
            section: "classification",
            order: -100,
          }),
        ],
      } as never);
    });

    it("keeps the transition menu for an approver while the fields stay locked", async () => {
      render(
        <RequirementArtifactForm
          requirement={REQUIREMENT}
          onSaved={vi.fn()}
          onDeleted={vi.fn()}
          readOnly
          canTransitionWorkflow
        />
      );
      expect(await screen.findByTestId("artifact-field-title")).toBeDisabled();
      expect(await screen.findByTestId("workflow-transition-trigger")).toBeInTheDocument();
      // Exactly one status editor: the embedded one is suppressed in favour of
      // the standalone instance, never both.
      expect(screen.getAllByTestId("workflow-status-editor")).toHaveLength(1);
    });

    it("gives a viewer no transition menu", async () => {
      render(
        <RequirementArtifactForm
          requirement={REQUIREMENT}
          onSaved={vi.fn()}
          onDeleted={vi.fn()}
          readOnly
        />
      );
      expect(await screen.findByTestId("artifact-field-title")).toBeDisabled();
      // The read-only badge still renders where the definition places it...
      expect(await screen.findByTestId("workflow-status-editor")).toBeInTheDocument();
      // ...but without the transition menu a viewer must never get.
      expect(screen.queryByTestId("workflow-transition-trigger")).not.toBeInTheDocument();
    });
  });

  // #2602: if a write is rejected anyway (the server is the enforcement point,
  // e.g. a role revoked mid-session), the refusal must be visible instead of
  // the click ending silently.
  it("shows a visible error when a write is rejected with 403 (#2602)", async () => {
    vi.mocked(requirementsApi.update).mockRejectedValue(
      new ForbiddenError("Keine Berechtigung zum Bearbeiten.")
    );
    render(
      <RequirementArtifactForm requirement={REQUIREMENT} onSaved={vi.fn()} onDeleted={vi.fn()} />
    );
    await userEvent.click(await screen.findByTestId("artifact-form-save"));
    const banner = await screen.findByTestId("artifact-form-error");
    expect(banner).toHaveAttribute("role", "alert");
    expect(banner).toHaveTextContent("Keine Berechtigung zum Bearbeiten.");
  });

  // GitHub #677 (the Requirement side of the reported a11y gap): a rejected
  // save must be announced, not just drawn — the banner is an assertive live
  // region on the Requirement form.
  it("announces a failed save with an assertive live region (#677)", async () => {
    vi.mocked(requirementsApi.update).mockRejectedValue(new Error("Server exploded"));
    render(
      <RequirementArtifactForm requirement={REQUIREMENT} onSaved={vi.fn()} onDeleted={vi.fn()} />
    );
    await userEvent.click(await screen.findByTestId("artifact-form-save"));
    const banner = await screen.findByTestId("artifact-form-error");
    expect(banner).toHaveTextContent("Server exploded");
    expect(banner).toHaveAttribute("role", "alert");
    expect(banner).toHaveAttribute("aria-live", "assertive");
  });
});
