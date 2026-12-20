/**
 * M-1267 — the mandatory reason textarea owns the initial focus.
 *
 * When the workflow demands a change reason, the reason is the only field the
 * user has to fill in before confirming. Leaving focus on the footer button
 * (or <body>) makes keyboard users tab backwards into the field.
 */
import { render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { ArchiveConfirmDialog } from "./ArchiveConfirmDialog";

function renderDialog(requiresChangeReason: boolean) {
  render(
    <ArchiveConfirmDialog
      itemLabel="Ziel A"
      confirmLabel="Archivieren"
      requiresChangeReason={requiresChangeReason}
      onConfirm={vi.fn()}
      onCancel={vi.fn()}
    />
  );
}

describe("ArchiveConfirmDialog focus management (M-1267)", () => {
  it("focuses the mandatory reason textarea on open", () => {
    renderDialog(true);

    expect(screen.getByTestId("goal-archive-dialog-reason")).toHaveFocus();
  });

  it("renders no reason field when the move needs no change reason", () => {
    renderDialog(false);

    expect(screen.queryByTestId("goal-archive-dialog-reason")).not.toBeInTheDocument();
  });
});
