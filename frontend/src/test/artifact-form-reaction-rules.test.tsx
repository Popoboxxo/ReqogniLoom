/**
 * Reaction-rule integration of the shared artifact form (SPEC-reaction-rules):
 *
 *  1. `editable === "automation"` attributes render read-only (never an
 *     editable control) and are omitted from create AND update payloads.
 *  2. `manual_overrides` marks a computed attribute as manually kept and
 *     offers "Zurück auf berechnet" only when a reset handler is provided.
 *  3. The additive write-response `warnings` envelope is shown as an
 *     accessible, dismissible banner and never merged into the form values.
 */

import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { resolveLocaleKey } from "./i18n-test-helpers";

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

vi.mock("../api/users", () => ({
  usersApi: { list: vi.fn() },
}));

vi.mock("../api/actors", () => ({
  actorsApi: { list: vi.fn() },
}));

import { attributeDefinitionsApi } from "../api/attribute-definitions";
import { usersApi } from "../api/users";
import { ArtifactForm } from "../components/shared/ArtifactForm";
import type { AttributeSpec } from "../api/attribute-definitions";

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

function mockDefinition(attributes: AttributeSpec[]): void {
  vi.mocked(attributeDefinitionsApi.getWorkspace).mockResolvedValue({
    item_type: "Requirement",
    preset: "standard",
    is_customized: false,
    version: 1,
    attributes,
    origins: {},
    sections: [],
  });
}

describe("ArtifactForm automation attributes", () => {
  beforeEach(() => {
    vi.mocked(attributeDefinitionsApi.getWorkspace).mockReset();
    vi.mocked(usersApi.list).mockReset();
    vi.mocked(usersApi.list).mockResolvedValue([]);
  });

  it("renders an automation attribute as read-only display, never as an editable control", async () => {
    mockDefinition([
      spec({
        name: "severity",
        type: "enum",
        editable: "automation",
        options: [{ value: "high", label_de: "Hoch", label_en: "High" }],
        label: { de: "Schweregrad", en: "Severity" },
      }),
    ]);
    render(
      <ArtifactForm
        itemType="Requirement"
        artifactId="r-1"
        initialValues={{ severity: "high" }}
        onSave={vi.fn()}
      />
    );

    const display = await screen.findByTestId("artifact-field-severity");
    expect(display).toHaveTextContent("Hoch");
    // No editable control of any kind for the computed attribute.
    expect(screen.queryByRole("combobox")).not.toBeInTheDocument();
    expect(screen.queryByRole("textbox")).not.toBeInTheDocument();
    expect(document.querySelector("input, select, textarea")).toBeNull();
  });

  it("omits an automation value from the save payload", async () => {
    const onSave = vi.fn().mockResolvedValue(undefined);
    mockDefinition([
      spec({ name: "title" }),
      spec({ name: "severity", type: "enum", editable: "automation" }),
    ]);
    render(
      <ArtifactForm
        itemType="Requirement"
        artifactId="r-1"
        initialValues={{ title: "T", severity: "high" }}
        onSave={onSave}
      />
    );
    await userEvent.click(await screen.findByTestId("artifact-form-save"));
    await waitFor(() => expect(onSave).toHaveBeenCalled());
    expect(onSave.mock.calls[0][0]).not.toHaveProperty("severity");
    expect(onSave.mock.calls[0][0]).toMatchObject({ title: "T" });
  });
});

describe("ArtifactForm manual overrides", () => {
  beforeEach(() => {
    vi.mocked(attributeDefinitionsApi.getWorkspace).mockReset();
    vi.mocked(usersApi.list).mockReset();
    vi.mocked(usersApi.list).mockResolvedValue([]);
  });

  it("marks a manually kept automation value and resets it through the handler", async () => {
    const onResetOverride = vi.fn();
    mockDefinition([spec({ name: "severity", type: "enum", editable: "automation" })]);
    render(
      <ArtifactForm
        itemType="Requirement"
        artifactId="r-1"
        initialValues={{ severity: "high" }}
        onSave={vi.fn()}
        manualOverrides={["severity"]}
        onResetOverride={onResetOverride}
      />
    );

    expect(await screen.findByTestId("artifact-field-severity-manual-badge")).toBeInTheDocument();
    const reset = screen.getByTestId("artifact-field-severity-reset-override");
    expect(reset).toHaveTextContent("Zurück auf berechnet");
    await userEvent.click(reset);
    expect(onResetOverride).toHaveBeenCalledWith("severity");
  });

  it("shows the badge without a reset button when no handler is wired", async () => {
    mockDefinition([spec({ name: "severity", type: "enum", editable: "automation" })]);
    render(
      <ArtifactForm
        itemType="Requirement"
        artifactId="r-1"
        initialValues={{ severity: "high" }}
        onSave={vi.fn()}
        manualOverrides={["severity"]}
      />
    );

    expect(await screen.findByTestId("artifact-field-severity-manual-badge")).toBeInTheDocument();
    expect(screen.queryByTestId("artifact-field-severity-reset-override")).not.toBeInTheDocument();
  });
});

describe("ArtifactForm reaction-rule warnings", () => {
  beforeEach(() => {
    vi.mocked(attributeDefinitionsApi.getWorkspace).mockReset();
    vi.mocked(usersApi.list).mockReset();
    vi.mocked(usersApi.list).mockResolvedValue([]);
  });

  it("shows the warning banner after a save and never sends warnings back", async () => {
    const onSave = vi
      .fn()
      .mockResolvedValueOnce({
        title: "T",
        warnings: [{ code: "RULE_WARNING", detail: "Budget fehlt", rule: "Kostenregel" }],
      })
      .mockResolvedValueOnce({ title: "T" });
    mockDefinition([spec({ name: "title" })]);
    render(
      <ArtifactForm
        itemType="Requirement"
        artifactId="r-1"
        initialValues={{ title: "T" }}
        onSave={onSave}
      />
    );

    await userEvent.click(await screen.findByTestId("artifact-form-save"));
    const banner = await screen.findByTestId("artifact-form-warnings");
    expect(banner).toHaveAttribute("role", "status");
    expect(banner).toHaveTextContent("Budget fehlt");
    expect(banner).toHaveTextContent("Kostenregel");

    // A second save proves the envelope key was not merged into the values.
    await userEvent.click(screen.getByTestId("artifact-form-save"));
    await waitFor(() => expect(onSave).toHaveBeenCalledTimes(2));
    expect(onSave.mock.calls[1][0]).not.toHaveProperty("warnings");
  });

  it("dismisses the warning banner", async () => {
    const onSave = vi.fn().mockResolvedValue({
      title: "T",
      warnings: [{ code: "RULE_WARNING", detail: "Budget fehlt", rule: null }],
    });
    mockDefinition([spec({ name: "title" })]);
    render(
      <ArtifactForm
        itemType="Requirement"
        artifactId="r-1"
        initialValues={{ title: "T" }}
        onSave={onSave}
      />
    );

    await userEvent.click(await screen.findByTestId("artifact-form-save"));
    await screen.findByTestId("artifact-form-warnings");
    await userEvent.click(screen.getByTestId("artifact-form-warnings-dismiss"));
    expect(screen.queryByTestId("artifact-form-warnings")).not.toBeInTheDocument();
  });

  it("does not resend a cached warnings envelope after switching artifacts", async () => {
    const onSave = vi
      .fn()
      .mockResolvedValueOnce({
        title: "T1",
        warnings: [{ code: "RULE_WARNING", detail: "Budget fehlt", rule: "Kostenregel" }],
      })
      .mockResolvedValueOnce({ title: "T2" });
    mockDefinition([spec({ name: "title" })]);
    const { rerender } = render(
      <ArtifactForm
        itemType="Requirement"
        artifactId="r-1"
        initialValues={{ title: "T1" }}
        onSave={onSave}
      />
    );

    await userEvent.click(await screen.findByTestId("artifact-form-save"));
    // The banner of the first save is visible ...
    expect(await screen.findByTestId("artifact-form-warnings")).toHaveTextContent("Budget fehlt");

    // ... and the next artifact arrives from a detail cache that still carries
    // the raw write response (the adapter caches `saved` including the
    // envelope). The form re-seeds its values from it on the switch.
    rerender(
      <ArtifactForm
        itemType="Requirement"
        artifactId="r-2"
        initialValues={{
          title: "T2",
          warnings: [{ code: "RULE_WARNING", detail: "veraltet", rule: null }],
        }}
        onSave={onSave}
      />
    );
    await waitFor(() => expect(screen.getByTestId("artifact-field-title")).toHaveValue("T2"));

    await userEvent.click(screen.getByTestId("artifact-form-save"));
    await waitFor(() => expect(onSave).toHaveBeenCalledTimes(2));
    expect(onSave.mock.calls[1][0]).not.toHaveProperty("warnings");
  });
});
