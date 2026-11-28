/**
 * Plan S6.11/S6.12/S6.15 — Change-request impact + CCB decision, end to end.
 *
 * Spec 2026-11-28 §4.6/§4.8, AC-14/AC-18.
 *
 * Two flows, both deterministic:
 *
 *   1. **Gate refusal.** An `extended` workspace, a CR with a non-empty change
 *      set and no analysis: the `-> submitted` edge is refused with
 *      `409 CHANGE_IMPACT_MISSING`. The UI must render the mapped copy in a
 *      `role="alert"` and move focus to the run-panel anchor, i.e. the place
 *      the copy points at.
 *
 *   2. **Analysis → findings/chains → disposition → adopt → approval.** A
 *      manual analysis run (`POST /change-requests/{id}/analyze-impact/`,
 *      committed in 80db77ca) is started by the requester, then a second user
 *      (editor + approver, so self-approval stays impossible) drives the
 *      REST-only S5.6 write surface and the CCB through the UI:
 *      set an `accepted` finding disposition → adopt the finding behind the
 *      confirm dialog (change set grows by one) → `submitted → under_review →
 *      approved`. The same run must show the findings and their effect chains,
 *      and no raw artifact UUID may appear in a chain row (the server resolves
 *      hop metadata in one bulk lookup, S6.15).
 *
 * Fixtures are API-created on an isolated `extended` workspace (the Approver
 * role only exists at that tier) and the workspace is deleted in teardown.
 */
import { test, expect, type APIRequestContext, type Page } from '@playwright/test';
import {
  loginAsAdmin,
  getAuthToken,
  createIsolatedWorkspace,
  deleteWorkspace,
  unreadNotificationIds,
  clearNotificationsSince,
  setWorkspaceId,
} from '../helpers/auth';

const FRONTEND_URL = process.env.FRONTEND_URL || 'http://localhost:5173';
const BACKEND_URL = process.env.BACKEND_URL || 'http://localhost:8001';

/** Throwaway password for this run's fixture approver — not a credential. */
const APPROVER_PASSWORD = 'e2e-ccb-approver-123';

interface CreatedUserDto {
  id: string;
}

interface CreatedRequirement {
  id: string;
  artifact_id?: string | null;
}

async function createApprover(
  request: APIRequestContext,
  adminHeaders: Record<string, string>,
  workspaceId: string,
  username: string
): Promise<void> {
  const createResp = await request.post(`${BACKEND_URL}/api/v1/users/`, {
    headers: adminHeaders,
    data: {
      username,
      email: `${username}@e2e.test`,
      password: APPROVER_PASSWORD,
    },
  });
  expect(
    createResp.ok(),
    `user create failed: ${createResp.status()} ${await createResp.text()}`
  ).toBeTruthy();
  const created = (await createResp.json()) as CreatedUserDto;

  // `submitted` is editor-gated, `under_review`/`approved` are approver-gated;
  // one fixture user carries both (and is not the requestor).
  for (const role of ['editor', 'approver'] as const) {
    const assignResp = await request.post(
      `${BACKEND_URL}/api/v1/workspaces/${workspaceId}/members/`,
      { headers: adminHeaders, data: { user_id: created.id, role } }
    );
    expect(
      assignResp.ok(),
      `role '${role}' assignment failed: ${assignResp.status()} ${await assignResp.text()}`
    ).toBeTruthy();
  }
}

/** Log in through the real login form (cookie auth + CSRF). */
async function loginAs(
  page: Page,
  username: string,
  password: string
): Promise<void> {
  await page.goto(`${FRONTEND_URL}/login`);
  await page.fill('#username-input', username);
  await page.fill('#password-input', password);
  await page.click('button[type="submit"]');
  await page.waitForURL((url) => !url.pathname.includes('/login'), {
    timeout: 15000,
  });
}

async function createRequirement(
  request: APIRequestContext,
  headers: Record<string, string>,
  workspaceId: string,
  title: string
): Promise<CreatedRequirement> {
  const resp = await request.post(`${BACKEND_URL}/api/v1/requirements/`, {
    headers,
    data: {
      workspace_id: workspaceId,
      title,
      description: 'Created by change-request-impact.spec.ts (S6.11)',
      category: 'Functional',
      acceptance_criteria: 'Given the change request, when approved, then it is implemented.',
      verification_method: 'Inspection',
    },
  });
  expect(
    resp.ok(),
    `requirement create failed: ${resp.status()} ${await resp.text()}`
  ).toBeTruthy();
  return (await resp.json()) as CreatedRequirement;
}

async function createChangeRequest(
  request: APIRequestContext,
  headers: Record<string, string>,
  workspaceId: string,
  title: string,
  artifactIds: string[]
): Promise<{ id: string }> {
  const resp = await request.post(`${BACKEND_URL}/api/v1/change-requests/`, {
    headers,
    data: {
      workspace_id: workspaceId,
      title,
      description: 'Created by change-request-impact.spec.ts (S6.11)',
      affected_item_ids: artifactIds,
    },
  });
  expect(
    resp.ok(),
    `change request create failed: ${resp.status()} ${await resp.text()}`
  ).toBeTruthy();
  return (await resp.json()) as { id: string };
}

const UUID_PATTERN =
  /[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}/i;

test.describe('[REQ-157] Change request impact → CCB decision (S6.11)', () => {
  test('gate refusal: CHANGE_IMPACT_MISSING copy + run-panel anchor', async ({
    page,
    request,
  }) => {
    const token = await getAuthToken();
    const headers = { Authorization: `Bearer ${token}` };
    const suffix = Date.now().toString(36);
    const workspaceName = `e2e-cr-gate-${suffix}`;
    const workspaceId = await createIsolatedWorkspace(token, workspaceName, 'extended');
    const unreadBefore = await unreadNotificationIds(token);

    try {
      const requirement = await createRequirement(
        request,
        headers,
        workspaceId,
        `e2e-cr-gate-${suffix}-target`
      );
      const artifactId = requirement.artifact_id ?? requirement.id;
      const cr = await createChangeRequest(
        request,
        headers,
        workspaceId,
        `e2e-cr-gate-${suffix}`,
        [artifactId]
      );

      await setWorkspaceId(page, workspaceId);
      await loginAsAdmin(page);
      await page.goto(`${FRONTEND_URL}/change-requests/${cr.id}`);
      await expect(page.locator('[data-testid="change-request-detail"]')).toBeVisible({
        timeout: 15000,
      });

      // No analysis exists → the run panel is empty and the submit edge is the
      // gate. Click it and collect the mandatory change reason first.
      await page.locator('[data-testid="change-request-transition-submitted"]').click();
      await page
        .locator('[data-testid="change-request-transition-reason-input"]')
        .fill('Submit for CCB review');
      await page.locator('[data-testid="change-request-transition-confirm"]').click();

      const alert = page.locator('[data-testid="change-request-transition-error"]');
      await expect(alert).toBeVisible({ timeout: 15000 });
      await expect(alert).toHaveAttribute('role', 'alert');
      await expect(alert).toHaveText(/keine aktuelle Analyse|No current analysis/i);

      // The copy says "start an analysis"; focus must land on that section.
      await expect(page.locator('#cr-impact-run-heading')).toBeFocused();

      // The CR stays in draft: the refusal was not a silent partial commit.
      await expect(page.locator('[data-testid="change-request-status"]')).toHaveText(
        /draft/i
      );
    } finally {
      await clearNotificationsSince(token, unreadBefore);
      await deleteWorkspace(token, workspaceId, workspaceName);
    }
  });

  test('analysis → findings/chains → CCB approval by a second user', async ({
    page,
    request,
  }) => {
    const token = await getAuthToken();
    const headers = { Authorization: `Bearer ${token}` };
    const suffix = Date.now().toString(36);
    const workspaceName = `e2e-cr-flow-${suffix}`;
    const workspaceId = await createIsolatedWorkspace(token, workspaceName, 'extended');
    const unreadBefore = await unreadNotificationIds(token);

    try {
      // Change set: one affected requirement, traced three hops downstream.
      // Hop 3 matters: a finding is `blocking` only within two hops
      // (`classify_severity`), so the flow exercises the disposition/adopt
      // path WITHOUT an open blocking finding that would (correctly) gate the
      // approval — the gate-refusal case above covers that rule.
      const affected = await createRequirement(
        request,
        headers,
        workspaceId,
        `e2e-cr-flow-${suffix}-affected`
      );
      const hop2 = await createRequirement(
        request,
        headers,
        workspaceId,
        `e2e-cr-flow-${suffix}-hop2`
      );
      const hop3 = await createRequirement(
        request,
        headers,
        workspaceId,
        `e2e-cr-flow-${suffix}-hop3`
      );
      const downstream = await createRequirement(
        request,
        headers,
        workspaceId,
        `e2e-cr-flow-${suffix}-downstream`
      );
      const links: Array<[CreatedRequirement, CreatedRequirement]> = [
        [affected, hop2],
        [hop2, hop3],
        [hop3, downstream],
      ];
      for (const [source, target] of links) {
        const linkResp = await request.post(`${BACKEND_URL}/api/v1/tracelinks/`, {
          headers,
          data: {
            source_id: source.artifact_id ?? source.id,
            target_id: target.artifact_id ?? target.id,
            link_type: 'derives-from',
          },
        });
        expect(
          linkResp.ok(),
          `TraceLink creation failed: ${linkResp.status()} ${await linkResp.text()}`
        ).toBeTruthy();
      }

      const cr = await createChangeRequest(
        request,
        headers,
        workspaceId,
        `e2e-cr-flow-${suffix}`,
        [affected.artifact_id ?? affected.id]
      );

      // Manual analysis — committed REST route (80db77ca), so this spec does
      // not depend on on_submit policy. It also generates the gate's summary.
      const analyzeResp = await request.post(
        `${BACKEND_URL}/api/v1/change-requests/${cr.id}/analyze-impact/`,
        { headers, data: {} }
      );
      expect(
        analyzeResp.ok(),
        `analyze-impact failed: ${analyzeResp.status()} ${await analyzeResp.text()}`
      ).toBeTruthy();

      // The CCB asks two different people: the requestor must not approve
      // their own CR, so drive the transitions as the fixture approver.
      const approverName = `e2e-ccb-${suffix}`;
      await createApprover(request, headers, workspaceId, approverName);

      await loginAs(page, approverName, APPROVER_PASSWORD);
      await setWorkspaceId(page, workspaceId);
      await page.goto(`${FRONTEND_URL}/change-requests/${cr.id}`);
      await expect(page.locator('[data-testid="change-request-detail"]')).toBeVisible({
        timeout: 15000,
      });

      // --- Findings + effect chains (S6.15: no opaque ids) ---------------
      const findingRow = page.locator('[data-testid="cr-impact-finding-row"]');
      // A→B→C→D yields one finding per reached artifact (B, C and D).
      await expect(findingRow).toHaveCount(3, { timeout: 15000 });
      const downstreamRow = page.locator('[data-testid="cr-impact-finding-row"]', {
        hasText: `e2e-cr-flow-${suffix}-downstream`,
      });
      await expect(downstreamRow).toHaveCount(1);
      await downstreamRow.locator('[data-testid="cr-impact-chain-toggle"]').click();
      const chain = downstreamRow.locator('[data-testid="cr-impact-chains"]');
      await expect(chain).toBeVisible();
      const hops = downstreamRow.locator('[data-testid="cr-impact-hop"]');
      await expect(hops).toHaveCount(4);
      for (const hop of await hops.all()) {
        expect(await hop.innerText()).not.toMatch(UUID_PATTERN);
      }

      // --- S5.6: disposition every finding (approver) --------------------
      // Why all three: the approval edge is refused while any BLOCKING finding
      // is gate-open, and hop-1/hop-2 findings classify as blocking. Accepting
      // them is the documented human decision, and their disposition carries
      // over into the post-adoption run.
      for (let index = 0; index < 3; index += 1) {
        await findingRow
          .nth(index)
          .locator('[data-testid="cr-impact-finding-dispose-toggle"]')
          .click();
        await page
          .locator('[data-testid="cr-impact-finding-disposition-select"]')
          .selectOption('accepted');
        await page.locator('[data-testid="cr-impact-finding-disposition-save"]').click();
        await expect(
          page.locator('[data-testid="cr-impact-finding-disposition-editor"]')
        ).toHaveCount(0, { timeout: 15000 });
        await expect(page.locator('[data-testid="cr-impact-write-error"]')).toHaveCount(0);
      }
      await expect(downstreamRow).toContainText(/akzeptiert|accepted/i, {
        timeout: 15000,
      });

      // --- S5.6: adopt the finding behind the confirm dialog -------------
      const changeSetRow = page.locator('[data-testid="cr-impact-change-set-row"]');
      await expect(changeSetRow).toHaveCount(1);
      await downstreamRow.locator('[data-testid="cr-impact-adopt-finding"]').click();
      const adoptDialog = page.locator('[data-testid="cr-impact-adopt-confirm"]');
      await expect(adoptDialog).toBeVisible();
      await page.locator('[data-testid="cr-impact-adopt-confirm-confirm"]').click();
      await expect(page.locator('[data-testid="cr-impact-write-error"]')).toHaveCount(0);
      // Adopting upserts the finding's artifact as an affected item.
      await expect(changeSetRow).toHaveCount(2, { timeout: 15000 });

      // The gate binds the run's roots to the *current* change set (spec
      // §4.5 check (e)), so the enlarged change set needs its own run before
      // the submit edge can pass. This is the intended loop: adopt, re-analyse
      // from the change set, then submit.
      const reanalyze = await request.post(
        `${BACKEND_URL}/api/v1/change-requests/${cr.id}/analyze-impact/`,
        { headers, data: {} }
      );
      expect(
        reanalyze.ok(),
        `re-analyze-impact failed: ${reanalyze.status()} ${await reanalyze.text()}`
      ).toBeTruthy();
      await page.locator('[data-testid="cr-impact-refresh"]').click();
      await expect(page.locator('[data-testid="cr-impact-state-completed"]')).toBeVisible({
        timeout: 20000,
      });

      // --- draft → submitted (gate satisfied by the analysis) ------------
      await page.locator('[data-testid="change-request-transition-submitted"]').click();
      await page
        .locator('[data-testid="change-request-transition-reason-input"]')
        .fill('Impact analysed, submit for CCB review');
      await page.locator('[data-testid="change-request-transition-confirm"]').click();
      await expect(page.locator('[data-testid="change-request-transition-status"]')).toBeVisible({
        timeout: 15000,
      });
      await expect(page.locator('[data-testid="change-request-status"]')).toHaveText(
        /submitted/i
      );

      // --- submitted → under_review (approver triage, no reason) ---------
      await page.locator('[data-testid="change-request-transition-under_review"]').click();
      await expect(page.locator('[data-testid="change-request-status"]')).toHaveText(
        /under_review/i,
        { timeout: 15000 }
      );

      // --- under_review → approved (reason-gated decision) ---------------
      await page.locator('[data-testid="change-request-transition-approved"]').click();
      await page
        .locator('[data-testid="change-request-transition-reason-input"]')
        .fill('CCB approved the change');
      await page.locator('[data-testid="change-request-transition-confirm"]').click();
      await expect(page.locator('[data-testid="change-request-status"]')).toHaveText(
        /approved/i,
        { timeout: 15000 }
      );
    } finally {
      await clearNotificationsSince(token, unreadBefore);
      await deleteWorkspace(token, workspaceId, workspaceName);
    }
  });
});
