/**
 * R5/R6 -- async completions of `useDocumentDrafts` must never overwrite a
 * newer edit (iOS issue #2518 finding H-168).
 *
 * A save or reload settles asynchronously. If the user edits the same field
 * while the request is still in flight, the older request's completion must
 * not restore the value it carried -- otherwise typing during a slow network
 * round trip silently loses the newest keystrokes.
 */

import { describe, it, expect, vi, beforeEach } from "vitest";
import { act, renderHook } from "@testing-library/react";

import { useDocumentDrafts } from "./useDocumentDrafts";
import { documentsApi } from "../../api/documents";
import type { Document, DocumentReading } from "../../types";

vi.mock("../../api/documents", () => ({
  documentsApi: { updateField: vi.fn() },
}));
vi.mock("../../api/artifacts", () => ({
  artifactsApi: { bulkUpdate: vi.fn() },
  extractBulkErrors: vi.fn(() => []),
}));

function makeReading(overrides: Partial<DocumentReading> = {}): DocumentReading {
  return {
    id: "doc-1",
    artifact_id: "art-1",
    uid: "DOC-001",
    title: "Architecture guide",
    kind: "Guide",
    description: "",
    body: "",
    doc_date: null,
    version: 4,
    status: "Entwurf",
    frozen_at: null,
    frozen_fields: [],
    editable_fields: ["title"],
    fields: [{ name: "title", value: "Original", editable: true, locked: null }],
    capabilities: { can_write: true, read_only_reason: null },
    chapters: [],
    projection: { projection_mode: "none", source_path: "", projected_sha256: "" },
    ...overrides,
  };
}

function makeDocument(overrides: Partial<Document> = {}): Document {
  return {
    id: "doc-1",
    workspace_id: "ws-1",
    artifact_id: "art-1",
    uid: "DOC-001",
    title: "Architecture guide",
    kind: "Guide",
    description: "",
    body: "",
    doc_date: null,
    frozen_at: null,
    frozen_fields: [],
    status: "Entwurf",
    version: 5,
    created_at: "2026-01-01T00:00:00Z",
    updated_at: "2026-01-01T00:00:00Z",
    ...overrides,
  };
}

/** A promise whose settlement the test controls. */
function deferred<T>(): {
  promise: Promise<T>;
  resolve: (value: T) => void;
  reject: (reason?: unknown) => void;
} {
  let resolve!: (value: T) => void;
  let reject!: (reason?: unknown) => void;
  const promise = new Promise<T>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

describe("useDocumentDrafts async completion guards", () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it("keeps a newer edit when an in-flight save succeeds", async () => {
    const serverWrite = deferred<Document>();
    vi.mocked(documentsApi.updateField).mockReturnValue(serverWrite.promise);

    const { result } = renderHook(() => useDocumentDrafts(makeReading()));

    act(() => result.current.setDraft("title", "First edit"));
    let save!: Promise<void>;
    act(() => {
      save = result.current.saveField("title");
    });

    // The user keeps typing while the request is in flight.
    act(() => result.current.setDraft("title", "Second edit"));

    await act(async () => {
      serverWrite.resolve(makeDocument({ version: 5 }));
      await save;
    });

    expect(result.current.draftFor("title")).toMatchObject({
      value: "Second edit",
      status: "dirty",
    });
    // The revision still advances -- the next save must not replay a stale
    // If-Match precondition and lose a race it could have won.
    expect(result.current.version).toBe(5);
  });

  it("keeps a newer edit when an in-flight save fails", async () => {
    const serverWrite = deferred<Document>();
    vi.mocked(documentsApi.updateField).mockReturnValue(serverWrite.promise);

    const { result } = renderHook(() => useDocumentDrafts(makeReading()));

    act(() => result.current.setDraft("title", "First edit"));
    let save!: Promise<void>;
    act(() => {
      save = result.current.saveField("title");
    });
    act(() => result.current.setDraft("title", "Second edit"));

    await act(async () => {
      serverWrite.reject(new Error("boom"));
      await save;
    });

    // The server message described the value that was sent, not the one the
    // input holds now: the newer edit stays dirty instead of being reverted
    // to the older value and flagged as failed.
    expect(result.current.draftFor("title")).toMatchObject({
      value: "Second edit",
      status: "dirty",
    });
  });

  it("keeps a newer edit when an in-flight reload succeeds", async () => {
    const reload = deferred<boolean>();

    const { result } = renderHook(() => useDocumentDrafts(makeReading()));

    act(() => result.current.setDraft("title", "Conflicted edit"));
    let pending!: Promise<void>;
    act(() => {
      pending = result.current.reloadField("title", () => reload.promise);
    });
    expect(result.current.draftFor("title")).toMatchObject({ status: "reloading" });

    // Edited again while the refetch runs.
    act(() => result.current.setDraft("title", "Newer edit"));

    await act(async () => {
      reload.resolve(true);
      await pending;
    });

    // The fresh server state is older than the edit typed meanwhile: the
    // draft must survive the reload instead of being dropped.
    expect(result.current.draftFor("title")).toMatchObject({
      value: "Newer edit",
      status: "dirty",
    });
  });
});
