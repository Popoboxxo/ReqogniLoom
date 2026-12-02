/**
 * Playwright setup project (`auth-setup`, see `playwright.config.ts`).
 *
 * Runs once per `playwright test` invocation — including once per shard
 * invocation — before any browser project, and turns "one UI login per test"
 * (~620 per full run) into "one API login per run". The captured cookie jar is
 * written to `e2e/.auth/admin.json` (gitignored) and replayed by every project
 * through `use: { storageState }`.
 *
 * Deliberately shaped as a test rather than a `globalSetup`: Playwright runs
 * project dependencies inside the normal run (after `globalSetup`, before the
 * sharded tests, reported like any other test), so a failing login surfaces as
 * one red setup test instead of an opaque stack trace from `globalSetup` — and
 * `--project=chromium`, `--shard` and the IDE runner all get it for free.
 *
 * See `helpers/auth-storage.ts` for what `storageState` does and does not carry
 * (sessionStorage is not covered — the workspace pin is seeded per context).
 */
import { test as setup } from '@playwright/test';
import { TEST_USER } from '../helpers/auth';
import {
  AUTH_STORAGE_STATE_PATH,
  captureAuthStorageState,
} from '../helpers/auth-storage';

setup('authenticate the seeded E2E admin once and store the cookie jar', async () => {
  // The path is part of the log because a stale copy from an earlier run is the
  // first thing to check when a shard suddenly behaves as "logged out".
  console.log(
    `[auth-setup] API login for '${TEST_USER.username}' -> ${AUTH_STORAGE_STATE_PATH}`
  );
  await captureAuthStorageState(TEST_USER);
});
