/**
 * CSV / ReqIF import result panels announce that reaction rules were not
 * executed and offer a recompute (SPEC-reaction-rules AC-17).
 */

import { cleanup, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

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

vi.mock("../context/WorkspaceContext", () => ({
  useWorkspace: () => ({
    activeWorkspace: { id: "ws-001", name: "Test Workspace" },
  }),
  useOptionalWorkspace: () => ({
    activeWorkspace: { id: "ws-001", name: "Test Workspace" },
  }),
}));

vi.mock("../api/import", () => ({
  importApi: {
    importCsv: vi.fn(),
    importReqif: vi.fn(),
  },
}));

vi.mock("../api/export", () => ({
  exportApi: {
    downloadCsv: vi.fn(),
    downloadReqif: vi.fn(),
  },
}));

const { hasRoleMock } = vi.hoisted(() => ({ hasRoleMock: vi.fn() }));
vi.mock("../hooks/useHasRole", () => ({ useHasRole: () => hasRoleMock }));

vi.mock("../api/reaction-rules", () => ({
  reactionRulesApi: { recompute: vi.fn() },
}));

import { importApi, type ImportResult, type ReqifImportResult } from "../api/import";
import { reactionRulesApi } from "../api/reaction-rules";
import { CsvImport } from "../components/CsvImport/CsvImport";

const csvResult: ImportResult = {
  success: true,
  imported_count: 1,
  skipped_count: 0,
  status: "ok",
  errors: [],
  warnings: [],
  skipped: [],
};

const emptyReport = { created: 0, updated: 0, skipped: 0, failed: 0, errors: [], items: [] };
const reqifResult: ReqifImportResult = {
  success: true,
  dry_run: false,
  counts: { succeeded: 1, skipped: 0, failed: 0, total: 1 },
  needs: emptyReport,
  requirements: { ...emptyReport, created: 1 },
  relations: emptyReport,
  warnings: [],
};

const csvFile = (): File => new File(["title\nA\n"], "requirements.csv", { type: "text/csv" });
const reqifFile = (): File =>
  new File(["<REQ-IF/>"], "exchange.reqif", { type: "application/xml" });

describe("import result reaction-rule notice", () => {
  beforeEach(() => {
    hasRoleMock.mockReset();
    hasRoleMock.mockReturnValue(true);
    vi.mocked(importApi.importCsv).mockReset();
    vi.mocked(importApi.importReqif).mockReset();
    vi.mocked(reactionRulesApi.recompute).mockReset();
    vi.mocked(reactionRulesApi.recompute).mockResolvedValue({
      id: "job-7",
      status: "queued",
    } as Awaited<ReturnType<typeof reactionRulesApi.recompute>>);
  });

  afterEach(() => {
    cleanup();
  });

  it("offers a recompute for the selected CSV entity type", async () => {
    vi.mocked(importApi.importCsv).mockResolvedValue(csvResult);
    render(<CsvImport />);

    await userEvent.click(screen.getByTestId("entity-type-TestCase"));
    await userEvent.upload(screen.getByTestId("csv-file-input"), csvFile());
    await userEvent.click(screen.getByTestId("csv-import-btn"));

    const notice = await screen.findByTestId("csv-reaction-notice");
    expect(notice).toHaveTextContent("Regeln nicht ausgeführt");
    await userEvent.click(screen.getByTestId("csv-reaction-recompute"));
    expect(reactionRulesApi.recompute).toHaveBeenCalledWith({
      workspace_id: "ws-001",
      item_type: "TestCase",
    });
    await waitFor(() => expect(screen.getByTestId("csv-reaction-job")).toHaveTextContent("job-7"));
  });

  it("offers a recompute for the ReqIF result", async () => {
    vi.mocked(importApi.importReqif).mockResolvedValue(reqifResult);
    render(<CsvImport />);

    await userEvent.upload(screen.getByTestId("reqif-file-input"), reqifFile());
    await userEvent.click(screen.getByTestId("reqif-import-btn"));

    const notice = await screen.findByTestId("reqif-reaction-notice");
    expect(notice).toHaveTextContent("Regeln nicht ausgeführt");
    await userEvent.click(screen.getByTestId("reqif-reaction-recompute"));
    expect(reactionRulesApi.recompute).toHaveBeenCalledWith({
      workspace_id: "ws-001",
      item_type: "Requirement",
    });
  });

  it("shows the notice without the recompute action to non-admins", async () => {
    hasRoleMock.mockReturnValue(false);
    vi.mocked(importApi.importCsv).mockResolvedValue(csvResult);
    render(<CsvImport />);

    await userEvent.upload(screen.getByTestId("csv-file-input"), csvFile());
    await userEvent.click(screen.getByTestId("csv-import-btn"));

    expect(await screen.findByTestId("csv-reaction-notice")).toHaveTextContent(
      "Regeln nicht ausgeführt"
    );
    expect(screen.queryByTestId("csv-reaction-recompute")).not.toBeInTheDocument();
  });
});
