/**
 * RequirementDeleteDialog — presentational delete confirmation (#811, #1393).
 *
 * Extracted from RequirementList.tsx: the hook keeps the lifecycle state, the
 * dialog only renders it. These tests pin the previously untested extended
 * preset branch: the change-reason field, its required/ARIA wiring (empty vs
 * filled), the visible validation error that keeps the dialog open, and the
 * cancel / confirm delegation.
 */

import { describe, it, expect, vi } from "vitest";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import {
  RequirementDeleteDialog,
  type RequirementDeleteDialogProps,
} from "./RequirementDeleteDialog";
import { resolveLocaleKey } from "../../test/i18n-test-helpers";

function t(key: string, opts?: Record<string, unknown>): string {
  const template = resolveLocaleKey(key) ?? key;
  if (!opts) return template;
  return template.replace(/\{\{(\w+)\}\}/g, (_match, name: string) => String(opts[name] ?? ""));
}

vi.mock("react-i18next", () => ({
  useTranslation: () => ({ t }),
}));

function renderDialog(overrides: Partial<RequirementDeleteDialogProps> = {}) {
  const props: RequirementDeleteDialogProps = {
    requirementTitle: "Brake pressure",
    changeReason: "",
    isDeleting: false,
    deleteAttempted: false,
    isChangeReasonRequired: true,
    onConfirm: vi.fn(),
    onCancel: vi.fn(),
    onReasonChange: vi.fn(),
    ...overrides,
  };
  const view = render(<RequirementDeleteDialog {...props} />);
  return { ...view, props };
}

describe("RequirementDeleteDialog — base confirm/cancel contract", () => {
  it("names the requirement and keeps the verbatim E2E testids", () => {
    renderDialog({ isChangeReasonRequired: false });

    expect(screen.getByTestId("req-delete-dialog")).toBeInTheDocument();
    expect(screen.getByTestId("req-delete-dialog-body")).toHaveTextContent("Brake pressure");
    expect(screen.getByTestId("req-confirm-delete-btn")).toBeInTheDocument();
    expect(screen.getByTestId("req-cancel-delete-btn")).toBeInTheDocument();
    // Non-extended preset: no change-reason field at all.
    expect(screen.queryByTestId("req-delete-change-reason")).not.toBeInTheDocument();
  });

  it("cancel closes without calling onConfirm", async () => {
    const user = userEvent.setup();
    const { props } = renderDialog({ isChangeReasonRequired: false });

    await user.click(screen.getByTestId("req-cancel-delete-btn"));

    expect(props.onCancel).toHaveBeenCalledTimes(1);
    expect(props.onConfirm).not.toHaveBeenCalled();
  });

  it("confirm delegates to onConfirm (retry path)", async () => {
    const user = userEvent.setup();
    const { props } = renderDialog({ isChangeReasonRequired: false });

    await user.click(screen.getByTestId("req-confirm-delete-btn"));

    expect(props.onConfirm).toHaveBeenCalledTimes(1);
  });

  it("disables the field and buttons while deleting", () => {
    renderDialog({ isChangeReasonRequired: true, isDeleting: true, changeReason: "x" });

    expect(screen.getByTestId("req-delete-change-reason")).toBeDisabled();
    expect(screen.getByTestId("req-confirm-delete-btn")).toBeDisabled();
    expect(screen.getByTestId("req-cancel-delete-btn")).toBeDisabled();
    expect(screen.getByTestId("req-confirm-delete-btn")).toHaveTextContent(
      resolveLocaleKey("actions.deleting") ?? "actions.deleting"
    );
  });
});

describe("RequirementDeleteDialog — extended change-reason branch (#811/#1393)", () => {
  it("renders the field with required marker and healthy ARIA wiring", () => {
    renderDialog({ isChangeReasonRequired: true });

    const field = screen.getByTestId("req-delete-change-reason");
    expect(field).toBeInTheDocument();
    expect(field).toBeRequired();
    expect(field).toHaveAttribute("aria-required", "true");
    expect(field).toHaveAttribute("aria-invalid", "false");
    expect(field).not.toHaveAttribute("aria-describedby");
    expect(
      screen.getByTestId("req-delete-dialog").querySelector('[data-required-marker="true"]')
    ).toBeInTheDocument();
    expect(screen.queryByTestId("req-delete-change-reason-error")).not.toBeInTheDocument();
  });

  it("marks an attempted empty reason invalid and shows the error, dialog stays open", () => {
    renderDialog({ isChangeReasonRequired: true, deleteAttempted: true, changeReason: "" });

    const field = screen.getByTestId("req-delete-change-reason");
    expect(field).toHaveAttribute("aria-invalid", "true");
    expect(field).toHaveAttribute("aria-describedby", "req-delete-change-reason-error");

    const error = screen.getByTestId("req-delete-change-reason-error");
    expect(error).toHaveAttribute("role", "alert");
    expect(error).toHaveAttribute("id", "req-delete-change-reason-error");
    expect(error).toHaveTextContent(resolveLocaleKey("req.changeReasonRequired") ?? "");
    // The dialog stays open on the validation error.
    expect(screen.getByTestId("req-delete-dialog")).toBeInTheDocument();
  });

  it("treats a whitespace-only reason as missing", () => {
    renderDialog({ isChangeReasonRequired: true, deleteAttempted: true, changeReason: "   " });

    expect(screen.getByTestId("req-delete-change-reason")).toHaveAttribute("aria-invalid", "true");
    expect(screen.getByTestId("req-delete-change-reason-error")).toBeInTheDocument();
  });

  it("clears invalid state and error once a non-empty reason is present", () => {
    renderDialog({
      isChangeReasonRequired: true,
      deleteAttempted: true,
      changeReason: "superseded by REQ-2",
    });

    const field = screen.getByTestId("req-delete-change-reason");
    expect(field).toHaveAttribute("aria-invalid", "false");
    expect(field).not.toHaveAttribute("aria-describedby");
    expect(screen.queryByTestId("req-delete-change-reason-error")).not.toBeInTheDocument();
  });

  it("reports typed values via onReasonChange", async () => {
    const user = userEvent.setup();
    const { props } = renderDialog({ isChangeReasonRequired: true });

    await user.type(screen.getByTestId("req-delete-change-reason"), "a");

    expect(props.onReasonChange).toHaveBeenCalledWith("a");
  });
});
