/**
 * Structured change-impact (spec 2026-11-28 §4.5) — E2E helpers.
 *
 * A ChangeRequest in an `extended` workspace carries the structured
 * change-impact gate on its `-> submitted` edge: the transition is refused with
 * `409 CHANGE_IMPACT_MISSING` until a *completed, gate-eligible* analysis run
 * plus a matching summary exist for exactly the change set. There are three
 * ways to satisfy it:
 *
 * 1. `change_impact.trigger = manual` (the factory default) — a human/agent
 *    starts the run through the dedicated endpoint.
 * 2. `change_impact.trigger = on_submit` — the committed S5.2b seam
 *    (`WorkflowFacade._maybe_auto_analyze_on_submit`) runs the analysis and the
 *    summary inside the submit transition, before the gate is evaluated.
 * 3. Any other trigger value — never runs on submit.
 *
 * These specs use (2) on purpose: the manual `analyze-impact` REST route is not
 * part of every tree a spec runs against (it landed together with the gate), so
 * a spec must not depend on it. The seam in (2) *is* committed, needs no extra
 * endpoint, and is exactly the configuration an `extended` workspace is meant to
 * support — the gate then still decides, we just let it generate its own input.
 *
 * This is test-fixture configuration, not a production shortcut: it changes one
 * ephemeral, spec-owned workspace and is created with the same admin credential
 * the other fixture setup uses.
 */
import { expect, type APIRequestContext } from '@playwright/test';

const BACKEND_URL = process.env.BACKEND_URL || 'http://localhost:8001';

/** Preference key registered by `application.change_impact_policy`. */
export const CHANGE_IMPACT_TRIGGER_KEY = 'change_impact.trigger';

/**
 * Set `change_impact.trigger = on_submit` on ONE isolated workspace.
 *
 * WHY `on_submit` and not a manual analysis call: the manual
 * `POST /change-requests/{id}/analyze-impact/` route is not present in every
 * tree these specs run against, while the `on_submit` seam is. With this policy
 * the CCB submit transition generates the run + summary itself and the shared
 * gate is satisfied by committed behaviour only.
 *
 * The write goes through the generic preference API
 * (`PATCH /api/v1/workspaces/{id}/preference-values/`, body
 * `{"values": {<key>: <value>}}`), which requires workspace-admin authority —
 * the caller therefore has to pass the admin headers, exactly like the fixture
 * workspace creation does.
 *
 * @param request Playwright API request context.
 * @param adminHeaders Headers carrying the workspace admin's JWT.
 * @param workspaceId Isolated workspace to configure.
 */
export async function enableOnSubmitImpactAnalysis(
  request: APIRequestContext,
  adminHeaders: Record<string, string>,
  workspaceId: string
): Promise<void> {
  const patchResp = await request.patch(
    `${BACKEND_URL}/api/v1/workspaces/${workspaceId}/preference-values/`,
    {
      headers: adminHeaders,
      data: { values: { [CHANGE_IMPACT_TRIGGER_KEY]: 'on_submit' } },
    }
  );
  expect(
    patchResp.ok(),
    `enabling '${CHANGE_IMPACT_TRIGGER_KEY}=on_submit' failed: ` +
      `${patchResp.status()} ${await patchResp.text()}`
  ).toBeTruthy();

  // Read back the *effective* value instead of trusting the write: a silently
  // ignored key (e.g. an unregistered key on an older tree) would otherwise
  // surface much later as an unexplained `CHANGE_IMPACT_MISSING` on submit.
  const effectiveResp = await request.get(
    `${BACKEND_URL}/api/v1/workspaces/${workspaceId}/preference-values/effective/` +
      `?keys=${encodeURIComponent(CHANGE_IMPACT_TRIGGER_KEY)}`,
    { headers: adminHeaders }
  );
  expect(
    effectiveResp.ok(),
    `reading back '${CHANGE_IMPACT_TRIGGER_KEY}' failed: ` +
      `${effectiveResp.status()} ${await effectiveResp.text()}`
  ).toBeTruthy();
  const body = (await effectiveResp.json()) as {
    values?: Record<string, { value?: unknown; source?: string }>;
  };
  const resolved = body.values?.[CHANGE_IMPACT_TRIGGER_KEY];
  expect(
    resolved?.value,
    `'${CHANGE_IMPACT_TRIGGER_KEY}' did not resolve to 'on_submit' ` +
      `(got ${JSON.stringify(resolved)})`
  ).toBe('on_submit');
}
