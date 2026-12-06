/**
 * Co-located tests for artifact-reference resolution (#2269).
 *
 * The chip displays `key + title + status`, the token stores only the UUID. The
 * resolver therefore bridges the two id spaces (Artifact id → domain-entity id
 * via `/traceability/resolve/`, then the typed detail endpoint that carries
 * `uid`) and must never throw: every failure mode degrades to a labelled
 * placeholder rather than a raw UUID or a crashed editor.
 */
import { describe, it, expect, vi, beforeEach } from "vitest";

const mockResolve = vi.fn();
const mockRequirementsGet = vi.fn();
const mockArchitectureGet = vi.fn();
const mockStakeholderNeedGet = vi.fn();
const mockTestcasesGet = vi.fn();
const mockAdrsGet = vi.fn();
const mockRisksGet = vi.fn();
const mockIssuesGet = vi.fn();

vi.mock("./traceability", () => ({
  traceabilityApi: { resolve: (...args: unknown[]) => mockResolve(...args) },
  // The module chunks by this constant; vitest raises on a missing export from
  // a mocked module, so it has to be declared here.
  RESOLVE_BATCH_LIMIT: 200,
}));
vi.mock("./requirements", () => ({
  requirementsApi: { get: (...args: unknown[]) => mockRequirementsGet(...args) },
}));
vi.mock("./architecture", () => ({
  architectureApi: { get: (...args: unknown[]) => mockArchitectureGet(...args) },
}));
vi.mock("./stakeholder-need", () => ({
  stakeholderNeedApi: { get: (...args: unknown[]) => mockStakeholderNeedGet(...args) },
}));
vi.mock("./testcases", () => ({
  testcasesApi: { get: (...args: unknown[]) => mockTestcasesGet(...args) },
}));
vi.mock("./adrs", () => ({
  adrsApi: { get: (...args: unknown[]) => mockAdrsGet(...args) },
}));
vi.mock("./risks", () => ({
  risksApi: { get: (...args: unknown[]) => mockRisksGet(...args) },
}));
vi.mock("./issues", () => ({
  issuesApi: { get: (...args: unknown[]) => mockIssuesGet(...args) },
}));

import { resolveArtifactReferences } from "./artifact-reference-resolve";

/** Artifact id — what the token carries and the resolve endpoint takes. */
const ARTIFACT_ID = "55fa608c-721f-4134-8143-5a319c2a41d1";
/** Entity id — what the typed detail endpoint takes. */
const ENTITY_ID = "5541df0a-1111-2222-3333-444444444444";

function resolvesTo(entityType: string, artifactId = ARTIFACT_ID) {
  mockResolve.mockResolvedValue([
    {
      artifact_id: artifactId,
      resolved: true,
      entity_type: entityType,
      entity_id: ENTITY_ID,
    },
  ]);
}

describe("resolveArtifactReferences (#2269)", () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it("resolves a requirement to key, title, state and workspace", async () => {
    resolvesTo("Requirement");
    mockRequirementsGet.mockResolvedValue({
      id: ENTITY_ID,
      uid: "REQ-L1-007",
      title: "Autopilot freigeben",
      status: "approved",
      workspace_id: "ws-1",
    });

    const result = await resolveArtifactReferences([ARTIFACT_ID]);

    expect(mockRequirementsGet).toHaveBeenCalledWith(ENTITY_ID);
    expect(result[ARTIFACT_ID]).toEqual({
      artifactId: ARTIFACT_ID,
      resolved: true,
      entityType: "Requirement",
      key: "REQ-L1-007",
      title: "Autopilot freigeben",
      status: "approved",
      workspaceId: "ws-1",
    });
  });

  it("fetches architecture elements through their own detail endpoint", async () => {
    resolvesTo("ArchitectureElement");
    mockArchitectureGet.mockResolvedValue({
      id: ENTITY_ID,
      uid: "ARCH-003",
      title: "Event Bus",
      status: "draft",
      workspace_id: "ws-2",
    });

    const result = await resolveArtifactReferences([ARTIFACT_ID]);

    expect(mockArchitectureGet).toHaveBeenCalledWith(ENTITY_ID);
    expect(result[ARTIFACT_ID].key).toBe("ARCH-003");
    expect(result[ARTIFACT_ID].workspaceId).toBe("ws-2");
  });

  it("marks an id the backend cannot resolve as unresolved", async () => {
    mockResolve.mockResolvedValue([
      {
        artifact_id: ARTIFACT_ID,
        resolved: false,
        entity_type: null,
        entity_id: null,
      },
    ]);

    const result = await resolveArtifactReferences([ARTIFACT_ID]);

    expect(result[ARTIFACT_ID]).toEqual({
      artifactId: ARTIFACT_ID,
      resolved: false,
      entityType: null,
      key: "",
      title: "",
      status: null,
      workspaceId: null,
    });
    expect(mockRequirementsGet).not.toHaveBeenCalled();
  });

  it("keeps the type when no detail fetcher exists, without inventing a key", async () => {
    resolvesTo("Goal");

    const result = await resolveArtifactReferences([ARTIFACT_ID]);

    expect(result[ARTIFACT_ID].resolved).toBe(true);
    expect(result[ARTIFACT_ID].entityType).toBe("Goal");
    expect(result[ARTIFACT_ID].key).toBe("");
  });

  it("survives a failing detail call instead of rejecting the render", async () => {
    resolvesTo("Requirement");
    mockRequirementsGet.mockRejectedValue(new Error("404"));

    const result = await resolveArtifactReferences([ARTIFACT_ID]);

    expect(result[ARTIFACT_ID].resolved).toBe(true);
    expect(result[ARTIFACT_ID].key).toBe("");
    expect(result[ARTIFACT_ID].title).toBe("");
  });

  it("degrades a failed resolve request to unresolved for every id", async () => {
    mockResolve.mockRejectedValue(new Error("network down"));

    const result = await resolveArtifactReferences([ARTIFACT_ID]);

    expect(result[ARTIFACT_ID].resolved).toBe(false);
  });

  it("resolves a detail type that has no uid yet to an empty key", async () => {
    resolvesTo("TestCase");
    mockTestcasesGet.mockResolvedValue({
      id: ENTITY_ID,
      title: "Login test",
      status: "draft",
      workspace_id: "ws-1",
    });

    const result = await resolveArtifactReferences([ARTIFACT_ID]);

    expect(result[ARTIFACT_ID].key).toBe("");
    expect(result[ARTIFACT_ID].title).toBe("Login test");
  });

  it("de-duplicates ids and makes no request for an empty input", async () => {
    resolvesTo("Requirement");
    mockRequirementsGet.mockResolvedValue({
      id: ENTITY_ID,
      uid: "REQ-L1-007",
      title: "Autopilot freigeben",
      status: "approved",
      workspace_id: "ws-1",
    });

    await resolveArtifactReferences([ARTIFACT_ID, ARTIFACT_ID.toUpperCase()]);
    expect(mockResolve).toHaveBeenCalledWith([ARTIFACT_ID, ARTIFACT_ID.toUpperCase()]);

    vi.clearAllMocks();
    expect(await resolveArtifactReferences([])).toEqual({});
    expect(mockResolve).not.toHaveBeenCalled();
  });
});
