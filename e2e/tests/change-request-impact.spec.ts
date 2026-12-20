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
import { test, expect, type APIRequestContext, type Page } from '../helpers/test-base';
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

/**
 * Wait until the change request's latest impact run reached `completed`.
 *
 * On a workspace smaller than the policy's `max_nodes` ceiling (factory default
 * 200) `analyze-impact` walks synchronously and the response already carries
 * the completed run — this spec's isolated workspace holds a handful of
 * artifacts, so that is the normal path. Above the ceiling the same endpoint
 * dispatches a Celery run instead and answers a `pending` placeholder
 * (`change_impact_dispatch.should_run_async`); findings only exist once the
 * worker filled that row. Polling the context keeps the assertion below about
 * findings rather than about scheduling timing, and needs no product change.
 */
async function waitForCompletedImpactRun(
  request: APIRequestContext,
  headers: Record<string, string>,
  changeRequestId: string
): Promise<void> {
  const deadline = Date.now() + 30000;
  for (;;) {
    const resp = await request.get(
      `${BACKEND_URL}/api/v1/change-requests/${changeRequestId}/impact-context/`,
      { headers }
    );
    expect(
      resp.ok(),
      `impact-context failed: ${resp.status()} ${await resp.text()}`
    ).toBeTruthy();
    const body = (await resp.json()) as {
      latest_analysis?: { status?: string } | null;
    };
    if (body.latest_analysis?.status === 'completed') return;
    if (Date.now() > deadline) {
      throw new Error(
        `impact run did not reach 'completed' within 30s: ` +
          `${JSON.stringify(body.latest_analysis)}`
      );
    }
    await new Promise((resolve) => setTimeout(resolve, 500));
  }
}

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
      // Assert the raw machine value (`data-status`): the badge itself renders
      // the *translated* label ("Entwurf" in German), so a raw-value text
      // regex would be locale-dependent.
      const status = page.locator('[data-testid="change-request-status"]');
      await expect(status).toHaveAttribute('data-status', /draft/i);
      await expect(status).toHaveText(/draft|entwurf/i);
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
      //
      // Direction matters and follows the link-type catalog
      // (`link_types/builtin.py`): `derives-from` is "source = the derived
      // (child), target = the parent" with `suspect_rule =
      // target_change_flags_source`. The impact engine propagates a change in
      // the **target** to the **source** (`_expansion_hops`), i.e. a changed
      // parent flags the children derived from it. The change set therefore
      // holds the parent (the first item); every later requirement is created
      // as the *source* of its `derives-from` link to the previous one.
      // Declaring the links the other way round leaves the root with no
      // outgoing propagation and yields a completed run with zero findings —
      // that is catalog-correct behaviour, not a timing issue.
      //
      // Severity note: `derives-from` is not coverage-relevant and the edges
      // are not suspect-flagged, so `classify_severity` returns `warning` for
      // all three findings (blocking additionally requires
      // `coverage_relevant or suspect`). The disposition/adopt writes below
      // are exercised as the documented human decision path, not as a gate
      // that would otherwise block the approval.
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
      // [source (derived child), target (parent)] — parent → child propagation.
      const links: Array<[CreatedRequirement, CreatedRequirement]> = [
        [hop2, affected],
        [hop3, hop2],
        [downstream, hop3],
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
      // See `waitForCompletedImpactRun`: a completed run is the precondition
      // for findings to exist at all (sync here, polled for the async case).
      await waitForCompletedImpactRun(request, headers, cr.id);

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
      // affected → hop2 → hop3 → downstream yields one finding per reached
      // artifact (hop2, hop3 and downstream); the root itself is not a finding.
      await expect(findingRow).toHaveCount(3, { timeout: 15000 });
      const downstreamRow = page.locator('[data-testid="cr-impact-finding-row"]', {
        hasText: `e2e-cr-flow-${suffix}-downstream`,
      });
      await expect(downstreamRow).toHaveCount(1);
      await downstreamRow.locator('[data-testid="cr-impact-chain-toggle"]').click();
      // The chain region is its own `<tr>` *sibling* of the finding row (a
      // full-width `<td colSpan=7>`), not a descendant of it — so it is
      // located at page scope. Only one region is open at a time here.
      const chain = page.locator('[data-testid="cr-impact-chains"]');
      await expect(chain).toHaveCount(1);
      await expect(chain).toBeVisible();
      // The chain lists the traversed *edges* (not the root node): three
      // `derives-from` hops from the change set down to `downstream`.
      const hops = chain.locator('[data-testid="cr-impact-hop"]');
      await expect(hops).toHaveCount(3);
      for (const hop of await hops.all()) {
        expect(await hop.innerText()).not.toMatch(UUID_PATTERN);
      }

      // --- S5.6: disposition every finding (approver) --------------------
      // The write surface must accept a disposition per finding; the decision
      // itself is the human's (`accepted` here). The findings are `warning`
      // severity (see the fixture note above), so this is not a gate that
      // would otherwise block the approval — it is the documented S5.6 path.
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
      await waitForCompletedImpactRun(request, headers, cr.id);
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
      await expect(page.locator('[data-testid="change-request-status"]')).toHaveAttribute(
        'data-status',
        /submitted/i
      );
      await expect(page.locator('[data-testid="change-request-status"]')).toHaveText(
        /submitted|eingereicht/i
      );

      // --- submitted → under_review (approver triage) ---------------------
      // `extended` gates every CCB edge on a change reason
      // (`change_reason_policy=mandatory`), so this transition collects one too
      // instead of firing on the bare click.
      await page.locator('[data-testid="change-request-transition-under_review"]').click();
      await page
        .locator('[data-testid="change-request-transition-reason-input"]')
        .fill('Start CCB review of the analysed change');
      await page.locator('[data-testid="change-request-transition-confirm"]').click();
      await expect(page.locator('[data-testid="change-request-status"]')).toHaveAttribute(
        'data-status',
        /under_review/i,
        { timeout: 15000 }
      );
      await expect(page.locator('[data-testid="change-request-status"]')).toHaveText(
        /under.?review|überprüfung/i,
        { timeout: 15000 }
      );

      // --- under_review → approved (reason-gated decision) ---------------
      await page.locator('[data-testid="change-request-transition-approved"]').click();
      await page
        .locator('[data-testid="change-request-transition-reason-input"]')
        .fill('CCB approved the change');
      await page.locator('[data-testid="change-request-transition-confirm"]').click();
      await expect(page.locator('[data-testid="change-request-status"]')).toHaveAttribute(
        'data-status',
        /approved/i,
        { timeout: 15000 }
      );
      await expect(page.locator('[data-testid="change-request-status"]')).toHaveText(
        /approved|freigegeben/i,
        { timeout: 15000 }
      );
    } finally {
      await clearNotificationsSince(token, unreadBefore);
      await deleteWorkspace(token, workspaceId, workspaceName);
    }
  });
});
