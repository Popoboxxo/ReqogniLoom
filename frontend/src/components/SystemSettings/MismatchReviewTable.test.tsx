import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { MismatchReviewTable } from "./MismatchReviewTable";
import { permissionDefaultsApi } from "../../api/permission-defaults";
// Real i18n singleton (same convention as MemorySystemSettingsSection.test.tsx):
// the component renders localized copy, so `t()` must resolve against the
// locale bundles instead of echoing the key back.
import "../../i18n/index";

vi.mock("../../api/permission-defaults", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../../api/permission-defaults")>();
  return {
    // Keep the real closed vocabulary (`CAPABILITY_KEYS`, ...) the table renders.
    ...actual,
    permissionDefaultsApi: {
      ...actual.permissionDefaultsApi,
      listMismatches: vi.fn(),
    },
  };
});

describe("MismatchReviewTable date filters (H-202)", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(permissionDefaultsApi.listMismatches).mockResolvedValue({
      count: 0,
      next: null,
      previous: null,
      results: [],
    });
  });

  it("sends `since` as the LOCAL start of the chosen day", async () => {
    render(<MismatchReviewTable />);
    await waitFor(() => expect(permissionDefaultsApi.listMismatches).toHaveBeenCalledTimes(1));

    fireEvent.change(screen.getByTestId("mismatch-filter-since"), {
      target: { value: "2026-01-15" },
    });

    await waitFor(() => expect(permissionDefaultsApi.listMismatches).toHaveBeenCalledTimes(2));
    const query = vi.mocked(permissionDefaultsApi.listMismatches).mock.calls[1][0];
    // In a non-UTC zone `new Date("2026-01-15")` (UTC midnight) is off by the
    // offset; in UTC this assertion alone cannot tell the two apart, which is
    // why the `until` case below pins the other half of the regression.
    expect(query?.since).toBe(new Date(2026, 0, 15, 0, 0, 0, 0).toISOString());
  });

  it("sends `until` as the LOCAL end of the chosen day, not its midnight", async () => {
    render(<MismatchReviewTable />);
    await waitFor(() => expect(permissionDefaultsApi.listMismatches).toHaveBeenCalledTimes(1));

    fireEvent.change(screen.getByTestId("mismatch-filter-until"), {
      target: { value: "2026-01-20" },
    });

    await waitFor(() => expect(permissionDefaultsApi.listMismatches).toHaveBeenCalledTimes(2));
    const query = vi.mocked(permissionDefaultsApi.listMismatches).mock.calls[1][0];
    // A midnight bound excludes the whole chosen day; the filter means "up to
    // and including this day".
    expect(query?.until).toBe(new Date(2026, 0, 20, 23, 59, 59, 999).toISOString());
  });

  it("spans exactly one local day between `since` and `until` for the same date", async () => {
    render(<MismatchReviewTable />);
    await waitFor(() => expect(permissionDefaultsApi.listMismatches).toHaveBeenCalledTimes(1));

    fireEvent.change(screen.getByTestId("mismatch-filter-since"), {
      target: { value: "2026-01-15" },
    });
    await waitFor(() => expect(permissionDefaultsApi.listMismatches).toHaveBeenCalledTimes(2));
    fireEvent.change(screen.getByTestId("mismatch-filter-until"), {
      target: { value: "2026-01-15" },
    });
    await waitFor(() => expect(permissionDefaultsApi.listMismatches).toHaveBeenCalledTimes(3));

    const query = vi.mocked(permissionDefaultsApi.listMismatches).mock.calls[2][0];
    const expected =
      new Date(2026, 0, 15, 23, 59, 59, 999).getTime() -
      new Date(2026, 0, 15, 0, 0, 0, 0).getTime();
    // TZ-independent: two UTC-midnight bounds collapse the window to zero,
    // the local day bounds span the whole day.
    expect(new Date(query?.until ?? 0).getTime() - new Date(query?.since ?? 0).getTime()).toBe(
      expected
    );
  });

  it("sends no date bounds when both inputs are empty", async () => {
    render(<MismatchReviewTable />);
    await waitFor(() => expect(permissionDefaultsApi.listMismatches).toHaveBeenCalledTimes(1));

    const query = vi.mocked(permissionDefaultsApi.listMismatches).mock.calls[0][0];
    expect(query?.since).toBeUndefined();
    expect(query?.until).toBeUndefined();
  });
});
