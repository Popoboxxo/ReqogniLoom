// REQ-L3-AT001-001/002/003/004: Auth & API surface error contract
import { test, expect } from '../helpers/test-base';
import { getAuthToken, SEEDED_WORKSPACE_ID, TEST_USER } from '../helpers/auth';

const BACKEND_URL = process.env.BACKEND_URL || 'http://localhost:8001';

// Opt-out: `use.storageState` also applies to the `request` fixture, so the
// seeded admin cookie would silently authenticate the very calls that must stay
// anonymous here ("missing credentials -> 401/403"). Start from an empty jar so
// the error contract is exercised exactly as before; `getAuthToken()` still
// logs in explicitly where a token is wanted.
test.use({ storageState: { cookies: [], origins: [] } });

test.describe('[COMP-AT-001] Auth API — error contract', () => {
  test('[REQ-L3-AT001-001] missing credentials -> 401/403 with error envelope', async ({ request }) => {
    const response = await request.get(`${BACKEND_URL}/api/v1/requirements/`);
    // DRF returns 403 by default when no credentials are provided (no WWW-Authenticate);
    // the standardised AuthAndTenancy code path uses 401. Both indicate unauthenticated.
    expect([401, 403]).toContain(response.status());
    const body = await response.json();
    // Accept either DRF default shape {"detail": "..."} or the standardised
    // envelope {error: {code, message, details}} (REQ-L3-AT001-004).
    const hasErrorField = 'error' in body || 'detail' in body;
    expect(hasErrorField).toBeTruthy();
  });

  test('[REQ-L3-AT001-002] invalid Bearer token -> 401 invalid_token', async ({ request }) => {
    const response = await request.get(`${BACKEND_URL}/api/v1/requirements/`, {
      headers: { Authorization: 'Bearer not-a-real-token' },
    });
    expect(response.status()).toBe(401);
    const body = await response.json();
    expect(body.error.code).toBe('invalid_token');
    expect(body.error.message).toBeDefined();
    expect(body.error.details[0].doc_url).toContain('invalid_token');
  });

  test('[REQ-L3-AT001-002] invalid API key -> 401 invalid_api_key', async ({ request }) => {
    const response = await request.get(`${BACKEND_URL}/api/v1/requirements/`, {
      headers: { 'X-API-Key': 'definitely-not-a-real-api-key-xyz' },
    });
    expect(response.status()).toBe(401);
    const body = await response.json();
    expect(body.error.code).toBe('invalid_api_key');
    expect(body.error.message).toBeDefined();
    expect(body.error.details[0].doc_url).toContain('invalid_api_key');
  });

  test('[REQ-L3-AT001-003] API key lifecycle (create/list/revoke) via REST', async ({ request }) => {
    const token = await getAuthToken();
    const headers = { Authorization: `Bearer ${token}` };

    // Step 1: List — should be empty initially
    // `page_size=100` keeps this a single page; the count is read from the
    // envelope because the default page (25) truncates a developer database
    // that has accumulated keys from earlier runs — the old `length + 1`
    // assertion failed there even though the key WAS created.
    const listBefore = await request.get(`${BACKEND_URL}/api/v1/api-keys/?page_size=100`, { headers });
    expect(listBefore.status()).toBe(200);
    const keysBefore = await listBefore.json();
    // Tolerate both response shapes: bare array (w1) and StandardPagination
    // envelope {count, next, previous, results} (w2, INT-05/AUD-2026-09-074).
    const keysBeforeItems: Record<string, unknown>[] = Array.isArray(keysBefore)
      ? keysBefore
      : (keysBefore?.results ?? []);
    const initialCount =
      typeof keysBefore?.count === 'number' ? keysBefore.count : keysBeforeItems.length;

    // Step 2: Create — returns plaintext once
    const createResp = await request.post(`${BACKEND_URL}/api/v1/api-keys/`, {
      headers,
      data: { name: 'E2E test key' },
    });
    expect(createResp.status()).toBe(201);
    const created = await createResp.json();
    expect(created.id).toBeDefined();
    expect(created.name).toBe('E2E test key');
    // API keys use the "reqlo_" prefix (backend/auth_tenancy/services/authentication.py
    // _API_KEY_PREFIX); the old "rf_" expectation was stale.
    expect(created.plaintext).toMatch(/^reqlo_/);
    expect(created.warning).toBeDefined();

    // Step 3: List — should now have 1 more item
    const listAfter = await request.get(`${BACKEND_URL}/api/v1/api-keys/?page_size=100`, { headers });
    expect(listAfter.status()).toBe(200);
    const keysAfter = await listAfter.json();
    const keysAfterItems: Record<string, unknown>[] = Array.isArray(keysAfter)
      ? keysAfter
      : (keysAfter?.results ?? []);
    const afterCount =
      typeof keysAfter?.count === 'number' ? keysAfter.count : keysAfterItems.length;
    expect(afterCount).toBe(initialCount + 1);

    // Verify no plaintext in the list response
    const listedKeys: Record<string, unknown>[] = keysAfterItems;
    for (const key of listedKeys) {
      expect(key).not.toHaveProperty('plaintext');
    }

    // Step 4: Revoke
    const revokeResp = await request.delete(
      `${BACKEND_URL}/api/v1/api-keys/${created.id}/`,
      { headers },
    );
    expect(revokeResp.status()).toBe(204);

    // Step 5: List — key should still be present but revoked.
    // `page_size=100` is required here too: revoking is a soft delete, so the
    // row stays in the list and the default page (25) can push it onto page 2
    // on a developer database that has accumulated keys from earlier runs.
    const listFinal = await request.get(`${BACKEND_URL}/api/v1/api-keys/?page_size=100`, { headers });
    expect(listFinal.status()).toBe(200);
    const keysFinal = await listFinal.json();
    const finalList: Record<string, unknown>[] = Array.isArray(keysFinal)
      ? keysFinal
      : (keysFinal?.results ?? []);
    // Revoke is a soft delete, so the count is unchanged by step 4.
    const finalCount =
      typeof keysFinal?.count === 'number' ? keysFinal.count : finalList.length;
    expect(finalCount).toBe(afterCount);
    const revokedKey = finalList.find((k) => k.id === created.id);
    expect(revokedKey).toBeDefined();
    // revoked field could be boolean 'revoked: true' or the key is still present
    if (revokedKey && 'revoked' in revokedKey) {
      expect(revokedKey.revoked).toBe(true);
    }
  });

  test('[REQ-L3-AT001-004] auth error body has code + message + doc_url', async ({ request }) => {
    const response = await request.get(`${BACKEND_URL}/api/v1/requirements/`, {
      headers: { Authorization: 'Bearer malformed.jwt.value' },
    });
    expect(response.status()).toBe(401);
    const body = await response.json();
    // Systemaudit 2026-08-27 (P1 item 13): auth failures now use the single
    // project-wide envelope. `doc_url` moved from the top level into
    // `details[0]`; the code and the localised message are unchanged.
    expect(body).toHaveProperty('error');
    expect(typeof body.error).toBe('object');
    expect(typeof body.error.code).toBe('string');
    expect(typeof body.error.message).toBe('string');
    expect(Array.isArray(body.error.details)).toBeTruthy();
    expect(body.error.details[0].doc_url).toMatch(/^https?:\/\//);
  });

  test('[REQ-L3-AT001-004] login with wrong password returns standardized error envelope', async ({ request }) => {
    const response = await request.post(`${BACKEND_URL}/api/v1/auth/login/`, {
      data: { username: 'admin', password: 'definitely-wrong' },
    });
    expect(response.status()).toBe(401);
    const body = await response.json();
    expect(body.error.code).toBe('invalid_credentials');
    expect(body.error.message).toBeDefined();
    expect(body.error.details[0].doc_url).toContain('invalid_credentials');
  });

  test('[REQ-L1-010] login success returns token + user + tenant_id + roles', async ({ request }) => {
    const response = await request.post(`${BACKEND_URL}/api/v1/auth/login/`, {
      data: { username: TEST_USER.username, password: TEST_USER.password },
    });
    expect(response.ok()).toBeTruthy();
    const body = await response.json();
    expect(body.token).toBeDefined();
    expect(body.user).toBeDefined();
    expect(body.user.username).toBe('admin');
    expect(body.tenant_id).toBeDefined();
    expect(Array.isArray(body.roles)).toBeTruthy();
  });

  test('[REQ-L1-010] /auth/me/ returns identity for valid token', async ({ request }) => {
    const token = await getAuthToken();
    const response = await request.get(`${BACKEND_URL}/api/v1/auth/me/`, {
      headers: { Authorization: `Bearer ${token}` },
    });
    expect(response.ok()).toBeTruthy();
    const body = await response.json();
    expect(body.user).toBeDefined();
    expect(body.user.username).toBe('admin');
    expect(body.tenant_id).toBeDefined();
    expect(Array.isArray(body.roles)).toBeTruthy();
  });
});
