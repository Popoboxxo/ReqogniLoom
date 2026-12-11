/**
 * Co-located tests for artifactRefs (resolveArtifactRef / resolveArtifactRefs).
 *
 * req_id: REQ-L2-RF-006 (Traceability-Anzeige), REQ-L1-003 (Traceability-Engine)
 *
 * #414 — the two id spaces. A TraceLink endpoint id is an **Artifact** id;
 * `/api/v1/requirements/<id>/` and the `/requirements/<id>` SPA route take the
 * **domain-entity** id. These are different UUIDs for the same object, so
 * passing the Artifact id to either produced a 404 on an artifact that exists.
 * The tests below pin that the route is built from the *entity* id returned by
 * `GET /api/v1/traceability/resolve/`, and that the Artifact id is never used
 * as an entity id.
 *
 * #2344 — the resolve answer carries the display label (`title`/`uid`), so
 * resolving a trace target must cost exactly ONE request for the whole set and
 * no per-artifact detail call. The detail-fetch mocks below stay in place as a
 * regression guard: if a title fetch is ever reintroduced here, the
 * "no detail request" assertions fail instead of silently restoring the N+1.
 *
 * UI-05: a lookup failure or an unmapped artifact_type must not fake a
 * Requirement route. The fallback contract stays: route is the empty string
 * ("not resolvable"), never a guessed `/requirements/{id}` path.
 */

import { describe, it, expect, vi, beforeEach } from "vitest";
import { resolveArtifactRef, resolveArtifactRefs } from "./artifactRefs";

const mockResolve = vi.fn();
const mockRequirementsGet = vi.fn();
const mockArchitectureGet = vi.fn();
const mockTestcasesGet = vi.fn();
const mockAdrsGet = vi.fn();

vi.mock("./traceability", () => ({
  traceabilityApi: { resolve: (...a: unknown[]) => mockResolve(...a) },
  // artifactRefs chunks its batches by this constant; vitest raises on a
  // missing export from a mocked module, so it has to be declared here.
  RESOLVE_BATCH_LIMIT: 200,
}));
vi.mock("./requirements", () => ({
  requirementsApi: { get: (...a: unknown[]) => mockRequirementsGet(...a) },
}));
vi.mock("./architecture", () => ({
  architectureApi: { get: (...a: unknown[]) => mockArchitectureGet(...a) },
}));
vi.mock("./testcases", () => ({
  testcasesApi: { get: (...a: unknown[]) => mockTestcasesGet(...a) },
}));
vi.mock("./adrs", () => ({
  adrsApi: { get: (...a: unknown[]) => mockAdrsGet(...a) },
}));

/** Artifact id — what a TraceLink endpoint carries. */
const ARTIFACT_ID = "55fa608c-721f-4134-8143-5a319c2a41d1";
/** Entity id — what the detail endpoint and the editor route expect. */
const ENTITY_ID = "5541df0a-1111-2222-3333-444444444444";

function resolvesTo(entityType: string, entityId = ENTITY_ID, title = `${entityType} title`) {
  mockResolve.mockResolvedValue([
    {
      artifact_id: ARTIFACT_ID,
      resolved: true,
      entity_type: entityType,
      entity_id: entityId,
      title,
      uid: null,
    },
  ]);
}

describe("resolveArtifactRef", () => {
  beforeEach(() => vi.clearAllMocks());

  it("[#414] routes a Requirement to its entity id, not its artifact id", async () => {
    resolvesTo("Requirement", ENTITY_ID, "REQ Title");

    const ref = await resolveArtifactRef(ARTIFACT_ID);

    expect(ref).toEqual({ title: "REQ Title", route: `/requirements/${ENTITY_ID}` });
    // The regression: the artifact id must never appear in the route.
    expect(ref.route).not.toBe(`/requirements/${ARTIFACT_ID}`);
    expect(ref.route).not.toContain(ARTIFACT_ID);
  });

  it("[#2344] takes the label from the resolve answer without a detail request", async () => {
    resolvesTo("Requirement", ENTITY_ID, "REQ Title");

    await resolveArtifactRef(ARTIFACT_ID);

    expect(mockRequirementsGet).not.toHaveBeenCalled();
    expect(mockArchitectureGet).not.toHaveBeenCalled();
    expect(mockTestcasesGet).not.toHaveBeenCalled();
    expect(mockAdrsGet).not.toHaveBeenCalled();
  });

  it("[#414] routes an ArchitectureElement to its entity id", async () => {
    resolvesTo("ArchitectureElement", ENTITY_ID, "Arch Title");

    const ref = await resolveArtifactRef(ARTIFACT_ID);

    expect(ref).toEqual({ title: "Arch Title", route: `/architecture/${ENTITY_ID}` });
    expect(mockArchitectureGet).not.toHaveBeenCalled();
  });

  it("[#414] resolves through the id-space bridge with the artifact id", async () => {
    resolvesTo("TestCase");

    await resolveArtifactRef(ARTIFACT_ID);

    expect(mockResolve).toHaveBeenCalledWith([ARTIFACT_ID]);
    expect(mockTestcasesGet).not.toHaveBeenCalled();
  });

  it("uses the uid when the resolve answer has no title", async () => {
    mockResolve.mockResolvedValue([
      {
        artifact_id: ARTIFACT_ID,
        resolved: true,
        entity_type: "Risk",
        entity_id: ENTITY_ID,
        title: "",
        uid: "RISK-007",
      },
    ]);

    const ref = await resolveArtifactRef(ARTIFACT_ID);

    expect(ref).toEqual({ title: "RISK-007", route: `/risks/${ENTITY_ID}` });
  });

  it("keeps a type with no label navigable under a short-id title", async () => {
    resolvesTo("Risk", ENTITY_ID, "");

    const ref = await resolveArtifactRef(ARTIFACT_ID);

    expect(ref.route).toBe(`/risks/${ENTITY_ID}`);
    expect(ref.title).toContain(ARTIFACT_ID.slice(0, 8));
  });

  it("[UI-05] does not fake a Requirement route for an unknown entity type", async () => {
    resolvesTo("SomeFutureType");

    const ref = await resolveArtifactRef(ARTIFACT_ID);

    expect(ref.route).toBe("");
    expect(ref.route).not.toBe(`/requirements/${ARTIFACT_ID}`);
  });

  it("[UI-05] does not fake a route when the id does not resolve", async () => {
    mockResolve.mockResolvedValue([
      { artifact_id: ARTIFACT_ID, resolved: false, entity_type: null, entity_id: null },
    ]);

    const ref = await resolveArtifactRef(ARTIFACT_ID);

    expect(ref.route).toBe("");
    expect(ref.title).toContain(ARTIFACT_ID.slice(0, 8));
  });

  it("[UI-05] does not fake a route when the resolve call rejects", async () => {
    mockResolve.mockRejectedValue(new Error("network error"));

    const ref = await resolveArtifactRef(ARTIFACT_ID);

    expect(ref.route).toBe("");
    expect(ref.route).not.toBe(`/requirements/${ARTIFACT_ID}`);
  });
});

describe("resolveArtifactRefs (batch)", () => {
  beforeEach(() => vi.clearAllMocks());

  it("[#414] resolves the whole set in one request, not one per id", async () => {
    const second = "66fa608c-721f-4134-8143-5a319c2a41d2";
    mockResolve.mockResolvedValue([
      {
        artifact_id: ARTIFACT_ID,
        resolved: true,
        entity_type: "Requirement",
        entity_id: ENTITY_ID,
        title: "R",
      },
      {
        artifact_id: second,
        resolved: true,
        entity_type: "TestCase",
        entity_id: "77000000-0000-0000-0000-000000000001",
        title: "T",
      },
    ]);

    const refs = await resolveArtifactRefs([ARTIFACT_ID, second]);

    expect(mockResolve).toHaveBeenCalledTimes(1);
    expect(refs[ARTIFACT_ID].route).toBe(`/requirements/${ENTITY_ID}`);
    expect(refs[second].route).toBe("/testcases/77000000-0000-0000-0000-000000000001");
    // #2344: two linked artifacts, zero detail requests.
    expect(mockRequirementsGet).not.toHaveBeenCalled();
    expect(mockTestcasesGet).not.toHaveBeenCalled();
  });

  it("returns a non-navigable entry for every id the backend omits", async () => {
    mockResolve.mockResolvedValue([]);

    const refs = await resolveArtifactRefs([ARTIFACT_ID]);

    expect(refs[ARTIFACT_ID]).toEqual({
      title: `(${ARTIFACT_ID.slice(0, 8)}…)`,
      route: "",
    });
  });

  it("makes no request for an empty id set", async () => {
    const refs = await resolveArtifactRefs([]);

    expect(refs).toEqual({});
    expect(mockResolve).not.toHaveBeenCalled();
  });

  it("de-duplicates repeated ids into a single request entry", async () => {
    resolvesTo("Requirement");

    await resolveArtifactRefs([ARTIFACT_ID, ARTIFACT_ID, ARTIFACT_ID]);

    expect(mockResolve).toHaveBeenCalledWith([ARTIFACT_ID]);
  });
});
