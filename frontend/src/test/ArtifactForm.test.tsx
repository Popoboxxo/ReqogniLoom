import { act, render, renderHook, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { describe, expect, it, vi, beforeEach } from "vitest";

import { resolveLocaleKey } from "./i18n-test-helpers";

// DEVIATION from the plan brief (same class as ArtifactFormFields.test.tsx and
// ArtifactFormWidgets.test.tsx): the brief's Task 18 test never mocks
// react-i18next, but the shared i18next singleton is not initialised in unit
// tests — verified live: without this mock the save button renders the literal
// key "actions.save" and every `defaultValue` fallback is ignored.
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

vi.mock("../api/attribute-definitions", () => ({
  attributeDefinitionsApi: { getWorkspace: vi.fn(), getSchema: vi.fn() },
}));

vi.mock("../context/WorkspaceContext", () => ({
  useWorkspace: () => ({ activeWorkspace: { id: "ws-1", preset: "standard" } }),
  useOptionalWorkspace: () => ({ activeWorkspace: { id: "ws-1", preset: "standard" } }),
}));

// `api/users` exports exactly one runtime binding (`usersApi`); `ManagedUser`
// and `CreateUserPayload` are types and erase at compile time, so this factory
// is complete and cannot trip the "mock is missing an export" failure.
vi.mock("../api/users", () => ({
  usersApi: { list: vi.fn() },
}));

// Attribut v3 WS2 (#936): the `actor` field renderer reads the workspace-member
// directory through `api/actors`.
vi.mock("../api/actors", () => ({
  actorsApi: { list: vi.fn() },
}));

vi.mock("../components/WorkflowStatusEditor", () => ({
  WorkflowStatusEditor: () => <div data-testid="workflow-status-editor" />,
}));

vi.mock("../api/workflow-transitions", () => ({
  workflowTransitionsApi: { getTransitions: vi.fn(), transition: vi.fn() },
}));

import { attributeDefinitionsApi } from "../api/attribute-definitions";
import { usersApi } from "../api/users";
import { actorsApi } from "../api/actors";
import { workflowTransitionsApi } from "../api/workflow-transitions";
import {
  ArtifactForm,
  fieldErrorsFromException,
  groupIntoSections,
  parseFieldErrors,
  stripNonEditableValues,
} from "../components/shared/ArtifactForm";
import type { AttributeSpec, LayoutToken, SectionSpec } from "../api/attribute-definitions";
import type { ActionState } from "../components/shared/ArtifactForm/action-state";
import type { ArtifactFormValues } from "../components/shared/ArtifactForm/artifact-form-types";
import { useArtifactFormState } from "../components/shared/ArtifactForm/useArtifactFormState";

function spec(over: Partial<AttributeSpec>): AttributeSpec {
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
    order: 0,
    label: { de: "Titel", en: "Title" },
    help_text: { de: "", en: "" },
    default: null,
    validation: {},
    ai_elicit: false,
    export: false,
    audience: "basic",
    ...over,
  };
}

function section(over: Partial<SectionSpec>): SectionSpec {
  return { name: "general", order: 0, visible: true, layout: "full", ...over };
}

function mockDefinition(
  attributes: AttributeSpec[],
  sections: SectionSpec[] = [],
  sectionFlow?: LayoutToken[]
): void {
  vi.mocked(attributeDefinitionsApi.getWorkspace).mockResolvedValue({
    item_type: "Risk",
    preset: "standard",
    is_customized: false,
    version: 1,
    attributes,
    origins: {},
    sections,
    ...(sectionFlow !== undefined ? { section_flow: sectionFlow } : {}),
  });
}

/**
 * The `risk_matrix` widget attribute exactly as the live bootstrap emits it —
 * dumped from `introspect_core_attributes("Risk", "standard")` against the
 * running backend, not hand-written. Its siblings are the three real core
 * attributes the widget binds.
 */
const REAL_RISK_WIDGET_ATTRS: AttributeSpec[] = [
  spec({
    name: "risk_matrix",
    type: "widget",
    widget_key: "risk_matrix_rpz",
    fields: ["probability", "impact", "detection"],
    section: "classification",
    order: 10,
    label: { de: "Risikomatrix", en: "Risk matrix" },
  }),
  spec({ name: "probability", type: "enum", section: "classification", order: 4 }),
  spec({ name: "impact", type: "enum", section: "classification", order: 5 }),
  spec({ name: "detection", type: "number", section: "classification", order: 8 }),
];

describe("parseFieldErrors", () => {
  it("reverses the backend's joined message format", () => {
    expect(parseFieldErrors("title: is required; uid: does not match")).toEqual({
      title: ["is required"],
      uid: ["does not match"],
    });
  });

  it("splits multiple messages for one attribute", () => {
    expect(parseFieldErrors("effort: must be a number, must be >= 1")).toEqual({
      effort: ["must be a number", "must be >= 1"],
    });
  });

  it("returns nothing for a message that does not match the format", () => {
    expect(parseFieldErrors("Internal server error")).toEqual({});
  });
});

describe("fieldErrorsFromException", () => {
  it("prefers the structured error.details envelope over the flat message", () => {
    // `apiClient` throws the parsed body itself — no axios `.response.data`.
    const thrown = {
      error: {
        code: "VALIDATION_ERROR",
        message: "title: is required; effort: must be >= 1",
        details: [
          { field: "title", errors: ["is required"] },
          { field: "effort", errors: ["must be >= 1"] },
        ],
      },
    };
    expect(fieldErrorsFromException(thrown, "is required")).toEqual({
      title: ["is required"],
      effort: ["must be >= 1"],
    });
  });

  it("falls back to parsing the message when no details are present", () => {
    expect(fieldErrorsFromException(new Error("x"), "title: is required")).toEqual({
      title: ["is required"],
    });
  });
});

describe("groupIntoSections", () => {
  it("keeps the definition's section and order", () => {
    const sections = groupIntoSections([
      spec({ name: "b", section: "classification", order: 1 }),
      spec({ name: "a", section: "general", order: 2 }),
      spec({ name: "c", section: "general", order: 1 }),
    ]);
    expect(sections.map((s) => s.name)).toEqual(["classification", "general"]);
    expect(sections[1].attributes.map((a) => a.name)).toEqual(["c", "a"]);
  });

  it("marks a section expert only when every attribute is expert", () => {
    const [mixed] = groupIntoSections([
      spec({ name: "a", audience: "expert" }),
      spec({ name: "b", audience: "basic" }),
    ]);
    expect(mixed.audience).toBe("basic");
    const [all] = groupIntoSections([
      spec({ name: "a", section: "x", audience: "expert" }),
      spec({ name: "b", section: "x", audience: "expert" }),
    ]);
    expect(all.audience).toBe("expert");
  });
});

// Issue #886: `editable: false` is a payload contract, not a rendering hint.
// The backend rejects an UPDATE carrying such a value ("is not editable and
// must not be sent in an update payload", field_validation.py) — the disabled
// control alone is not enough, the field must be OMITTED. Create is
// deliberately exempt (same backend docstring): a `required` + `editable: false`
// attribute would otherwise be unsatisfiable by any caller.
describe("stripNonEditableValues", () => {
  const attrs: AttributeSpec[] = [
    spec({ name: "title" }),
    spec({ name: "frozen", editable: false }),
    spec({ name: "frozen_ext", kind: "extended", editable: false }),
    spec({ name: "auto", editable: "system" }),
  ];

  it("omits editable:false (core and extended) and system on update", () => {
    const out = stripNonEditableValues(
      {
        title: "T",
        frozen: "x",
        auto: "id-1",
        custom_fields: { frozen_ext: "y", kept: "z" },
      },
      attrs,
      "update"
    );
    expect(out).toEqual({ title: "T", custom_fields: { kept: "z" } });
  });

  it("keeps editable:false on create but still omits system", () => {
    const out = stripNonEditableValues(
      { title: "T", frozen: "x", auto: "id-1", custom_fields: { frozen_ext: "y" } },
      attrs,
      "create"
    );
    expect(out).toEqual({
      title: "T",
      frozen: "x",
      custom_fields: { frozen_ext: "y" },
    });
  });

  it("returns the same object when nothing is stripped", () => {
    const values = { title: "T" };
    expect(stripNonEditableValues(values, [spec({ name: "title" })], "update")).toBe(values);
  });
});

describe("ArtifactForm non-editable payload contract (#886)", () => {
  beforeEach(() => {
    vi.mocked(attributeDefinitionsApi.getWorkspace).mockReset();
    vi.mocked(usersApi.list).mockReset();
    vi.mocked(usersApi.list).mockResolvedValue([]);
  });

  it("omits an editable:false attribute from the update payload", async () => {
    const onSave = vi.fn().mockResolvedValue(undefined);
    mockDefinition([spec({ name: "title" }), spec({ name: "frozen", editable: false })]);
    render(
      <ArtifactForm
        itemType="Risk"
        artifactId="r-1"
        initialValues={{ title: "T", frozen: "old" }}
        onSave={onSave}
      />
    );
    await userEvent.click(await screen.findByTestId("artifact-form-save"));
    await waitFor(() => expect(onSave).toHaveBeenCalled());
    const payload = onSave.mock.calls[0][0] as Record<string, unknown>;
    expect(payload).not.toHaveProperty("frozen");
    expect(payload.title).toBe("T");
  });

  it("keeps an editable:false attribute in the create payload", async () => {
    // Create is exempt from the update-only rejection: dropping the value
    // would make a `required` + `editable:false` attribute unsatisfiable.
    const onSave = vi.fn().mockResolvedValue(undefined);
    mockDefinition([
      spec({ name: "title" }),
      spec({ name: "frozen", required: true, editable: false }),
    ]);
    render(
      <ArtifactForm
        itemType="Risk"
        artifactId={null}
        initialValues={{ title: "T", frozen: "initial" }}
        onSave={onSave}
      />
    );
    await userEvent.click(await screen.findByTestId("artifact-form-save"));
    await waitFor(() => expect(onSave).toHaveBeenCalled());
    expect(onSave.mock.calls[0][0]).toMatchObject({ frozen: "initial" });
  });

  it("omits an editable:false extended attribute from custom_fields on update", async () => {
    const onSave = vi.fn().mockResolvedValue(undefined);
    mockDefinition([
      spec({ name: "title" }),
      spec({ name: "frozen_ext", kind: "extended", editable: false, section: "custom" }),
    ]);
    render(
      <ArtifactForm
        itemType="Risk"
        artifactId="r-1"
        initialValues={{
          title: "T",
          custom_fields: { frozen_ext: "locked", kept: "yes" },
        }}
        onSave={onSave}
      />
    );
    await userEvent.click(await screen.findByTestId("artifact-form-save"));
    await waitFor(() => expect(onSave).toHaveBeenCalled());
    expect(onSave.mock.calls[0][0].custom_fields).toEqual({ kept: "yes" });
  });
});

describe("ArtifactForm", () => {
  beforeEach(() => {
    vi.mocked(attributeDefinitionsApi.getWorkspace).mockReset();
    vi.mocked(usersApi.list).mockReset();
    vi.mocked(usersApi.list).mockResolvedValue([]);
  });

  it("renders every visible attribute of the definition", async () => {
    mockDefinition([spec({ name: "title" }), spec({ name: "description", type: "textarea" })]);
    render(
      <ArtifactForm
        itemType="Risk"
        artifactId="r-1"
        initialValues={{ title: "T", description: "D" }}
        onSave={vi.fn()}
      />
    );
    expect(await screen.findByTestId("artifact-field-title")).toHaveValue("T");
    expect(screen.getByTestId("artifact-field-description")).toHaveValue("D");
  });

  it("does not render an invisible attribute", async () => {
    mockDefinition([spec({ name: "title" }), spec({ name: "hidden", visible: false })]);
    render(
      <ArtifactForm
        itemType="Risk"
        artifactId="r-1"
        initialValues={{ title: "T" }}
        onSave={vi.fn()}
      />
    );
    await screen.findByTestId("artifact-field-title");
    expect(screen.queryByTestId("artifact-field-hidden")).not.toBeInTheDocument();
  });

  it("hides a whole section (and its attributes) when the section is invisible, regardless of each attribute's own visible flag", async () => {
    mockDefinition(
      [
        spec({ name: "title", section: "general" }),
        // Individually visible=true -- the section-level flag must still win
        // (spec section 4.4's AND-condition).
        spec({ name: "note", section: "hidden_section", visible: true }),
      ],
      [
        section({ name: "general", order: 0 }),
        section({ name: "hidden_section", order: 1, visible: false }),
      ]
    );
    render(
      <ArtifactForm
        itemType="Risk"
        artifactId="r-1"
        initialValues={{ title: "T" }}
        onSave={vi.fn()}
      />
    );
    await screen.findByTestId("artifact-field-title");
    expect(screen.queryByTestId("artifact-field-note")).not.toBeInTheDocument();
    expect(screen.queryByTestId("artifact-section-hidden_section")).not.toBeInTheDocument();
  });

  it("defaults a section not listed in definition.sections to visible", async () => {
    mockDefinition([spec({ name: "title", section: "general" })], []);
    render(
      <ArtifactForm
        itemType="Risk"
        artifactId="r-1"
        initialValues={{ title: "T" }}
        onSave={vi.fn()}
      />
    );
    expect(await screen.findByTestId("artifact-field-title")).toBeInTheDocument();
  });

  it("applies the half layout to two consecutive half sections and full to a plain one", async () => {
    mockDefinition(
      [
        spec({ name: "a", section: "left", order: 0 }),
        spec({ name: "b", section: "right", order: 0 }),
        spec({ name: "c", section: "wide", order: 0 }),
      ],
      [
        section({ name: "left", order: 0, layout: "half" }),
        section({ name: "right", order: 1, layout: "half" }),
        section({ name: "wide", order: 2, layout: "full" }),
      ]
    );
    render(<ArtifactForm itemType="Risk" artifactId="r-1" initialValues={{}} onSave={vi.fn()} />);
    await screen.findByTestId("artifact-field-a");
    expect(screen.getByTestId("artifact-section-left")).toHaveAttribute("data-layout", "half");
    expect(screen.getByTestId("artifact-section-right")).toHaveAttribute("data-layout", "half");
    expect(screen.getByTestId("artifact-section-wide")).toHaveAttribute("data-layout", "full");
  });

  it("renders the workflow status editor instead of a control for editable=workflow", async () => {
    mockDefinition([
      spec({ name: "status", type: "enum", editable: "workflow", locked: true }),
      spec({ name: "title" }),
    ]);
    render(
      <ArtifactForm
        itemType="Risk"
        artifactId="r-1"
        initialValues={{ title: "T", status: "draft" }}
        onSave={vi.fn()}
        workflowArtifactType="risk"
      />
    );
    expect(await screen.findByTestId("workflow-status-editor")).toBeInTheDocument();
    expect(screen.queryByTestId("artifact-field-status")).not.toBeInTheDocument();
  });

  it("does not render a field a widget already draws", async () => {
    mockDefinition([...REAL_RISK_WIDGET_ATTRS, spec({ name: "title" })]);
    render(
      <ArtifactForm
        itemType="Risk"
        artifactId="r-1"
        initialValues={{ title: "T", probability: "low", impact: "low", detection: 3 }}
        onSave={vi.fn()}
      />
    );
    expect(await screen.findByTestId("artifact-widget-risk_matrix")).toBeInTheDocument();
    expect(screen.queryByTestId("artifact-field-probability")).not.toBeInTheDocument();
    expect(screen.queryByTestId("artifact-field-impact")).not.toBeInTheDocument();
    expect(screen.queryByTestId("artifact-field-detection")).not.toBeInTheDocument();
  });

  it("collapses an all-expert section by default", async () => {
    mockDefinition([
      spec({ name: "title", section: "general" }),
      spec({ name: "deep", section: "advanced", audience: "expert" }),
    ]);
    render(
      <ArtifactForm
        itemType="Risk"
        artifactId="r-1"
        initialValues={{ title: "T", deep: "D" }}
        onSave={vi.fn()}
      />
    );
    await screen.findByTestId("artifact-field-title");
    expect(screen.queryByTestId("artifact-field-deep")).not.toBeInTheDocument();
    await userEvent.click(screen.getByTestId("artifact-section-toggle-advanced"));
    expect(screen.getByTestId("artifact-field-deep")).toBeInTheDocument();
  });

  it("routes extended values through custom_fields on save", async () => {
    const onSave = vi.fn().mockResolvedValue(undefined);
    mockDefinition([
      spec({ name: "title" }),
      spec({ name: "sap_id", kind: "extended", section: "custom" }),
    ]);
    render(
      <ArtifactForm
        itemType="Risk"
        artifactId="r-1"
        initialValues={{ title: "T", custom_fields: { sap_id: "S-1" } }}
        onSave={onSave}
      />
    );
    await userEvent.clear(await screen.findByTestId("artifact-field-sap_id"));
    await userEvent.type(screen.getByTestId("artifact-field-sap_id"), "S-2");
    await userEvent.click(screen.getByTestId("artifact-form-save"));
    await waitFor(() =>
      expect(onSave).toHaveBeenCalledWith(
        expect.objectContaining({ custom_fields: { sap_id: "S-2" } }),
        expect.objectContaining({ attributes: expect.any(Array) })
      )
    );
  });

  it("reports dirty state to the parent and clears it after a save", async () => {
    const onDirtyChange = vi.fn();
    mockDefinition([spec({ name: "title" })]);
    render(
      <ArtifactForm
        itemType="Risk"
        artifactId="r-1"
        initialValues={{ title: "T" }}
        onSave={vi.fn().mockResolvedValue(undefined)}
        onDirtyChange={onDirtyChange}
      />
    );
    await userEvent.type(await screen.findByTestId("artifact-field-title"), "X");
    await waitFor(() => expect(onDirtyChange).toHaveBeenCalledWith(true));
    await userEvent.click(screen.getByTestId("artifact-form-save"));
    await waitFor(() => expect(onDirtyChange).toHaveBeenLastCalledWith(false));
  });

  it("keeps in-progress edits when the parent re-renders with a fresh initialValues object", async () => {
    mockDefinition([spec({ name: "title" })]);
    const props = {
      itemType: "Risk" as const,
      artifactId: "r-1",
      onSave: vi.fn().mockResolvedValue(undefined),
    };
    const { rerender } = render(<ArtifactForm {...props} initialValues={{ title: "T" }} />);
    await userEvent.type(await screen.findByTestId("artifact-field-title"), "X");
    expect(screen.getByTestId("artifact-field-title")).toHaveValue("TX");
    // Same DATA, new object identity — exactly what an inline
    // `initialValues={{ ... }}` at a call site produces on every parent render.
    rerender(<ArtifactForm {...props} initialValues={{ title: "T" }} />);
    expect(screen.getByTestId("artifact-field-title")).toHaveValue("TX");
  });

  it("keeps in-progress edits when initialValues has the same content in a different key order", async () => {
    // I-2 fix round: a parent building initialValues via a conditional spread
    // (e.g. `{...(isNew ? {} : {status}), ...artifact}`) can produce the same
    // content in a different key order across renders. A content-signature
    // comparison (`JSON.stringify`) is insertion-order sensitive and would
    // treat this as "changed", silently wiping the user's typing.
    mockDefinition([spec({ name: "title" }), spec({ name: "status", type: "text" })]);
    const props = {
      itemType: "Risk" as const,
      artifactId: "r-1",
      onSave: vi.fn().mockResolvedValue(undefined),
    };
    const { rerender } = render(
      <ArtifactForm {...props} initialValues={{ title: "T", status: "open" }} />
    );
    await userEvent.type(await screen.findByTestId("artifact-field-title"), "X");
    expect(screen.getByTestId("artifact-field-title")).toHaveValue("TX");
    // Same content, keys reordered.
    rerender(<ArtifactForm {...props} initialValues={{ status: "open", title: "T" }} />);
    expect(screen.getByTestId("artifact-field-title")).toHaveValue("TX");
  });

  it("resets form state when the parent switches to a genuinely different artifact", async () => {
    // The "legitimate reset" case the original fix must not break: switching
    // to a different artifact (the rollout waves reuse one mounted form
    // across a list selection) must still discard the previous artifact's
    // in-progress edits and load the new one's values.
    mockDefinition([spec({ name: "title" })]);
    const onSave = vi.fn().mockResolvedValue(undefined);
    const { rerender } = render(
      <ArtifactForm
        itemType="Risk"
        artifactId="r-1"
        initialValues={{ title: "First" }}
        onSave={onSave}
      />
    );
    await userEvent.type(await screen.findByTestId("artifact-field-title"), "X");
    expect(screen.getByTestId("artifact-field-title")).toHaveValue("FirstX");
    rerender(
      <ArtifactForm
        itemType="Risk"
        artifactId="r-2"
        initialValues={{ title: "Second" }}
        onSave={onSave}
      />
    );
    expect(await screen.findByTestId("artifact-field-title")).toHaveValue("Second");
  });

  it("attaches a server field error to its own field", async () => {
    mockDefinition([spec({ name: "title" })]);
    // The real client throws the parsed body; `extractErrorMessage` prefers
    // `details[0].errors[0]`, so the flat message alone would be "is required"
    // with the attribute name already stripped.
    const onSave = vi.fn().mockRejectedValue({
      error: {
        code: "VALIDATION_ERROR",
        message: "title: is required",
        details: [{ field: "title", errors: ["is required"] }],
      },
    });
    render(
      <ArtifactForm
        itemType="Risk"
        artifactId="r-1"
        initialValues={{ title: "T" }}
        onSave={onSave}
      />
    );
    await userEvent.click(await screen.findByTestId("artifact-form-save"));
    await waitFor(() =>
      expect(screen.getByTestId("artifact-field-title")).toHaveAttribute("aria-invalid", "true")
    );
  });

  it("shows an unmatched error message in the form-level banner", async () => {
    mockDefinition([spec({ name: "title" })]);
    const onSave = vi.fn().mockRejectedValue({
      error: { code: "INTERNAL_SERVER_ERROR", message: "Internal server error", details: [] },
    });
    render(
      <ArtifactForm
        itemType="Risk"
        artifactId="r-1"
        initialValues={{ title: "T" }}
        onSave={onSave}
      />
    );
    await userEvent.click(await screen.findByTestId("artifact-form-save"));
    expect(await screen.findByTestId("artifact-form-error")).toHaveTextContent(
      "Internal server error"
    );
  });

  // GitHub #677: the shared save-error banner replaced the hand-written
  // RequirementForm/TestCaseForm banners. A save that fails must be announced
  // to screen-reader users — the banner is an assertive live region, not just
  // a red paragraph that silently appears.
  it("announces a failed save through an assertive live region (#677)", async () => {
    mockDefinition([spec({ name: "title" })]);
    const onSave = vi.fn().mockRejectedValue({
      error: { code: "INTERNAL_SERVER_ERROR", message: "Internal server error", details: [] },
    });
    render(
      <ArtifactForm
        itemType="Risk"
        artifactId="r-1"
        initialValues={{ title: "T" }}
        onSave={onSave}
      />
    );
    await userEvent.click(await screen.findByTestId("artifact-form-save"));
    const banner = await screen.findByTestId("artifact-form-error");
    expect(banner).toHaveAttribute("role", "alert");
    expect(banner).toHaveAttribute("aria-live", "assertive");
  });

  it("offers the deprecate action behind ConfirmDialog only when an outdated transition is allowed", async () => {
    mockDefinition([spec({ name: "title" })]);
    vi.mocked(workflowTransitionsApi.getTransitions).mockResolvedValue({
      current_state: "draft",
      states: ["draft", "deprecated"],
      allowed_transitions: [
        { target_state: "deprecated", requires_change_reason: false, signature_gate: false },
      ],
      proposed_by: null,
    });
    const onDeprecate = vi.fn().mockResolvedValue(undefined);
    const { unmount } = render(
      <ArtifactForm
        itemType="Risk"
        artifactId="r-1"
        initialValues={{ title: "T" }}
        onSave={vi.fn()}
        workflowArtifactType="risk"
      />
    );
    await screen.findByTestId("artifact-field-title");
    expect(screen.queryByTestId("artifact-form-deprecate")).not.toBeInTheDocument();
    expect(screen.queryByTestId("artifact-form-delete")).not.toBeInTheDocument();
    unmount();

    render(
      <ArtifactForm
        itemType="Risk"
        artifactId="r-1"
        initialValues={{ title: "T" }}
        onSave={vi.fn()}
        onDeprecate={onDeprecate}
        workflowArtifactType="risk"
      />
    );
    await userEvent.click(await screen.findByTestId("artifact-form-deprecate"));
    await userEvent.click(screen.getByTestId("artifact-form-deprecate-confirm"));
    await waitFor(() => expect(onDeprecate).toHaveBeenCalledWith("deprecated", ""));
  });

  it("disables every control in read mode", async () => {
    mockDefinition([spec({ name: "title" })]);
    render(
      <ArtifactForm
        itemType="Risk"
        artifactId="r-1"
        initialValues={{ title: "T" }}
        onSave={vi.fn()}
        mode="read"
      />
    );
    expect(await screen.findByTestId("artifact-field-title")).toBeDisabled();
    expect(screen.queryByTestId("artifact-form-save")).not.toBeInTheDocument();
  });

  it("shows an error banner when the definition cannot be loaded", async () => {
    vi.mocked(attributeDefinitionsApi.getWorkspace).mockRejectedValue(new Error("boom"));
    render(
      <ArtifactForm
        itemType="Risk"
        artifactId="r-1"
        initialValues={{ title: "T" }}
        onSave={vi.fn()}
      />
    );
    const banner = await screen.findByTestId("artifact-form-load-error");
    expect(banner).toBeInTheDocument();
    // GitHub #677: the banner appears dynamically, so it is an assertive live
    // region — a screen reader user is told the form failed to load.
    expect(banner).toHaveAttribute("role", "alert");
    expect(banner).toHaveAttribute("aria-live", "assertive");
  });
});

describe("ArtifactForm create required gate (issue #583)", () => {
  beforeEach(() => {
    vi.mocked(attributeDefinitionsApi.getWorkspace).mockReset();
    vi.mocked(usersApi.list).mockReset();
    vi.mocked(usersApi.list).mockResolvedValue([]);
  });

  // F1 (#583): the required gate must consider only fields the form actually
  // renders in create mode. A hidden required attribute without a default is
  // the server's own concern — a create payload omitting it is satisfied by
  // the backend's own bootstrap contract (`required = not blank AND not
  // has_default`), and blocking Create in the UI for a field the user cannot
  // see or edit is a permanent, unexplained block.
  it("does not let a hidden required attribute block Create (F1)", async () => {
    const onSave = vi.fn().mockResolvedValue(undefined);
    mockDefinition([
      spec({ name: "title", required: true }),
      spec({ name: "hidden_required", required: true, visible: false }),
    ]);
    render(
      <ArtifactForm
        itemType="Risk"
        artifactId={null}
        initialValues={{ title: "Visible title" }}
        onSave={onSave}
      />
    );
    const save = await screen.findByTestId("artifact-form-save");
    expect(save).toBeEnabled();
    await userEvent.click(save);
    await waitFor(() =>
      expect(onSave).toHaveBeenCalledWith(
        expect.objectContaining({ title: "Visible title" }),
        expect.objectContaining({ attributes: expect.any(Array) })
      )
    );
  });

  it("does not let a hidden section's required attribute block Create (F1, section-level visibility)", async () => {
    const onSave = vi.fn().mockResolvedValue(undefined);
    mockDefinition(
      [
        spec({ name: "title", required: true, section: "general" }),
        spec({ name: "locked_in", required: true, section: "hidden_section" }),
      ],
      [
        section({ name: "general", order: 0 }),
        section({ name: "hidden_section", order: 1, visible: false }),
      ]
    );
    render(
      <ArtifactForm
        itemType="Risk"
        artifactId={null}
        initialValues={{ title: "T" }}
        onSave={onSave}
      />
    );
    await screen.findByTestId("artifact-field-title");
    expect(screen.getByTestId("artifact-form-save")).toBeEnabled();
  });

  it("still refuses the click for a visible required field without a value (gate stays strict for rendered fields)", async () => {
    const onSave = vi.fn().mockResolvedValue(undefined);
    mockDefinition([
      spec({ name: "title", required: true }),
      spec({ name: "note", required: true, type: "textarea" }),
    ]);
    render(
      <ArtifactForm
        itemType="Risk"
        artifactId={null}
        initialValues={{ title: "T" }}
        onSave={onSave}
      />
    );
    const save = await screen.findByTestId("artifact-form-save");
    // #1732: the action is reachable; the refusal happens on click and names
    // the field.
    expect(save).toBeEnabled();
    await userEvent.click(save);
    expect(onSave).not.toHaveBeenCalled();
    expect(await screen.findByTestId("artifact-field-note-error")).toHaveAttribute("role", "alert");

    await userEvent.type(screen.getByTestId("artifact-field-note"), "filled");
    // Typing clears the click-time message again.
    expect(screen.queryByTestId("artifact-field-note-error")).toBeNull();

    await userEvent.click(save);
    await waitFor(() =>
      expect(onSave).toHaveBeenCalledWith(
        expect.objectContaining({ note: "filled" }),
        expect.objectContaining({ attributes: expect.any(Array) })
      )
    );
  });

  it("does not let an invisible required attribute inside a resolvable widget block Create (F1, widget-bound fields)", async () => {
    const onSave = vi.fn().mockResolvedValue(undefined);
    mockDefinition([
      spec({ name: "title", required: true }),
      spec({
        name: "risk_matrix",
        type: "widget",
        widget_key: "risk_matrix_rpz",
        fields: ["probability", "impact", "detection"],
        section: "classification",
      }),
      spec({
        name: "probability",
        type: "enum",
        required: true,
        section: "classification",
        order: 4,
      }),
      spec({ name: "impact", type: "enum", required: true, section: "classification", order: 5 }),
      spec({ name: "detection", type: "number", section: "classification", order: 8 }),
    ]);
    render(
      <ArtifactForm
        itemType="Risk"
        artifactId={null}
        initialValues={{ title: "T" }}
        onSave={onSave}
      />
    );
    const save = await screen.findByTestId("artifact-form-save");
    expect(save).toBeEnabled();
    await userEvent.click(save);
    await waitFor(() =>
      expect(onSave).toHaveBeenCalledWith(
        expect.objectContaining({ title: "T" }),
        expect.objectContaining({ attributes: expect.any(Array) })
      )
    );
  });

  // F2 (#583): a definition that loads successfully but carries no attributes
  // is unusable in create mode — no title input, nothing for the focus trap.
  // Treat it like a load failure so the legacy minimal fallback renders.
  it("falls back when a create-mode definition loads with an empty attributes list (F2)", async () => {
    mockDefinition([]);
    render(
      <ArtifactForm
        itemType="Risk"
        artifactId={null}
        initialValues={{ title: "" }}
        onSave={vi.fn()}
        definitionFallback={<div data-testid="artifact-form-fallback">legacy minimal form</div>}
      />
    );
    const banner = await screen.findByTestId("artifact-form-load-error");
    expect(banner).toBeInTheDocument();
    expect(banner).toHaveAttribute("role", "alert");
    expect(screen.getByTestId("artifact-form-fallback")).toBeInTheDocument();
    expect(screen.queryByTestId("artifact-form-create")).not.toBeInTheDocument();
  });

  it("keeps rendering the definition form when a loaded definition has attributes (F2 negative)", async () => {
    mockDefinition([spec({ name: "title", required: true })]);
    render(
      <ArtifactForm
        itemType="Risk"
        artifactId={null}
        initialValues={{ title: "" }}
        onSave={vi.fn()}
        definitionFallback={<div data-testid="artifact-form-fallback">legacy minimal form</div>}
      />
    );
    expect(await screen.findByTestId("artifact-form-create")).toBeInTheDocument();
    expect(screen.queryByTestId("artifact-form-fallback")).not.toBeInTheDocument();
  });

  // F3 (#583): a required enum's <select> has no empty option, so the browser
  // shows the first option while the state stays unset — a single-option enum
  // could never be "filled" and Create stayed blocked. Gate and UI must agree.
  it("initializes a required enum in create mode with its first option (F3)", async () => {
    const onSave = vi.fn().mockResolvedValue(undefined);
    mockDefinition([
      spec({ name: "title", required: true }),
      spec({
        name: "priority",
        type: "enum",
        required: true,
        order: 2,
        options: [
          { value: "high", label_de: "Hoch", label_en: "High" },
          { value: "low", label_de: "Niedrig", label_en: "Low" },
        ],
      }),
    ]);
    render(
      <ArtifactForm
        itemType="Risk"
        artifactId={null}
        initialValues={{ title: "T" }}
        onSave={onSave}
      />
    );
    const select = await screen.findByTestId("artifact-field-priority");
    expect(select.tagName).toBe("SELECT");
    // No empty option is rendered for a required select, so the browser
    // displays the first option — the state must carry that same value.
    expect(select).toHaveValue("high");
    expect(screen.getByTestId("artifact-form-save")).toBeEnabled();
    await userEvent.click(screen.getByTestId("artifact-form-save"));
    await waitFor(() =>
      expect(onSave).toHaveBeenCalledWith(
        expect.objectContaining({ title: "T", priority: "high" }),
        expect.objectContaining({ attributes: expect.any(Array) })
      )
    );
  });

  it("initializes a required extended enum through custom_fields (F3, extended kind)", async () => {
    const onSave = vi.fn().mockResolvedValue(undefined);
    mockDefinition([
      spec({ name: "title", required: true }),
      spec({
        name: "severity",
        kind: "extended",
        type: "enum",
        required: true,
        section: "custom",
        order: 2,
        options: [{ value: "major", label_de: "Major", label_en: "Major" }],
      }),
    ]);
    render(
      <ArtifactForm
        itemType="Risk"
        artifactId={null}
        initialValues={{ title: "T" }}
        onSave={onSave}
      />
    );
    await screen.findByTestId("artifact-field-severity");
    expect(screen.getByTestId("artifact-form-save")).toBeEnabled();
    await userEvent.click(screen.getByTestId("artifact-form-save"));
    await waitFor(() =>
      expect(onSave).toHaveBeenCalledWith(
        expect.objectContaining({ title: "T", custom_fields: { severity: "major" } }),
        expect.objectContaining({ attributes: expect.any(Array) })
      )
    );
  });

  it("does not override an explicit value of a required enum (F3 guard)", async () => {
    const onSave = vi.fn().mockResolvedValue(undefined);
    mockDefinition([
      spec({ name: "title", required: true }),
      spec({
        name: "priority",
        type: "enum",
        required: true,
        order: 2,
        options: [
          { value: "high", label_de: "Hoch", label_en: "High" },
          { value: "low", label_de: "Niedrig", label_en: "Low" },
        ],
      }),
    ]);
    render(
      <ArtifactForm
        itemType="Risk"
        artifactId={null}
        initialValues={{ title: "T", priority: "low" }}
        onSave={onSave}
      />
    );
    expect(await screen.findByTestId("artifact-field-priority")).toHaveValue("low");
    await userEvent.click(screen.getByTestId("artifact-form-save"));
    await waitFor(() =>
      expect(onSave).toHaveBeenCalledWith(
        expect.objectContaining({ title: "T", priority: "low" }),
        expect.objectContaining({ attributes: expect.any(Array) })
      )
    );
  });

  it("does not initialize a required enum in edit mode (F3 guard)", async () => {
    const onSave = vi.fn().mockResolvedValue(undefined);
    mockDefinition([
      spec({
        name: "priority",
        type: "enum",
        required: true,
        options: [
          { value: "high", label_de: "Hoch", label_en: "High" },
          { value: "low", label_de: "Niedrig", label_en: "Low" },
        ],
      }),
    ]);
    render(
      <ArtifactForm
        itemType="Risk"
        artifactId="r-1"
        initialValues={{ priority: null }}
        onSave={onSave}
      />
    );
    // EnumSelect renders no empty <option> for a required select, so jsdom
    // normalizes the display to the first option — but the underlying state
    // must stay unset in edit mode: the user chooses, no silent default.
    await screen.findByTestId("artifact-field-priority");
    await userEvent.click(screen.getByTestId("artifact-form-save"));
    await waitFor(() =>
      expect(onSave).toHaveBeenCalledWith(
        expect.objectContaining({ priority: null }),
        expect.objectContaining({ attributes: expect.any(Array) })
      )
    );
  });

  it("does not initialize an optional enum in create mode (F3 guard)", async () => {
    mockDefinition([
      spec({
        name: "mood",
        type: "enum",
        required: false,
        options: [{ value: "calm", label_de: "Ruhig", label_en: "Calm" }],
      }),
    ]);
    render(<ArtifactForm itemType="Risk" artifactId={null} initialValues={{}} onSave={vi.fn()} />);
    // EnumSelect renders the empty "None" option for an optional select and
    // the state stays unset until the user picks one.
    expect(await screen.findByTestId("artifact-field-mood")).toHaveValue("");
  });
});

// F-4 (Task 25 fix round 1): `requiresChangeReason` had zero coverage in the
// shared suite — every prior assertion lived only in `RequirementArtifactForm
// .test.tsx`, which exercises the adapter, not the shared renderer's own
// gating logic (create-mode suppression, read-mode suppression, the
// cross-artifact reset, and the "reason-only edit is still dirty" fold-in).
describe("ArtifactForm requiresChangeReason", () => {
  beforeEach(() => {
    vi.mocked(attributeDefinitionsApi.getWorkspace).mockReset();
    vi.mocked(usersApi.list).mockReset();
    vi.mocked(usersApi.list).mockResolvedValue([]);
  });

  it("does not render the change-reason field in create mode", async () => {
    mockDefinition([spec({ name: "title" })]);
    render(
      <ArtifactForm
        itemType="Risk"
        artifactId={null}
        initialValues={{ title: "T" }}
        onSave={vi.fn()}
        requiresChangeReason
      />
    );
    await screen.findByTestId("artifact-field-title");
    expect(screen.queryByTestId("artifact-form-change-reason")).not.toBeInTheDocument();
  });

  it("does not render the change-reason field in read mode", async () => {
    mockDefinition([spec({ name: "title" })]);
    render(
      <ArtifactForm
        itemType="Risk"
        artifactId="r-1"
        initialValues={{ title: "T" }}
        onSave={vi.fn()}
        requiresChangeReason
        mode="read"
      />
    );
    expect(await screen.findByTestId("artifact-field-title")).toBeDisabled();
    expect(screen.queryByTestId("artifact-form-change-reason")).not.toBeInTheDocument();
  });

  it("clears a typed change reason when the parent switches to a different artifact", async () => {
    mockDefinition([spec({ name: "title" })]);
    const { rerender } = render(
      <ArtifactForm
        itemType="Risk"
        artifactId="r-1"
        initialValues={{ title: "First" }}
        onSave={vi.fn()}
        requiresChangeReason
      />
    );
    await userEvent.type(
      await screen.findByTestId("artifact-form-change-reason"),
      "explaining the edit"
    );
    expect(screen.getByTestId("artifact-form-change-reason")).toHaveValue("explaining the edit");
    rerender(
      <ArtifactForm
        itemType="Risk"
        artifactId="r-2"
        initialValues={{ title: "Second" }}
        onSave={vi.fn()}
        requiresChangeReason
      />
    );
    await waitFor(() => expect(screen.getByTestId("artifact-form-change-reason")).toHaveValue(""));
  });

  it("reports dirty when only the change reason was typed, no field edited", async () => {
    mockDefinition([spec({ name: "title" })]);
    const onDirtyChange = vi.fn();
    render(
      <ArtifactForm
        itemType="Risk"
        artifactId="r-1"
        initialValues={{ title: "T" }}
        onSave={vi.fn()}
        requiresChangeReason
        onDirtyChange={onDirtyChange}
      />
    );
    await userEvent.type(await screen.findByTestId("artifact-form-change-reason"), "x");
    await waitFor(() => expect(onDirtyChange).toHaveBeenCalledWith(true));
  });
});

/**
 * The backend never checks that a widget attribute's `fields` match its
 * `widget_key` (`validate_meta_only_change` ignores
 * `CORE_EDITABLE_META_PROPERTIES`), so both of these definitions are things a
 * tenant admin can actually PUT today.
 */
describe("ArtifactForm widget guard", () => {
  beforeEach(() => {
    vi.mocked(attributeDefinitionsApi.getWorkspace).mockReset();
    vi.mocked(usersApi.list).mockReset();
    vi.mocked(usersApi.list).mockResolvedValue([]);
  });

  it("degrades to a visible message for an unknown widget_key instead of crashing the form", async () => {
    mockDefinition([
      spec({ name: "title" }),
      spec({
        name: "future_thing",
        type: "widget",
        // A key this frontend build predates — reachable whenever the backend's
        // WIDGET_KEYS grows ahead of a deployed bundle.
        widget_key: "some_future_widget" as never,
        fields: ["title"],
      }),
    ]);
    render(
      <ArtifactForm
        itemType="Risk"
        artifactId="r-1"
        initialValues={{ title: "T" }}
        onSave={vi.fn()}
      />
    );
    expect(
      await screen.findByTestId("artifact-widget-unsupported-future_thing")
    ).toBeInTheDocument();
    // The rest of the form still rendered — this is the whole point.
    expect(screen.getByTestId("artifact-form-save")).toBeInTheDocument();
  });

  it("does not hand a mismatched widget its fields, and keeps those fields editable", async () => {
    // `steps_editor` (reads fields[0] only) pointed at Risk's three-field
    // matrix: without the guard, `impact` and `detection` would be suppressed
    // as "a widget draws them" while nothing draws them.
    mockDefinition([
      spec({
        name: "risk_matrix",
        type: "widget",
        widget_key: "steps_editor",
        fields: ["probability", "impact", "detection"],
        section: "classification",
      }),
      spec({ name: "probability", type: "enum", section: "classification", order: 4 }),
      spec({ name: "impact", type: "enum", section: "classification", order: 5 }),
      spec({ name: "detection", type: "number", section: "classification", order: 8 }),
    ]);
    render(
      <ArtifactForm
        itemType="Risk"
        artifactId="r-1"
        initialValues={{ probability: "low", impact: "high", detection: 3 }}
        onSave={vi.fn()}
      />
    );
    expect(
      await screen.findByTestId("artifact-widget-unsupported-risk_matrix")
    ).toBeInTheDocument();
    expect(screen.queryByTestId("artifact-widget-risk_matrix")).not.toBeInTheDocument();
    expect(screen.getByTestId("artifact-field-probability")).toBeInTheDocument();
    expect(screen.getByTestId("artifact-field-impact")).toBeInTheDocument();
    expect(screen.getByTestId("artifact-field-detection")).toHaveValue(3);
  });

  it("still renders a widget whose own name is included in its own fields list", async () => {
    // I-1 fix round: a `markdown_tab_group` widget named "notes" with
    // `fields: ["notes"]` used to add "notes" to `widgetOwned` (from the
    // widget's OWN `fields` list) as well as excluding it from standalone
    // rendering as the field it names, then also NOT rendering the widget
    // itself because... — proven live: the widget rendered NEITHER as itself
    // NOR as a standalone field. It just vanished, no error, no warning.
    mockDefinition([
      spec({ name: "title" }),
      spec({
        name: "notes",
        type: "widget",
        widget_key: "markdown_tab_group",
        fields: ["notes"],
        section: "general",
      }),
    ]);
    render(
      <ArtifactForm
        itemType="Risk"
        artifactId="r-1"
        initialValues={{ title: "T", notes: "some text" }}
        onSave={vi.fn()}
      />
    );
    expect(await screen.findByTestId("artifact-widget-notes")).toBeInTheDocument();
    expect(screen.queryByTestId("artifact-field-notes")).not.toBeInTheDocument();
  });

  it("renders the real bootstrapped risk_matrix definition as a widget", async () => {
    mockDefinition(REAL_RISK_WIDGET_ATTRS);
    render(
      <ArtifactForm
        itemType="Risk"
        artifactId="r-1"
        initialValues={{ probability: "high", impact: "high", detection: 4 }}
        onSave={vi.fn()}
      />
    );
    const widget = await screen.findByTestId("artifact-widget-risk_matrix");
    expect(widget).toBeInTheDocument();
    // 3 x 3 x 4 — proves the widget actually received its bound values.
    expect(screen.getByTestId("artifact-widget-risk_matrix-rpn")).toHaveTextContent("36");
    expect(screen.queryByTestId("artifact-widget-unsupported-risk_matrix")).not.toBeInTheDocument();
  });
});

describe("ArtifactForm user directory", () => {
  beforeEach(() => {
    vi.mocked(attributeDefinitionsApi.getWorkspace).mockReset();
    vi.mocked(usersApi.list).mockReset();
  });

  it("signals that the user directory is unreadable instead of showing an empty picker", async () => {
    // `GET /api/v1/users/` is tenant-admin-only; every other role gets a 403.
    vi.mocked(usersApi.list).mockRejectedValue(new Error("Forbidden"));
    mockDefinition([spec({ name: "owner_user", type: "user" })]);
    render(
      <ArtifactForm
        itemType="Risk"
        artifactId="r-1"
        initialValues={{ owner_user: "u-1" }}
        onSave={vi.fn()}
      />
    );
    expect(
      await screen.findByTestId("artifact-field-owner_user-directory-unavailable")
    ).toBeInTheDocument();
    // The already-assigned user is still selectable, so a save cannot silently
    // drop the owner.
    expect(screen.getByTestId("artifact-field-owner_user")).toHaveValue("u-1");
  });

  it("shows no warning when the directory loads", async () => {
    vi.mocked(usersApi.list).mockResolvedValue([
      { id: "u-1", username: "alice", email: "a@example.com" } as never,
    ]);
    mockDefinition([spec({ name: "owner_user", type: "user" })]);
    render(
      <ArtifactForm
        itemType="Risk"
        artifactId="r-1"
        initialValues={{ owner_user: "u-1" }}
        onSave={vi.fn()}
      />
    );
    await screen.findByTestId("artifact-field-owner_user");
    await waitFor(() =>
      expect(
        screen.queryByTestId("artifact-field-owner_user-directory-unavailable")
      ).not.toBeInTheDocument()
    );
  });
});

// Attribut v3 WS2 (#936): the definition-driven renderer maps the new `actor`
// type onto `ActorPicker` (single/multiple by the attribute's `multiple`), the
// `priority` enum onto `EnumSelect`, and keeps a locked `editable="system"`
// field non-editable.
describe("ArtifactForm field mapping (WS2 #936)", () => {
  beforeEach(() => {
    vi.mocked(attributeDefinitionsApi.getWorkspace).mockReset();
    vi.mocked(usersApi.list).mockReset();
    vi.mocked(usersApi.list).mockResolvedValue([]);
    vi.mocked(actorsApi.list).mockReset();
    vi.mocked(actorsApi.list).mockResolvedValue([
      { id: "u-1", name: "Alice Admin", email: "alice@example.com" },
    ]);
  });

  it("maps an actor attribute onto the ActorPicker combobox instead of a text input", async () => {
    mockDefinition([spec({ name: "owner", type: "actor" })]);
    render(
      <ArtifactForm
        itemType="Requirement"
        artifactId="r-1"
        initialValues={{ owner: { kind: "user", id: "u-1" } }}
        onSave={vi.fn()}
      />
    );
    expect(await screen.findByRole("combobox")).toBeInTheDocument();
    // The generic TextField must NOT have rendered the value.
    expect(screen.queryByDisplayValue("u-1")).not.toBeInTheDocument();
  });

  it("renders a multiple actor attribute as a chip list", async () => {
    mockDefinition([spec({ name: "deciders", type: "actor", multiple: true })]);
    render(
      <ArtifactForm
        itemType="Requirement"
        artifactId="r-1"
        initialValues={{
          deciders: { multiple: true, items: [{ kind: "user", id: "u-1" }] },
        }}
        onSave={vi.fn()}
      />
    );
    const chip = await screen.findByTestId("artifact-field-deciders-chip");
    // The actor directory loads asynchronously; wait until the chip resolves the id.
    await waitFor(() => expect(chip).toHaveTextContent("Alice Admin"));
  });

  it("maps the priority enum onto a select with the low|medium|high|critical scale", async () => {
    mockDefinition([
      spec({
        name: "priority",
        type: "enum",
        options: [
          { value: "low", label_de: "Niedrig", label_en: "Low" },
          { value: "medium", label_de: "Mittel", label_en: "Medium" },
          { value: "high", label_de: "Hoch", label_en: "High" },
          { value: "critical", label_de: "Kritisch", label_en: "Critical" },
        ],
      }),
    ]);
    render(
      <ArtifactForm
        itemType="Requirement"
        artifactId="r-1"
        initialValues={{ priority: "high" }}
        onSave={vi.fn()}
      />
    );
    const control = await screen.findByTestId("artifact-field-priority");
    expect(control.tagName).toBe("SELECT");
    expect(control).toHaveValue("high");
    expect(Array.from(control.querySelectorAll("option")).map((o) => o.value)).toEqual([
      "",
      "low",
      "medium",
      "high",
      "critical",
    ]);
  });

  it("renders the locked system id field as static text, never an editable input", async () => {
    mockDefinition([
      spec({
        name: "id",
        type: "text",
        editable: "system",
        locked: true,
        visible: true,
      }),
    ]);
    render(
      <ArtifactForm
        itemType="Requirement"
        artifactId="r-1"
        initialValues={{ id: "00000000-0000-0000-0000-000000000123" }}
        onSave={vi.fn()}
      />
    );
    const field = await screen.findByTestId("artifact-field-id");
    // A locked `editable: "system"` attribute is the Artifact's own identity:
    // shown as text, never typed over (reveal/copy/mask: WS3 #937).
    expect(field.tagName).toBe("SPAN");
    expect(field).toHaveTextContent("00000000-0000-0000-0000-000000000123");
    expect(screen.queryByRole("textbox")).not.toBeInTheDocument();
  });
});

describe("ArtifactForm display properties (WS3 #937)", () => {
  beforeEach(() => {
    vi.mocked(attributeDefinitionsApi.getWorkspace).mockReset();
    vi.mocked(usersApi.list).mockReset();
    vi.mocked(usersApi.list).mockResolvedValue([]);
  });

  it("renders an attribute without special display properties exactly as before", async () => {
    mockDefinition([spec({ name: "title" })]);
    render(
      <ArtifactForm
        itemType="Risk"
        artifactId="r-1"
        initialValues={{ title: "T" }}
        onSave={vi.fn()}
      />
    );
    // The ordinary control stays, and no RevealValue affordances appear.
    expect(await screen.findByTestId("artifact-field-title")).toHaveValue("T");
    expect(screen.queryByTestId("artifact-field-title-copy")).not.toBeInTheDocument();
    expect(screen.queryByTestId("artifact-field-title-reveal")).not.toBeInTheDocument();
  });

  it("applies display_format=mono to an editable text field", async () => {
    mockDefinition([spec({ name: "title", display_format: "mono" })]);
    render(
      <ArtifactForm
        itemType="Risk"
        artifactId="r-1"
        initialValues={{ title: "T" }}
        onSave={vi.fn()}
      />
    );
    const control = await screen.findByTestId("artifact-field-title");
    // `.control` plus the mono modifier — the visual-only property.
    expect(control.classList.length).toBeGreaterThan(1);
  });

  it("renders a configured read-only list field through RevealValue as chips", async () => {
    mockDefinition([
      spec({
        name: "tags",
        type: "multi-enum",
        options: [
          { value: "a", label_de: "Alpha", label_en: "Alpha" },
          { value: "b", label_de: "Beta", label_en: "Beta" },
        ],
        display_format: "chips",
        copyable: true,
        mask: "short",
      }),
    ]);
    render(
      <ArtifactForm
        itemType="Risk"
        artifactId="r-1"
        mode="read"
        initialValues={{ tags: ["a", "b"] }}
        onSave={vi.fn()}
      />
    );
    expect(await screen.findByTestId("artifact-field-tags-chips")).toBeInTheDocument();
    expect(screen.getAllByTestId("artifact-field-tags-chip")).toHaveLength(2);
    expect(screen.getByTestId("artifact-field-tags-copy")).toBeInTheDocument();
    // The editable multi-enum control is not rendered in the display path.
    expect(screen.queryByTestId("artifact-field-tags-option-a")).not.toBeInTheDocument();
  });

  it("drives the system id field from reveal=click + mask=short + copyable", async () => {
    const user = userEvent.setup();
    const uuid = "12345678-1234-4abc-8def-1234567890ab";
    mockDefinition([
      spec({
        name: "uid",
        type: "text",
        editable: "system",
        visible: true,
        reveal: "click",
        mask: "short",
        copyable: true,
      }),
    ]);
    render(
      <ArtifactForm
        itemType="Requirement"
        artifactId="r-1"
        initialValues={{ uid: uuid }}
        onSave={vi.fn()}
      />
    );
    // Hidden until revealed.
    const reveal = await screen.findByTestId("artifact-field-uid-reveal");
    expect(screen.queryByTestId("artifact-field-uid-value")).not.toBeInTheDocument();

    await user.click(reveal);
    const shown = screen.getByTestId("artifact-field-uid-value");
    // mask="short": 8 chars + ellipsis, not the full UUID.
    expect(shown).toHaveTextContent("12345678…");
    expect(shown).not.toHaveTextContent(uuid);
    // copyable is offered independently of the mask.
    expect(screen.getByTestId("artifact-field-uid-copy")).toBeInTheDocument();
  });
});

describe("ArtifactForm layout engine (WS4 #938)", () => {
  beforeEach(() => {
    vi.mocked(attributeDefinitionsApi.getWorkspace).mockReset();
    vi.mocked(usersApi.list).mockReset();
    vi.mocked(usersApi.list).mockResolvedValue([]);
  });

  it("defaults every section and field to full span when no flow is stored", async () => {
    mockDefinition([
      spec({ name: "title", section: "general", order: 0 }),
      spec({ name: "description", type: "textarea", section: "general", order: 1 }),
    ]);
    render(
      <ArtifactForm
        itemType="Risk"
        artifactId="r-1"
        initialValues={{ title: "T" }}
        onSave={vi.fn()}
      />
    );
    await screen.findByTestId("artifact-field-title");
    expect(screen.getByTestId("artifact-section-general")).toHaveAttribute("data-columns", "12");
    expect(screen.getByTestId("artifact-field-cell-title")).toHaveAttribute("data-columns", "12");
    expect(screen.getByTestId("artifact-field-cell-description")).toHaveAttribute(
      "data-columns",
      "12"
    );
    // No flow => no spacers at all (the pre-WS4 rendering).
    expect(screen.queryByTestId(/^artifact-section-spacer-/)).not.toBeInTheDocument();
    expect(screen.queryByTestId(/^artifact-field-spacer-/)).not.toBeInTheDocument();
  });

  it("orders sections and spacers by the stored section_flow", async () => {
    mockDefinition(
      [
        spec({ name: "title", section: "general", order: 0 }),
        spec({ name: "uid", section: "change_control", order: 0 }),
      ],
      [section({ name: "general", order: 0 }), section({ name: "change_control", order: 1 })],
      [
        { kind: "section", name: "change_control" },
        { kind: "spacer", size: "md" },
        { kind: "section", name: "general" },
      ]
    );
    render(
      <ArtifactForm
        itemType="Risk"
        artifactId="r-1"
        initialValues={{ title: "T" }}
        onSave={vi.fn()}
      />
    );
    await screen.findByTestId("artifact-field-title");
    const grid = screen.getByTestId("artifact-sections-grid");
    expect(Array.from(grid.children).map((child) => child.getAttribute("data-testid"))).toEqual([
      "artifact-section-change_control",
      "artifact-section-spacer-1",
      "artifact-section-general",
    ]);
    expect(screen.getByTestId("artifact-section-spacer-1")).toHaveAttribute("data-columns", "2");
  });

  it("maps attribute spans and spacers from the stored attribute_flow", async () => {
    mockDefinition(
      [
        spec({ name: "a", section: "general", order: 0 }),
        spec({ name: "b", section: "general", order: 1 }),
        spec({ name: "c", section: "general", order: 2 }),
      ],
      [
        section({
          name: "general",
          attribute_flow: [
            { kind: "attribute", name: "b", span: "half" },
            { kind: "spacer", size: "sm" },
            { kind: "attribute", name: "a", span: "quarter" },
          ],
        }),
      ]
    );
    render(
      <ArtifactForm
        itemType="Risk"
        artifactId="r-1"
        initialValues={{ a: "A", b: "B", c: "C" }}
        onSave={vi.fn()}
      />
    );
    await screen.findByTestId("artifact-field-a");
    const body = screen.getByTestId("artifact-section-body-general");
    expect(Array.from(body.children).map((child) => child.getAttribute("data-testid"))).toEqual([
      "artifact-field-cell-b",
      "artifact-field-spacer-general-1",
      "artifact-field-cell-a",
      "artifact-field-cell-c",
    ]);
    expect(screen.getByTestId("artifact-field-cell-b")).toHaveAttribute("data-columns", "6");
    expect(screen.getByTestId("artifact-field-cell-a")).toHaveAttribute("data-columns", "3");
    expect(screen.getByTestId("artifact-field-spacer-general-1")).toHaveAttribute(
      "data-columns",
      "1"
    );
    // Unpositioned attribute keeps full width (additive derivation).
    expect(screen.getByTestId("artifact-field-cell-c")).toHaveAttribute("data-columns", "12");
  });

  it("maps a half section onto the 12-column grid", async () => {
    mockDefinition(
      [spec({ name: "a", section: "left", order: 0 })],
      [section({ name: "left", order: 0, layout: "half" })]
    );
    render(<ArtifactForm itemType="Risk" artifactId="r-1" initialValues={{}} onSave={vi.fn()} />);
    await screen.findByTestId("artifact-field-a");
    expect(screen.getByTestId("artifact-section-left")).toHaveAttribute("data-columns", "6");
  });

  it("collapses the grid to one column and hides spacers below the md breakpoint (CSS contract)", () => {
    const css = readFileSync(
      join(__dirname, "..", "components", "shared", "ArtifactForm", "ArtifactForm.module.css"),
      "utf-8"
    );
    expect(css).toContain("grid-template-columns: repeat(12, 1fr)");
    expect(css).toContain("@media (max-width: 768px)");
    expect(css).toContain("grid-column: 1 / -1;");
    expect(css).toMatch(/\.spacerToken\s*\{\s*display:\s*none;/);
  });
});

// GitHub #1192: the approval gate (Rule 5) demands fields that the resolved
// definition can declare `required: false` — the canonical case is
// `acceptance_criteria` under the standard/extended preset. The form overlays
// the effective gate flag from `GET /api/v1/attribute-schema/` so those fields
// are visibly marked BEFORE a refused "Freigeben", not only after one.
describe("ArtifactForm gate-required marking (#1192)", () => {
  beforeEach(() => {
    vi.mocked(attributeDefinitionsApi.getWorkspace).mockReset();
    vi.mocked(attributeDefinitionsApi.getSchema).mockReset();
    vi.mocked(usersApi.list).mockReset();
    vi.mocked(usersApi.list).mockResolvedValue([]);
    vi.mocked(attributeDefinitionsApi.getSchema).mockResolvedValue([]);
  });

  it("marks a gate-required field the definition declares required:false", async () => {
    mockDefinition([spec({ name: "acceptance_criteria", type: "textarea", required: false })]);
    vi.mocked(attributeDefinitionsApi.getSchema).mockResolvedValue([
      {
        entity_type: "Requirement",
        attribute_name: "acceptance_criteria",
        is_visible: true,
        is_required: true,
        tier: "standard",
      },
    ] as never);

    render(
      <ArtifactForm
        itemType="Requirement"
        artifactId="r-1"
        initialValues={{ acceptance_criteria: "" }}
        onSave={vi.fn()}
      />
    );

    const control = await screen.findByTestId("artifact-field-acceptance_criteria");
    // The gate set arrives asynchronously with the schema discovery request.
    await waitFor(() => expect(control).toHaveAttribute("aria-required", "true"));
    // Visible marker: the label carries the shared `required` class, which the
    // stylesheet turns into the trailing `" *"` (ArtifactForm.module.css).
    const label = document.querySelector('label[for="artifact-field-acceptance_criteria"]');
    expect(label?.className).toContain("required");
  });

  it("keeps a definition-required field marked without any gate row", async () => {
    mockDefinition([spec({ name: "title", required: true })]);
    render(
      <ArtifactForm
        itemType="Requirement"
        artifactId="r-1"
        initialValues={{ title: "T" }}
        onSave={vi.fn()}
      />
    );
    const control = await screen.findByTestId("artifact-field-title");
    await waitFor(() => expect(control).toHaveAttribute("aria-required", "true"));
  });

  it("does not mark an unrelated field when the schema only gates another one", async () => {
    mockDefinition([spec({ name: "title", required: false })]);
    vi.mocked(attributeDefinitionsApi.getSchema).mockResolvedValue([
      {
        entity_type: "Requirement",
        attribute_name: "acceptance_criteria",
        is_visible: true,
        is_required: true,
      },
    ] as never);

    render(
      <ArtifactForm
        itemType="Requirement"
        artifactId="r-1"
        initialValues={{ title: "T" }}
        onSave={vi.fn()}
      />
    );

    const control = await screen.findByTestId("artifact-field-title");
    // Settle the discovery request first, so the negative assertion cannot pass
    // merely because the overlay had not arrived yet.
    await waitFor(() =>
      expect(attributeDefinitionsApi.getSchema).toHaveBeenCalledWith("ws-1", "Requirement")
    );
    expect(control).toHaveAttribute("aria-required", "false");
    const label = document.querySelector('label[for="artifact-field-title"]');
    expect(label?.className ?? "").not.toContain("required");
  });
});

/**
 * R2F-002 — the action area's 23 flat props (8 of them booleans) became ONE
 * structured `ActionState`. A discriminated `mode` union was explicitly ruled
 * out by the gate: `changeReasonNeeded && confirmDeprecate` is reachable.
 */
describe("ActionState contract (R2F-002)", () => {
  it("requires every nested group at compile time", () => {
    const complete: ActionState = {
      common: { isReadOnly: false, saving: false, missingCreateValue: false },
      create: {
        artifactId: "r-1",
        saveTestId: "artifact-form-save",
        missingCreateLabels: [],
        hintVisible: false,
      },
      changeReason: {
        needed: true,
        value: "",
        invalid: false,
        ref: { current: null },
        errorId: "artifact-form-change-reason-error",
        onChange: () => undefined,
      },
      deprecate: {
        needed: true,
        missing: true,
        confirm: false,
        value: "",
        transition: undefined,
        transitionsError: null,
        onRequest: () => undefined,
        onCancel: () => undefined,
        onChangeReason: () => undefined,
        onConfirm: () => Promise.resolve(),
      },
    };
    expect(complete.common.isReadOnly).toBe(false);

    // @ts-expect-error omitting the `deprecate` group must not compile
    const withoutDeprecate: ActionState = {
      common: complete.common,
      create: complete.create,
      changeReason: complete.changeReason,
    };
    // The value exists at runtime (types erase); the contract is compile-time.
    // Removing a group from ActionState makes the directive above unused and
    // fails `tsc`. The same probe also lives in `action-state.ts` so the
    // production build (`tsconfig.build.json`) enforces it.
    expect(withoutDeprecate).toBeDefined();
  });

  it("renders a refused change-reason alert and a blocked deprecate dialog concurrently", async () => {
    mockDefinition([spec({ name: "title" })]);
    vi.mocked(workflowTransitionsApi.getTransitions).mockResolvedValue({
      current_state: "draft",
      states: ["draft", "deprecated"],
      allowed_transitions: [
        {
          target_state: "deprecated",
          requires_change_reason: true,
          signature_gate: false,
        },
      ],
      proposed_by: null,
    });

    render(
      <ArtifactForm
        itemType="Risk"
        artifactId="r-1"
        initialValues={{ title: "T" }}
        onSave={vi.fn().mockResolvedValue(undefined)}
        onDeprecate={vi.fn().mockResolvedValue(undefined)}
        workflowArtifactType="risk"
        requiresChangeReason
      />
    );

    const changeReasonField = await screen.findByTestId("artifact-form-change-reason");

    // (1) Edit mode + mandatory change reason: refusing a save with an empty
    // reason marks the field invalid and shows its own role="alert" message.
    await userEvent.click(screen.getByTestId("artifact-form-save"));
    expect(changeReasonField).toHaveAttribute("aria-invalid", "true");
    const fieldAlert = document.getElementById("artifact-form-change-reason-error");
    expect(fieldAlert).not.toBeNull();
    expect(fieldAlert).toHaveAttribute("role", "alert");

    // (2) While that alert is still displayed, open the deprecate dialog. Its
    // own reason is also empty, so its confirm button must stay disabled.
    await userEvent.click(await screen.findByTestId("artifact-form-deprecate"));
    expect(await screen.findByTestId("artifact-form-deprecate-dialog")).toBeInTheDocument();
    expect(screen.getByTestId("artifact-form-deprecate-confirm")).toBeDisabled();

    // Both flags are true at the same time — the state a `mode` union would
    // have made unrepresentable.
    expect(document.getElementById("artifact-form-change-reason-error")).toHaveAttribute(
      "role",
      "alert"
    );
    expect(screen.getByTestId("artifact-form-deprecate-confirm")).toBeDisabled();
  });
});

/**
 * Issue #2109 (S2-04): validation output appeared before the user acted.
 *
 * Measured on beta.8 against the "Neue Anforderung" create dialog of an empty
 * form: `ariaInvalid: 0, alerts: 0` but already `statusHint: "Pflichtfelder
 * fehlen noch: Titel"` — a required-field message rendered while the user had
 * not touched a single control. The per-field messages (and `aria-invalid`)
 * only arrived after the click, i.e. the two channels disagreed about the same
 * form state.
 *
 * The contract pinned here is the usual one, per field:
 *   (a) nothing on first render,
 *   (b) nothing while the still-invalid control has focus and is being typed in,
 *   (c) the field-level message once it is blurred,
 *   (d) every missing field at once when the form is submitted.
 * Submit stays the gate: it is reachable at any time (#1732) and refuses the
 * save until every required field is filled.
 */
describe("ArtifactForm validation timing (#2109)", () => {
  beforeEach(() => {
    vi.mocked(attributeDefinitionsApi.getWorkspace).mockReset();
    vi.mocked(usersApi.list).mockReset();
    vi.mocked(usersApi.list).mockResolvedValue([]);
  });

  function renderEmptyCreateForm(onSave = vi.fn().mockResolvedValue(undefined)) {
    mockDefinition([
      spec({ name: "title", required: true }),
      spec({
        name: "note",
        required: true,
        type: "textarea",
        order: 1,
        label: { de: "Notiz", en: "Note" },
      }),
    ]);
    render(
      <ArtifactForm
        itemType="Risk"
        artifactId={null}
        initialValues={{ title: "", note: "" }}
        onSave={onSave}
      />
    );
    return onSave;
  }

  it("(a) shows no validation output on first render", async () => {
    renderEmptyCreateForm();
    const title = await screen.findByTestId("artifact-field-title");

    // No field-level message, no assertive alert and no summary hint before
    // the user has done anything.
    expect(screen.queryByRole("alert")).toBeNull();
    expect(screen.queryByTestId("artifact-field-title-error")).toBeNull();
    expect(screen.queryByTestId("artifact-field-note-error")).toBeNull();
    expect(screen.queryByTestId("artifact-form-create-hint")).toBeNull();
    expect(title).not.toHaveAttribute("aria-invalid", "true");
    expect(screen.getByTestId("artifact-field-note")).not.toHaveAttribute("aria-invalid", "true");
  });

  it("(b) keeps a still-invalid field quiet while it has focus", async () => {
    const user = userEvent.setup();
    renderEmptyCreateForm();
    const title = await screen.findByTestId("artifact-field-title");

    await user.click(title);
    // A whitespace-only prefix is still an empty required value — but the user
    // is mid-typing, so nothing is announced yet.
    await user.type(title, " ");

    expect(title).toHaveFocus();
    expect(screen.queryByRole("alert")).toBeNull();
    expect(screen.queryByTestId("artifact-form-create-hint")).toBeNull();
  });

  it("(c) reports the field after it is blurred", async () => {
    const user = userEvent.setup();
    renderEmptyCreateForm();
    const title = await screen.findByTestId("artifact-field-title");

    await user.click(title);
    await user.tab();

    const error = await screen.findByTestId("artifact-field-title-error");
    expect(error).toHaveAttribute("role", "alert");
    expect(title).toHaveAttribute("aria-invalid", "true");
    expect(title).toHaveAttribute(
      "aria-describedby",
      expect.stringContaining("artifact-field-title-error")
    );
    // The field the user never visited says nothing yet.
    expect(screen.queryByTestId("artifact-field-note-error")).toBeNull();
    expect(screen.getByTestId("artifact-field-note")).not.toHaveAttribute("aria-invalid", "true");
  });

  it("(d) still surfaces every missing required field on submit", async () => {
    const user = userEvent.setup();
    const onSave = renderEmptyCreateForm();
    const title = await screen.findByTestId("artifact-field-title");
    const note = await screen.findByTestId("artifact-field-note");

    await user.click(screen.getByTestId("artifact-form-save"));

    // The submit gate holds: nothing is saved …
    expect(onSave).not.toHaveBeenCalled();
    // … and every untouched required field reports itself, not only the one
    // the user happened to interact with.
    expect(await screen.findByTestId("artifact-field-title-error")).toHaveAttribute(
      "role",
      "alert"
    );
    expect(await screen.findByTestId("artifact-field-note-error")).toHaveAttribute("role", "alert");
    expect(title).toHaveAttribute("aria-invalid", "true");
    expect(note).toHaveAttribute("aria-invalid", "true");
    // The summary names both, now that a click has asked for the verdict.
    const hint = await screen.findByTestId("artifact-form-create-hint");
    expect(hint).toHaveAttribute("role", "status");
  });

  it("clears the field message only once the value is actually valid", async () => {
    const user = userEvent.setup();
    renderEmptyCreateForm();
    const title = await screen.findByTestId("artifact-field-title");

    await user.click(title);
    await user.tab();
    expect(await screen.findByTestId("artifact-field-title-error")).toBeInTheDocument();

    // Back into the field and type a real value: the message goes away.
    await user.click(title);
    await user.type(title, "Ein Titel");
    expect(screen.queryByTestId("artifact-field-title-error")).toBeNull();
    expect(title).not.toHaveAttribute("aria-invalid", "true");
  });
});

/**
 * H-69: a save used to reconcile against the `values` snapshot the request was
 * built from (`response ?? values`), so anything edited while the request was
 * in flight was overwritten by the echo and marked clean. The hook now merges
 * into the CURRENT values and re-anchors the dirty baseline to what the server
 * actually confirmed.
 */
describe("useArtifactFormState save reconciliation (H-69)", () => {
  beforeEach(() => {
    vi.mocked(attributeDefinitionsApi.getWorkspace).mockReset();
    vi.mocked(usersApi.list).mockReset();
    vi.mocked(usersApi.list).mockResolvedValue([]);
  });

  it("keeps a field edited while the save was in flight and leaves it dirty", async () => {
    mockDefinition([spec({ name: "title" })]);
    let resolveSave!: (value: ArtifactFormValues) => void;
    const onSave = vi.fn(
      () =>
        new Promise<ArtifactFormValues>((resolve) => {
          resolveSave = resolve;
        })
    );
    const onDirtyChange = vi.fn();
    const { result } = renderHook(() =>
      useArtifactFormState({
        itemType: "Risk",
        artifactId: "r-1",
        initialValues: { title: "T" },
        onSave,
        onDirtyChange,
      })
    );
    await waitFor(() => expect(result.current.definition).not.toBeNull());

    act(() => result.current.update(spec({ name: "title" }), "TX"));
    let savePromise!: Promise<void>;
    act(() => {
      savePromise = result.current.handleSave();
    });
    expect(onSave).toHaveBeenCalledTimes(1);

    // The user keeps typing while the request is in flight.
    act(() => result.current.update(spec({ name: "title" }), "TXY"));

    await act(async () => {
      resolveSave({ title: "TX" });
      await savePromise;
    });

    // The in-flight edit was never part of the payload: the server echo must
    // not overwrite it ...
    expect(result.current.values.title).toBe("TXY");
    // ... and it must stay reported as unsaved.
    await waitFor(() => expect(onDirtyChange).toHaveBeenLastCalledWith(true));
  });

  it("keeps an in-flight edit when the save returns no values", async () => {
    mockDefinition([spec({ name: "title" })]);
    let resolveSave!: () => void;
    const onSave = vi.fn(
      () =>
        new Promise<void>((resolve) => {
          resolveSave = resolve;
        })
    );
    const onDirtyChange = vi.fn();
    const { result } = renderHook(() =>
      useArtifactFormState({
        itemType: "Risk",
        artifactId: "r-1",
        initialValues: { title: "T" },
        onSave,
        onDirtyChange,
      })
    );
    await waitFor(() => expect(result.current.definition).not.toBeNull());

    act(() => result.current.update(spec({ name: "title" }), "TX"));
    let savePromise!: Promise<void>;
    act(() => {
      savePromise = result.current.handleSave();
    });
    act(() => result.current.update(spec({ name: "title" }), "TXY"));

    await act(async () => {
      resolveSave();
      await savePromise;
    });

    expect(result.current.values.title).toBe("TXY");
    await waitFor(() => expect(onDirtyChange).toHaveBeenLastCalledWith(true));
  });
});
