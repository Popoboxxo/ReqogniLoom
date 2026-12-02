/**
 * Unit tests for the write-response guard (#2169) — no browser, no stack:
 *
 *     node --test e2e/helpers/write-response.test.mjs
 */
import test from 'node:test';
import assert from 'node:assert/strict';

import { assertWriteOk, MAX_BODY_EXCERPT } from './write-response.mjs';

/** Minimal stand-in for an `APIResponse`/`Response`. */
function response(status, { body = '', url = 'http://localhost:8001/api/v1/requirements/1/' } = {}) {
  return {
    ok: () => status >= 200 && status < 300,
    status: () => status,
    url: () => url,
    text: async () => body,
  };
}

test('resolves for a 2xx write without reading the body', async () => {
  let read = false;
  const ok = {
    ...response(200),
    text: async () => {
      read = true;
      return '';
    },
  };

  await assertWriteOk(ok, 'PATCH', 'saveRequirementDetail');
  assert.equal(read, false);
});

test('throws with method, URL, status and body excerpt on a non-ok write', async () => {
  const res = response(429, {
    body: '{"detail":"Request was throttled. Expected available in 1 second."}',
    url: 'http://localhost:8001/api/v1/requirements/abc/',
  });

  await assert.rejects(assertWriteOk(res, 'PATCH', 'saveRequirementDetail'), (err) => {
    assert.ok(err instanceof Error);
    assert.match(err.message, /saveRequirementDetail/);
    assert.match(err.message, /PATCH http:\/\/localhost:8001\/api\/v1\/requirements\/abc\//);
    assert.match(err.message, /HTTP 429/);
    assert.match(err.message, /Request was throttled/);
    return true;
  });
});

test('caps the body excerpt so a huge error page stays readable', async () => {
  const res = response(500, { body: 'x'.repeat(MAX_BODY_EXCERPT * 5) });

  await assert.rejects(assertWriteOk(res, 'DELETE'), (err) => {
    const excerpt = err.message.split(': ').slice(1).join(': ');
    assert.equal(excerpt.length, MAX_BODY_EXCERPT);
    return true;
  });
});

test('still reports the status when the body cannot be read', async () => {
  const res = {
    ...response(400),
    text: async () => {
      throw new Error('body already consumed');
    },
  };

  await assert.rejects(assertWriteOk(res, 'PUT', 'cleanup'), (err) => {
    assert.match(err.message, /cleanup: PUT /);
    assert.match(err.message, /HTTP 400/);
    assert.match(err.message, /unreadable body/);
    return true;
  });
});
