/**
 * #1287 — <MarkdownField> resolves `ui.markdown.toolbar` and drives the
 * existing MarkdownPreview textarea (no second editor).
 *
 * The toolbar itself is presentational; what this suite pins is the resolution
 * rule (`auto` = three lines or more), that the formatting buttons write
 * through `onChange`, and that the toggle persists the **user** level via the Q1
 * preference route (asserted at the API-client boundary).
 */

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("react-i18next", () => ({
  useTranslation: () => ({
    t: (key: string) => key,
    i18n: { language: "de" },
  }),
}));

vi.mock("../../../context/WorkspaceContext", () => ({
  useWorkspace: () => ({ activeWorkspace: { id: "ws-1", name: "WS" } }),
  useOptionalWorkspace: () => ({
    activeWorkspace: { id: "ws-1", name: "WS" },
  }),
}));

vi.mock("../../../api/client", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../../../api/client")>();
  return {
    ...actual,
    apiClient: { get: vi.fn(), patch: vi.fn(), patchKeepalive: vi.fn() },
  };
});

import { apiClient } from "../../../api/client";
import { MarkdownField } from "./MarkdownField";

function effective(values: Record<string, unknown> = {}): void {
  vi.mocked(apiClient.get).mockResolvedValue({
    workspace_id: "ws-1",
    values: Object.fromEntries(
      Object.entries(values).map(([key, value]) => [
        key,
        { value, source: "user" },
      ])
    ),
  });
}

function renderField(
  value: string,
  onChange = vi.fn()
): { editor: HTMLElement; onChange: ReturnType<typeof vi.fn> } {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  render(
    <QueryClientProvider client={client}>
      <MarkdownField id="field" value={value} onChange={onChange} />
    </QueryClientProvider>
  );
  // #2267: the field is a CodeMirror `contenteditable` now; `role="textbox"`
  // is the stable handle (same role the textarea had).
  return {
    editor: screen.getByRole("textbox") as HTMLElement,
    onChange,
  };
}

describe("MarkdownField (#1287)", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    effective();
    vi.mocked(apiClient.patchKeepalive).mockResolvedValue({
      scope: "user",
      workspace_id: null,
      values: {},
    });
  });

  it("hides the toolbar in auto mode for a single-line value", () => {
    renderField("one line");

    expect(screen.queryByTestId("md-toolbar")).not.toBeInTheDocument();
  });

  it("shows the toolbar in auto mode from three lines on", () => {
    renderField("one\ntwo\nthree");

    expect(screen.getByTestId("md-toolbar")).toBeInTheDocument();
    expect(screen.getByTestId("md-toolbar-bold")).toBeInTheDocument();
  });

  it("forces the toolbar on with the stored 'on' preference", async () => {
    effective({ "ui.markdown.toolbar": "on" });

    renderField("one line");

    expect(await screen.findByTestId("md-toolbar")).toBeInTheDocument();
  });

  it("formats the selection through the editor", async () => {
    effective({ "ui.markdown.toolbar": "on" });
    const { editor, onChange } = renderField("text");
    // Select the whole document with the real keybinding the editor binds
    // (`Mod-a`), then run the toolbar action against that selection.
    editor.focus();
    await userEvent.keyboard("{Control>}a{/Control}");

    fireEvent.click(await screen.findByTestId("md-toolbar-bold"));

    await waitFor(() => expect(onChange).toHaveBeenCalledWith("**text**"));
  });

  it("writes the user-level preference when the toolbar is toggled off", async () => {
    renderField("one\ntwo\nthree");

    fireEvent.click(screen.getByTestId("md-toolbar-toggle"));

    // The level write goes through the keepalive path (a preference changed
    // right before leaving a page must outlive the unload), not the plain PATCH.
    await waitFor(() =>
      expect(apiClient.patchKeepalive).toHaveBeenCalledWith(
        "/users/me/preference-values/",
        { values: { "ui.markdown.toolbar": "off" } }
      )
    );
  });

  it("hides the toolbar when the stored preference is 'off'", async () => {
    effective({ "ui.markdown.toolbar": "off" });

    renderField("one\ntwo\nthree");

    await waitFor(() =>
      expect(screen.queryByTestId("md-toolbar")).not.toBeInTheDocument()
    );
    expect(apiClient.get).toHaveBeenCalledWith(
      "/workspaces/ws-1/preference-values/effective/"
    );
    expect(screen.getByTestId("md-toolbar-toggle")).toBeInTheDocument();
  });
});
