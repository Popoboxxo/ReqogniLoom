/**
 * RequirementList — delete dialog wiring under the extended preset (#811).
 *
 * The dialog is presentational; the lifecycle lives in `useRequirementDelete`.
 * This integration test pins the parent's pass-through: a workspace with the
 * extended preset renders the change-reason field, an empty confirm does not
 * call `onDelete` and shows the error, and a filled reason is sent trimmed.
 */

import { beforeEach, describe, it, expect, vi } from "vitest";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import { RequirementList } from "./RequirementList";
import * as authModule from "../../context/AuthContext";
import { resolveLocaleKey } from "../../test/i18n-test-helpers";
import type { Requirement } from "../../types";

vi.mock("../../context/AuthContext");
vi.mock("../../context/WorkspaceContext", () => ({
  useWorkspace: () => ({ activeWorkspace: { id: "ws-a", preset: "extended" } }),
  useOptionalWorkspace: () => ({ activeWorkspace: { id: "ws-a", preset: "extended" } }),
}));
vi.mock("../shared/WorkspaceTree/useWorkspaceLocks", () => ({
  useWorkspaceLocks: () => ({}),
}));

function t(key: string, opts?: string | Record<string, unknown>): string {
  if (typeof opts === "string") return opts;
  const template = resolveLocaleKey(key) ?? key;
  if (!opts) return template;
  return template.replace(/\{\{(\w+)\}\}/g, (_match, name: string) => String(opts[name] ?? ""));
}

vi.mock("react-i18next", () => ({
  useTranslation: () => ({ t }),
}));

function makeRequirement(overrides: Partial<Requirement> = {}): Requirement {
  return {
    id: "req-1",
    workspace_id: "ws-1",
    title: "Brake pressure",
    description: "",
    category: "functional",
    status: "draft",
    version: 1,
    created_at: "2026-01-01T00:00:00Z",
    updated_at: "2026-01-01T00:00:00Z",
    ...overrides,
  };
}

const REQUIREMENT = makeRequirement();

function renderList(onDelete = vi.fn().mockResolvedValue(true)) {
  vi.mocked(authModule.useAuth).mockReturnValue({
    roles: ["editor"],
  } as unknown as ReturnType<typeof authModule.useAuth>);
  const view = render(
    <RequirementList
      requirements={[REQUIREMENT]}
      onSelect={vi.fn()}
      onDelete={onDelete}
      onCreateNew={vi.fn()}
      allocation="all"
      onAllocationChange={vi.fn()}
      level="all"
      onLevelChange={vi.fn()}
    />
  );
  return { ...view, onDelete };
}

describe("RequirementList — extended-preset delete dialog (#811)", () => {
  beforeEach(() => {
    window.sessionStorage.clear();
    vi.clearAllMocks();
  });

  it("blocks an empty reason, then sends the trimmed reason and closes on success", async () => {
    const user = userEvent.setup();
    const { onDelete } = renderList();

    await user.click(screen.getByTestId(`req-row-delete-${REQUIREMENT.id}`));
    await waitFor(() => expect(screen.getByTestId("req-delete-dialog")).toBeInTheDocument());

    const field = screen.getByTestId("req-delete-change-reason");
    expect(field).toBeRequired();
    expect(field).toHaveAttribute("aria-required", "true");

    // Empty reason: the hook refuses to call onDelete and marks the field.
    await user.click(screen.getByTestId("req-confirm-delete-btn"));
    expect(onDelete).not.toHaveBeenCalled();
    expect(screen.getByTestId("req-delete-dialog")).toBeInTheDocument();
    expect(field).toHaveAttribute("aria-invalid", "true");
    expect(screen.getByTestId("req-delete-change-reason-error")).toHaveTextContent(
      resolveLocaleKey("req.changeReasonRequired") ?? ""
    );

    // Filled reason: cleared error, onDelete receives the trimmed value.
    await user.type(field, "  superseded by REQ-2  ");
    expect(field).toHaveAttribute("aria-invalid", "false");
    await user.click(screen.getByTestId("req-confirm-delete-btn"));

    await waitFor(() => expect(onDelete).toHaveBeenCalledWith("req-1", "superseded by REQ-2"));
    await waitFor(() => expect(screen.queryByTestId("req-delete-dialog")).not.toBeInTheDocument());
  });

  it("keeps the dialog open when the delete is rejected", async () => {
    const user = userEvent.setup();
    const { onDelete } = renderList(vi.fn().mockResolvedValue(false));

    await user.click(screen.getByTestId(`req-row-delete-${REQUIREMENT.id}`));
    await user.type(screen.getByTestId("req-delete-change-reason"), "superseded");
    await user.click(screen.getByTestId("req-confirm-delete-btn"));

    await waitFor(() => expect(onDelete).toHaveBeenCalledWith("req-1", "superseded"));
    expect(screen.getByTestId("req-delete-dialog")).toBeInTheDocument();
  });

  it("cancel closes without calling onDelete", async () => {
    const user = userEvent.setup();
    const { onDelete } = renderList();

    await user.click(screen.getByTestId(`req-row-delete-${REQUIREMENT.id}`));
    await user.click(screen.getByTestId("req-cancel-delete-btn"));

    expect(onDelete).not.toHaveBeenCalled();
    expect(screen.queryByTestId("req-delete-dialog")).not.toBeInTheDocument();
  });
});
