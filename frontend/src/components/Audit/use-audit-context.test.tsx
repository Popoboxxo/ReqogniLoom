/**
 * use-audit-context — workspace-switch hygiene (M-551, M-552).
 *
 * Both reads outlive a single workspace: the artifact list feeds the
 * document-scope picker and the suppression list its own panel. When the
 * active workspace changes, the previous workspace's data must disappear
 * immediately, and a slow response for the old workspace must never write
 * into the new one.
 */

import { act, renderHook, waitFor } from "@testing-library/react";
import { describe, it, expect, vi, beforeEach } from "vitest";
import type { TFunction } from "i18next";

import { useAuditWaivers, useScopeArtifacts } from "./use-audit-context";
import { artifactsApi } from "../../api/artifacts";
import { auditApi } from "../../api/audit";
import type { SuppressionView, WaiverListResponse } from "../../api/audit";
import type { Artifact, PaginatedResponse } from "../../types";

vi.mock("../../api/artifacts");
vi.mock("../../api/audit");

const t = ((key: string, fallback?: string) => fallback ?? key) as unknown as TFunction;

function artifact(id: string, workspaceId: string): Artifact {
  return {
    id,
    workspace_id: workspaceId,
    artifact_type: "Requirement",
    parent_id: null,
    version: 1,
    created_at: "",
    updated_at: "",
  } as Artifact;
}

function artifactPage(entries: Artifact[]): PaginatedResponse<Artifact> {
  return { count: entries.length, next: null, previous: null, results: entries };
}

function waiver(id: string): SuppressionView {
  return {
    waiver_id: id,
    finding_key: `TRACE-P1\u001f${id}`,
    identity_key: `TRACE-P1\u001f${id}\u001fproject`,
    rule_id: "TRACE-P1",
    artifact_ids: [],
    scope: "project",
    scope_artifact_id: "",
    reason: "Accepted.",
    granted_by: "user-1",
    created_at: "",
    expires_at: null,
    state: "active",
  };
}

function waiverList(entries: SuppressionView[]): WaiverListResponse {
  return { waivers: entries, counts: { active: entries.length, expired: 0 } };
}

describe("useScopeArtifacts", () => {
  beforeEach(() => vi.clearAllMocks());

  it("drops the previous workspace's artifacts as soon as the workspace changes (M-552)", async () => {
    let resolveSecond: (value: PaginatedResponse<Artifact>) => void = () => {};
    const secondPage = new Promise<PaginatedResponse<Artifact>>((resolve) => {
      resolveSecond = resolve;
    });
    vi.mocked(artifactsApi.list)
      .mockResolvedValueOnce(artifactPage([artifact("a1", "ws-a")]))
      .mockImplementationOnce(() => secondPage);

    const { result, rerender } = renderHook(
      (props: { workspaceId: string }) => useScopeArtifacts(props.workspaceId),
      { initialProps: { workspaceId: "ws-a" } }
    );
    await waitFor(() => expect(result.current.map((entry) => entry.id)).toEqual(["a1"]));

    rerender({ workspaceId: "ws-b" });

    // Before ws-b's response lands: ws-a's entry must neither be offered by
    // the picker nor auto-selected as the document root.
    expect(result.current).toEqual([]);

    await act(async () => {
      resolveSecond(artifactPage([artifact("b1", "ws-b")]));
    });
    expect(result.current.map((entry) => entry.id)).toEqual(["b1"]);
  });

  it("clears the list when the workspace goes away (M-552)", async () => {
    vi.mocked(artifactsApi.list).mockResolvedValueOnce(artifactPage([artifact("a1", "ws-a")]));

    const { result, rerender } = renderHook(
      (props: { workspaceId: string | undefined }) => useScopeArtifacts(props.workspaceId),
      { initialProps: { workspaceId: "ws-a" as string | undefined } }
    );
    await waitFor(() => expect(result.current).toHaveLength(1));

    rerender({ workspaceId: undefined });
    expect(result.current).toEqual([]);
  });
});

describe("useAuditWaivers", () => {
  beforeEach(() => vi.clearAllMocks());

  it("discards a waiver list that arrives after the workspace changed (M-551)", async () => {
    let resolveFirst: (value: WaiverListResponse) => void = () => {};
    const firstList = new Promise<WaiverListResponse>((resolve) => {
      resolveFirst = resolve;
    });
    vi.mocked(auditApi.waivers)
      .mockImplementationOnce(() => firstList)
      .mockResolvedValueOnce(waiverList([waiver("w-b")]));

    const { result, rerender } = renderHook(
      (props: { workspaceId: string }) => useAuditWaivers(props.workspaceId, t),
      { initialProps: { workspaceId: "ws-a" } }
    );

    rerender({ workspaceId: "ws-b" });

    // The switch clears the previous workspace's list at once.
    expect(result.current.waivers).toEqual([]);
    await waitFor(() => expect(result.current.waivers.map((w) => w.waiver_id)).toEqual(["w-b"]));

    // The ws-a response lands afterwards and must be discarded.
    await act(async () => {
      resolveFirst(waiverList([waiver("w-a")]));
      await Promise.resolve();
      await Promise.resolve();
    });

    expect(result.current.waivers.map((w) => w.waiver_id)).toEqual(["w-b"]);
  });

  it("clears the suppression list when the workspace goes away (M-551)", async () => {
    vi.mocked(auditApi.waivers).mockResolvedValueOnce(waiverList([waiver("w-a")]));

    const { result, rerender } = renderHook(
      (props: { workspaceId: string | undefined }) => useAuditWaivers(props.workspaceId, t),
      { initialProps: { workspaceId: "ws-a" as string | undefined } }
    );
    await waitFor(() => expect(result.current.waivers).toHaveLength(1));

    rerender({ workspaceId: undefined });

    expect(result.current.waivers).toEqual([]);
    expect(result.current.waiversError).toBeNull();
  });
});
