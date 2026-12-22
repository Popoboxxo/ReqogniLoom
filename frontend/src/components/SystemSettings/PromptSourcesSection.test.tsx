import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { PromptSourcesSection } from "./PromptSourcesSection";
import { promptSourcesApi, type PromptSource } from "../../api/prompt-sources";
import "../../i18n/index";

vi.mock("../../api/prompt-sources", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../../api/prompt-sources")>();
  return {
    ...actual,
    promptSourcesApi: {
      list: vi.fn(),
      create: vi.fn(),
      update: vi.fn(),
      remove: vi.fn(),
      test: vi.fn(),
      listPrompts: vi.fn(),
      readPrompt: vi.fn(),
      importPrompt: vi.fn(),
    },
  };
});

const SOURCE: PromptSource = {
  id: "11111111-1111-1111-1111-111111111111",
  label: "Team library",
  repo_url: "https://git.example.com/prompts.git",
  ref: "v1.4.2",
  path: "slots/",
  is_enabled: true,
  priority: 10,
  auth_token_is_set: true,
  last_checked_at: "2026-12-22T00:00:00+00:00",
  last_check_ok: true,
  last_check_message: "3 prompt(s) at v1.4.2",
  last_resolved_sha: "abcdef1234567890abcdef1234567890abcdef12",
  created_at: "2026-12-22T00:00:00+00:00",
  modified_at: "2026-12-22T00:00:00+00:00",
};

function listWith(sources: PromptSource[], envActive = sources.length === 0) {
  return {
    sources,
    env_fallback: {
      mode: "builtin",
      is_active: envActive,
      error: null,
    },
  };
}

describe("PromptSourcesSection", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(promptSourcesApi.list).mockResolvedValue(listWith([SOURCE]));
    vi.mocked(promptSourcesApi.create).mockResolvedValue({ ...SOURCE });
    vi.mocked(promptSourcesApi.update).mockResolvedValue({ ...SOURCE });
    vi.mocked(promptSourcesApi.test).mockResolvedValue({
      ok: true,
      message: "3 prompt(s) at v1.4.2",
      sha: SOURCE.last_resolved_sha,
      slot_names: ["need_to_sysreq"],
      source: { ...SOURCE },
    });
    vi.mocked(promptSourcesApi.listPrompts).mockResolvedValue({
      prompts: [{ name: "need_to_sysreq", source_id: SOURCE.id }],
      count: 1,
    });
    vi.mocked(promptSourcesApi.readPrompt).mockResolvedValue({
      name: "need_to_sysreq",
      content: "LIB-BODY",
      provenance: {
        kind: "git-pinned",
        ref: "v1.4.2",
        sha: SOURCE.last_resolved_sha,
        path: "slots/need_to_sysreq.md",
        version: null,
        label: "git@v1.4.2",
      },
    });
    vi.mocked(promptSourcesApi.importPrompt).mockResolvedValue({
      slot: { name: "need_to_sysreq" },
      imported_from: {
        kind: "git-pinned",
        ref: "v1.4.2",
        sha: SOURCE.last_resolved_sha,
        path: "slots/need_to_sysreq.md",
        version: null,
        label: "git@v1.4.2",
      },
      findings: [],
    });
  });

  it("renders the configured libraries with their pin and status", async () => {
    render(<PromptSourcesSection />);

    expect(await screen.findByText("Team library")).toBeInTheDocument();
    expect(screen.getByText("https://git.example.com/prompts.git")).toBeInTheDocument();
    expect(screen.getByTestId(`prompt-source-status-${SOURCE.id}`)).toBeInTheDocument();
    // The resolved SHA is what makes a rendered prompt reproducible.
    expect(screen.getByText("abcdef123456")).toBeInTheDocument();
  });

  it("reports that the environment fallback applies while no library exists", async () => {
    vi.mocked(promptSourcesApi.list).mockResolvedValue(listWith([]));

    render(<PromptSourcesSection />);

    expect(await screen.findByTestId("prompt-sources-empty")).toBeInTheDocument();
    expect(screen.getByTestId("prompt-sources-env").textContent).toContain("builtin");
  });

  it("creates a library from the form", async () => {
    const user = userEvent.setup();
    render(<PromptSourcesSection />);
    await user.click(await screen.findByTestId("prompt-source-add"));

    await user.type(screen.getByTestId("prompt-source-field-label"), "Lib");
    await user.type(
      screen.getByTestId("prompt-source-field-repo"),
      "https://git.example.com/p.git"
    );
    await user.type(screen.getByTestId("prompt-source-field-ref"), "v2.0.0");
    await user.click(screen.getByTestId("prompt-source-save"));

    await waitFor(() => expect(promptSourcesApi.create).toHaveBeenCalledTimes(1));
    expect(vi.mocked(promptSourcesApi.create).mock.calls[0][0]).toMatchObject({
      label: "Lib",
      repo_url: "https://git.example.com/p.git",
      ref: "v2.0.0",
    });
  });

  it("omits the token on edit when the field is left empty", async () => {
    const user = userEvent.setup();
    render(<PromptSourcesSection />);
    await user.click(await screen.findByTestId(`prompt-source-edit-${SOURCE.id}`));

    await user.click(screen.getByTestId("prompt-source-save"));

    await waitFor(() => expect(promptSourcesApi.update).toHaveBeenCalledTimes(1));
    const payload = vi.mocked(promptSourcesApi.update).mock.calls[0][1];
    expect(payload).not.toHaveProperty("auth_token");
  });

  it("runs a connection test and shows its message", async () => {
    const user = userEvent.setup();
    render(<PromptSourcesSection />);
    await user.click(await screen.findByTestId(`prompt-source-test-${SOURCE.id}`));

    await waitFor(() => expect(promptSourcesApi.test).toHaveBeenCalledWith(SOURCE.id));
    expect(await screen.findAllByText("3 prompt(s) at v1.4.2")).not.toHaveLength(0);
  });

  it("browses the library, previews a prompt and imports it", async () => {
    const user = userEvent.setup();
    render(<PromptSourcesSection />);
    await user.click(await screen.findByTestId(`prompt-source-browse-${SOURCE.id}`));

    expect(await screen.findByTestId("prompt-source-library")).toBeInTheDocument();
    await user.click(screen.getByTestId("prompt-library-preview-need_to_sysreq"));
    expect(await screen.findByTestId("prompt-library-preview-body")).toHaveTextContent(
      "LIB-BODY"
    );

    await user.click(screen.getByTestId("prompt-library-import-need_to_sysreq"));
    await waitFor(() =>
      expect(promptSourcesApi.importPrompt).toHaveBeenCalledWith(
        SOURCE.id,
        "need_to_sysreq"
      )
    );
  });

  it("names the pin the library is browsed at before an import", async () => {
    // Security review, finding 5: an import is a fork, so the admin must see
    // which ref/SHA the body comes from while deciding, not only afterwards.
    const user = userEvent.setup();
    render(<PromptSourcesSection />);
    await user.click(await screen.findByTestId(`prompt-source-browse-${SOURCE.id}`));

    const origin = await screen.findByTestId("prompt-source-library-origin");
    expect(origin).toHaveTextContent("v1.4.2");
    expect(origin).toHaveTextContent("abcdef123456");
  });

  it("surfaces advisory validation findings after an import", async () => {
    vi.mocked(promptSourcesApi.importPrompt).mockResolvedValue({
      slot: { name: "need_to_sysreq" },
      imported_from: {
        kind: "git-pinned",
        ref: "v1.4.2",
        sha: SOURCE.last_resolved_sha,
        path: "slots/need_to_sysreq.md",
        version: null,
        label: "git@v1.4.2",
      },
      findings: [
        { code: "PROMPT_UNKNOWN_VAR", severity: "warning", message: "unknown var" },
      ],
    });
    const user = userEvent.setup();
    render(<PromptSourcesSection />);
    await user.click(await screen.findByTestId(`prompt-source-browse-${SOURCE.id}`));
    await user.click(
      await screen.findByTestId("prompt-library-import-need_to_sysreq")
    );

    // The import succeeded: the findings are reported as a notice, not an error.
    const notice = await screen.findByTestId("prompt-sources-notice");
    expect(notice).toHaveTextContent("v1.4.2");
    expect(notice.textContent ?? "").toMatch(/1/);
  });

  it("asks before deleting a library", async () => {
    const user = userEvent.setup();
    render(<PromptSourcesSection />);
    await user.click(await screen.findByTestId(`prompt-source-delete-${SOURCE.id}`));

    expect(await screen.findByTestId("prompt-source-delete-confirm")).toBeInTheDocument();
    expect(promptSourcesApi.remove).not.toHaveBeenCalled();
  });
});
