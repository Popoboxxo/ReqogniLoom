// REQ-L0-012 — REST API Completeness: full CRUD for all core entities
// Pure API tests — no browser required
import { test, expect } from '../helpers/test-base';
import { getAuthToken, setWorkspacePreset, createIsolatedWorkspace, SEEDED_WORKSPACE_ID } from '../helpers/auth';
// #2169: unchecked writes are silent losses — Playwright does not throw on a
// non-2xx `APIResponse`; see e2e/helpers/write-response.mjs.
import { assertWriteOk } from '../helpers/write-response.mjs';

const BACKEND_URL = process.env.BACKEND_URL || 'http://localhost:8001';

test.describe('[REQ-L0-012] REST API Completeness', () => {
  // The REQ-L0-002 preset switcher test mutates the seeded workspace's preset
  // (extended → minimal → extended) and its cleanup is not reliable across
  // test isolation. Baseline endpoints are preset-gated and return 404 in the
  // minimal preset (presets/registry.py: minimal.features.baselines = False),
  // so GET /api/v1/baselines/ only returns 200 when baselines are enabled.
  // Pin the preset to extended so this suite has a deterministic starting
  // state regardless of file order (see helpers/auth.ts setWorkspacePreset).
  test.beforeEach(async () => {
    await setWorkspacePreset('extended');
  });
  // -------------------------------------------------------------------------
  // Requirements CRUD
  // -------------------------------------------------------------------------
  test('[REQ-L0-012] GET /api/v1/requirements/ returns paginated list', async ({ request }) => {
    const token = await getAuthToken();
    const response = await request.get(`${BACKEND_URL}/api/v1/requirements/`, {
      headers: { Authorization: `Bearer ${token}` },
      params: { workspace_id: SEEDED_WORKSPACE_ID },
    });
    expect(response.status()).toBe(200);
    const body = await response.json();
    const items = Array.isArray(body) ? body : body.results ?? [];
    expect(Array.isArray(items)).toBeTruthy();
  });

  test('[REQ-L0-012] POST /api/v1/requirements/ creates a requirement', async ({ request }) => {
    const token = await getAuthToken();
    const response = await request.post(`${BACKEND_URL}/api/v1/requirements/`, {
      headers: { Authorization: `Bearer ${token}` },
      data: {
        workspace_id: SEEDED_WORKSPACE_ID,
        title: 'API Completeness E2E — Requirement',
        description: 'Created by api-completeness.spec.ts Playwright test',
        category: 'Functional',
      },
    });
    expect(response.status()).toBe(201);
    const body = await response.json();
    expect(body.id).toBeDefined();
    expect(body.title).toBe('API Completeness E2E — Requirement');

    // Cleanup (extended preset requires change_reason on delete too, #604)
    const cleanupResp = await request.delete(`${BACKEND_URL}/api/v1/requirements/${body.id}/`, {
      headers: { Authorization: `Bearer ${token}` },
      data: { change_reason: 'e2e cleanup' },
    });
    await assertWriteOk(cleanupResp, 'DELETE', 'requirement cleanup');
  });

  test('[REQ-L0-012] PATCH /api/v1/requirements/{id}/ updates title', async ({ request }) => {
    const token = await getAuthToken();
    const headers = { Authorization: `Bearer ${token}` };

    const createResp = await request.post(`${BACKEND_URL}/api/v1/requirements/`, {
      headers,
      data: {
        workspace_id: SEEDED_WORKSPACE_ID,
        title: 'PATCH Target Requirement',
        category: 'Functional',
      },
    });
    expect(createResp.ok()).toBeTruthy();
    const created = await createResp.json();

    // Try PATCH first; fall back to PUT if PATCH is not supported (405)
    // change_reason is required in extended preset (REQ-L0-011 / KONZEPT.md §7.3)
    let patchResp = await request.patch(`${BACKEND_URL}/api/v1/requirements/${created.id}/`, {
      headers,
      data: { title: 'PATCH Updated Requirement', change_reason: 'API completeness test update' },
    });

    if (!patchResp.ok()) {
      // Backend may require PUT with full payload
      patchResp = await request.put(`${BACKEND_URL}/api/v1/requirements/${created.id}/`, {
        headers,
        data: {
          workspace_id: SEEDED_WORKSPACE_ID,
          title: 'PATCH Updated Requirement',
          category: 'Functional',
        },
      });
    }

    // If neither PATCH nor PUT succeeded, the backend does not support update — document it
    if (!patchResp.ok()) {
      const status = patchResp.status();
      const body = await patchResp.text();
      // Fail with informative message so developer can implement PATCH/PUT
      throw new Error(
        `[REQ-L0-012] Backend does not support PATCH or PUT on requirements (status ${status}): ${body.slice(0, 300)}`
      );
    }

    const updated = await patchResp.json();
    expect(updated.title).toBe('PATCH Updated Requirement');

    // Cleanup (extended preset requires change_reason on delete too, #604)
    const cleanupResp = await request.delete(`${BACKEND_URL}/api/v1/requirements/${created.id}/`, {
      headers,
      data: { change_reason: 'e2e cleanup' },
    });
    await assertWriteOk(cleanupResp, 'DELETE', 'requirement cleanup');
  });

  test('[REQ-L0-012] DELETE /api/v1/requirements/{id}/ soft-deletes requirement', async ({ request }) => {
    // GH-443: DELETE is a soft-delete for every workflow-backed entity. This
    // test used to assert 404/403 on the follow-up GET, which described the
    // *symptom* of RequirementService hiding outdated rows, not the contract:
    // the row was never actually removed. The requirement now stays
    // retrievable with status="outdated" and disappears from the default list.
    const token = await getAuthToken();
    const headers = { Authorization: `Bearer ${token}` };

    const createResp = await request.post(`${BACKEND_URL}/api/v1/requirements/`, {
      headers,
      data: {
        workspace_id: SEEDED_WORKSPACE_ID,
        title: 'DELETE Target Requirement',
        category: 'Functional',
      },
    });
    expect(createResp.ok()).toBeTruthy();
    const created = await createResp.json();

    // #604: SEEDED_WORKSPACE_ID runs an Extended preset (mandatory
    // change_reason) -- delete now enforces that policy the same way
    // update already does, so the request needs a reason.
    const deleteResp = await request.delete(`${BACKEND_URL}/api/v1/requirements/${created.id}/`, {
      headers,
      data: { change_reason: 'e2e cleanup' },
    });
    expect([200, 204]).toContain(deleteResp.status());

    // Still retrievable, and it says so: status === "outdated".
    const getResp = await request.get(`${BACKEND_URL}/api/v1/requirements/${created.id}/`, {
      headers,
    });
    expect(getResp.status()).toBe(200);
    expect((await getResp.json()).status).toBe('outdated');

    // ...but gone from the default list.
    const listResp = await request.get(
      `${BACKEND_URL}/api/v1/requirements/?workspace_id=${SEEDED_WORKSPACE_ID}&page_size=100`,
      { headers },
    );
    expect(listResp.status()).toBe(200);
    const listed = (await listResp.json()).results as Array<{ id: string }>;
    expect(listed.some((r) => r.id === created.id)).toBe(false);
  });

  // -------------------------------------------------------------------------
  // Architecture CRUD
  // -------------------------------------------------------------------------
  test('[REQ-L0-012] GET /api/v1/architecture/ returns paginated list', async ({ request }) => {
    const token = await getAuthToken();
    const response = await request.get(`${BACKEND_URL}/api/v1/architecture/`, {
      headers: { Authorization: `Bearer ${token}` },
      params: { workspace_id: SEEDED_WORKSPACE_ID },
    });
    expect(response.status()).toBe(200);
    const body = await response.json();
    const items = Array.isArray(body) ? body : body.results ?? [];
    expect(Array.isArray(items)).toBeTruthy();
  });

  test('[REQ-L0-012] POST /api/v1/architecture/ creates an element', async ({ request }) => {
    const token = await getAuthToken();
    const headers = { Authorization: `Bearer ${token}` };
    // [I5] A workspace tree may have exactly one root ArchitectureElement.
    // seed_demo now pre-seeds a root for SEEDED_WORKSPACE_ID, so a plain
    // (no parent_id) create against it always 400s here. Use a fresh,
    // element-free workspace instead, matching the pattern already used by
    // architecture.spec.ts / architecture-editor.spec.ts.
    const workspaceId = await createIsolatedWorkspace(token);

    const response = await request.post(`${BACKEND_URL}/api/v1/architecture/`, {
      headers,
      data: {
        workspace_id: workspaceId,
        title: 'API Completeness E2E — Architecture Element',
        element_type: 'component',
      },
    });
    expect(response.status()).toBe(201);
    const body = await response.json();
    expect(body.id).toBeDefined();
    expect(body.title).toBe('API Completeness E2E — Architecture Element');

    // Cleanup
    await assertWriteOk(
      await request.delete(`${BACKEND_URL}/api/v1/architecture/${body.id}/`, { headers }),
      'DELETE',
      'architecture cleanup'
    );
  });

  test('[REQ-L0-012] DELETE /api/v1/architecture/{id}/ soft-deletes element', async ({ request }) => {
    // GH-443 / G1.5 (#1484): DELETE is a soft-delete for ArchitectureElement
    // too. This test used to assert 404/403 on the follow-up GET, which
    // described the pre-Phase-4 outlier where the element had no status mirror
    // and a 200 could not carry the "outdated" marker. Since G1.5/#1381 the
    // wire status is projected from Artifact.lifecycle_status, so the element
    // stays retrievable with status="outdated" and disappears from the default
    // list instead of answering 404.
    const token = await getAuthToken();
    const headers = { Authorization: `Bearer ${token}` };
    // [I5] see the POST test above — needs its own root-free workspace.
    const workspaceId = await createIsolatedWorkspace(token);

    const createResp = await request.post(`${BACKEND_URL}/api/v1/architecture/`, {
      headers,
      data: {
        workspace_id: workspaceId,
        title: 'DELETE Target Arch Element',
        element_type: 'module',
      },
    });
    expect(createResp.ok()).toBeTruthy();
    const created = await createResp.json();

    const deleteResp = await request.delete(`${BACKEND_URL}/api/v1/architecture/${created.id}/`, {
      headers,
    });
    expect(deleteResp.status()).toBe(204);

    // Still retrievable, and it says so: status === "outdated".
    const getResp = await request.get(`${BACKEND_URL}/api/v1/architecture/${created.id}/`, {
      headers,
    });
    expect(getResp.status()).toBe(200);
    expect((await getResp.json()).status).toBe('outdated');
  });

  // -------------------------------------------------------------------------
  // TraceLinks CRUD
  // -------------------------------------------------------------------------
  test('[REQ-L0-012] GET /api/v1/tracelinks/ returns list', async ({ request }) => {
    const token = await getAuthToken();
    const response = await request.get(`${BACKEND_URL}/api/v1/tracelinks/`, {
      headers: { Authorization: `Bearer ${token}` },
      params: { workspace_id: SEEDED_WORKSPACE_ID },
    });
    expect(response.status()).toBe(200);
    const body = await response.json();
    const items = Array.isArray(body) ? body : body.results ?? [];
    expect(Array.isArray(items)).toBeTruthy();
  });

  test('[REQ-L0-012] POST /api/v1/tracelinks/ creates a tracelink and DELETE removes it', async ({ request }) => {
    const token = await getAuthToken();
    const headers = { Authorization: `Bearer ${token}` };

    // Create two requirements to link
    const req1Resp = await request.post(`${BACKEND_URL}/api/v1/requirements/`, {
      headers,
      data: {
        workspace_id: SEEDED_WORKSPACE_ID,
        title: 'TraceLink Source Req E2E',
        category: 'Functional',
      },
    });
    expect(req1Resp.ok()).toBeTruthy();
    const req1 = await req1Resp.json();

    const req2Resp = await request.post(`${BACKEND_URL}/api/v1/requirements/`, {
      headers,
      data: {
        workspace_id: SEEDED_WORKSPACE_ID,
        title: 'TraceLink Target Req E2E',
        category: 'Functional',
      },
    });
    expect(req2Resp.ok()).toBeTruthy();
    const req2 = await req2Resp.json();

    // Create the TraceLink.
    // `TraceLinkSerializer` declares only {source_id, target_id, link_type,
    // rationale} plus read-only fields — there is NO `workspace_id` field, and
    // `UnknownFieldRejectionMixin` (#851) rejects undeclared keys with 400
    // "workspace_id: Unknown field." The workspace is derived from the source
    // artifact's own row (`validate_link_pair(source.workspace_id, ...)`), never
    // from the request body. Mirrors testcases.spec.ts / system-proof-journey.spec.ts.
    const linkResp = await request.post(`${BACKEND_URL}/api/v1/tracelinks/`, {
      headers,
      data: {
        source_id: req1.artifact_id ?? req1.id,
        target_id: req2.artifact_id ?? req2.id,
        link_type: 'derives-from',
      },
    });

    if (!linkResp.ok()) {
      const errText = await linkResp.text();
      // Clean up first so a failing assertion cannot leak artifacts
      // (extended preset requires change_reason, #604).
      await assertWriteOk(
        await request.delete(`${BACKEND_URL}/api/v1/requirements/${req1.id}/`, { headers, data: { change_reason: 'e2e cleanup' } }),
        'DELETE',
        'requirement cleanup'
      );
      await assertWriteOk(
        await request.delete(`${BACKEND_URL}/api/v1/requirements/${req2.id}/`, { headers, data: { change_reason: 'e2e cleanup' } }),
        'DELETE',
        'requirement cleanup'
      );
      // A failed TraceLink POST is a real regression, not a skippable
      // environment condition. Fail loudly with the backend diagnostic instead
      // of reporting a false-green run (TEST-001/002/005).
      expect(
        linkResp.ok(),
        `TraceLink creation failed (${linkResp.status()}): ${errText.slice(0, 200)}`
      ).toBeTruthy();
    }

    const link = await linkResp.json();
    expect(link.id).toBeDefined();

    // DELETE the tracelink
    const deleteResp = await request.delete(`${BACKEND_URL}/api/v1/tracelinks/${link.id}/`, {
      headers,
    });
    expect([200, 204]).toContain(deleteResp.status());

    // Cleanup reqs (extended preset requires change_reason, #604)
    await assertWriteOk(
      await request.delete(`${BACKEND_URL}/api/v1/requirements/${req1.id}/`, { headers, data: { change_reason: 'e2e cleanup' } }),
      'DELETE',
      'requirement cleanup'
    );
    await assertWriteOk(
      await request.delete(`${BACKEND_URL}/api/v1/requirements/${req2.id}/`, { headers, data: { change_reason: 'e2e cleanup' } }),
      'DELETE',
      'requirement cleanup'
    );
  });

  // -------------------------------------------------------------------------
  // Baselines
  // -------------------------------------------------------------------------
  test('[REQ-L0-012] GET /api/v1/baselines/ returns list', async ({ request }) => {
    const token = await getAuthToken();
    const response = await request.get(`${BACKEND_URL}/api/v1/baselines/`, {
      headers: { Authorization: `Bearer ${token}` },
      params: { workspace_id: SEEDED_WORKSPACE_ID },
    });
    expect(response.status()).toBe(200);
    const body = await response.json();
    const items = Array.isArray(body) ? body : body.results ?? [];
    expect(Array.isArray(items)).toBeTruthy();
  });

  // -------------------------------------------------------------------------
  // TestCases
  // -------------------------------------------------------------------------
  test('[REQ-L0-012] GET /api/v1/testcases/ returns list', async ({ request }) => {
    const token = await getAuthToken();
    const response = await request.get(`${BACKEND_URL}/api/v1/testcases/`, {
      headers: { Authorization: `Bearer ${token}` },
      params: { workspace_id: SEEDED_WORKSPACE_ID },
    });
    expect(response.status()).toBe(200);
    const body = await response.json();
    const items = Array.isArray(body) ? body : body.results ?? [];
    expect(Array.isArray(items)).toBeTruthy();
  });

  // -------------------------------------------------------------------------
  // Artifacts
  // -------------------------------------------------------------------------
  test('[REQ-L0-012] GET /api/v1/artifacts/ returns list', async ({ request }) => {
    const token = await getAuthToken();
    const response = await request.get(`${BACKEND_URL}/api/v1/artifacts/`, {
      headers: { Authorization: `Bearer ${token}` },
      params: { workspace_id: SEEDED_WORKSPACE_ID },
    });
    expect(response.status()).toBe(200);
    const body = await response.json();
    const items = Array.isArray(body) ? body : body.results ?? [];
    expect(Array.isArray(items)).toBeTruthy();
  });

  // -------------------------------------------------------------------------
  // Workspaces
  // -------------------------------------------------------------------------
  test('[REQ-L0-012] GET /api/v1/workspaces/ returns workspaces', async ({ request }) => {
    const token = await getAuthToken();
    const response = await request.get(`${BACKEND_URL}/api/v1/workspaces/`, {
      headers: { Authorization: `Bearer ${token}` },
    });
    expect(response.status()).toBe(200);
    const body = await response.json();
    const items: unknown[] = Array.isArray(body) ? body : body.results ?? [];
    expect(items.length).toBeGreaterThan(0);
  });
});
