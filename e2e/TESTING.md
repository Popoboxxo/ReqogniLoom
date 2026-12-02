# E2E Testing Notes

Setup, commands, and prerequisites are documented in the main
[README.md](../README.md#end-to-end-tests-playwright). This file covers
things the Playwright suite structurally cannot catch.

## Known Gap: Stale Host / Session Drift

Playwright's `baseURL` (`e2e/playwright.config.ts`) is pinned to
`http://localhost:5173` (or `$FRONTEND_URL`), and every test logs in fresh
at the start of its own run. That setup can never reproduce bugs caused by:

- **Accessing the frontend via a LAN IP instead of `localhost`.** If the dev
  machine's IP is DHCP-assigned, it can change between sessions (e.g. after
  a reconnect or a router lease renewal). A browser tab left open at the old
  IP keeps trying to reach a host that's no longer answering.
- **A tab that predates a backend restart or `docker compose` recreate.**
  Cookies/JWTs issued by a previous backend instance may still look valid to
  the browser tab but no longer match what the current stack expects, or the
  tab may simply be talking to a container that no longer exists.
- **Long-idle sessions.** Playwright runs are short and always start with a
  fresh login; they don't exercise "left the tab open for hours" behavior.

### Symptom

`GET /api/v1/auth/me/` returns `401` in the browser console, but the
request **never shows up in the backend's access log at all**
(`docker compose logs backend | grep auth/me`). That combination — a 401
the frontend clearly received, but the backend never logged — is the
signature of hitting a stale/wrong host rather than an actual auth bug in
the running stack.

### How to check

```bash
# 1. Confirm you're pointed at a host that's actually reachable right now
hostname -I            # or: ip -4 addr show
# Compare against the URL in the browser's address bar.

# 2. Confirm the backend you're hitting is the one you think it is
curl http://<host>:8000/api/v1/version/

# 3. Confirm the request is even reaching the backend
docker compose logs backend --since 30m | grep -E '"(GET|POST) /api/v1/auth'

# 4. Rule out cached/service-worker responses
# DevTools → Application → Service Workers → Unregister, then hard-reload
# (Ctrl+Shift+R / Cmd+Shift+R).
```

If step 3 shows nothing for a request the browser clearly made, the browser
is not talking to this stack — reopen the app at the current, confirmed
address rather than debugging the backend.

## LLM-backed specs (derive-requirements)

Some API-level specs assert on `POST /api/v1/needs/{id}/derive-requirements/`
(`hermes-bugfix-campaign.spec.ts`, `ui-test-campaign.spec.ts`), which calls the
configured LLM provider synchronously.

- **CI** runs the stack with `LLM_PROVIDER=mock`
  (`.github/workflows/playwright.yml`): the call answers in ~0.1 s and the
  specs run with the normal 15 s request budget (`use.actionTimeout`).
- **A local dev stack may use a real provider.** Measured on 2026-10-17 with
  `LLM_PROVIDER=opencode_go` / `mimo-v2.5`: one derive call takes 46-74 s and
  returns real drafts. Playwright's `request` fixture inherits the 15 s
  `actionTimeout`, which surfaced as
  `TimeoutError: apiRequestContext.post: Timeout 15000ms exceeded`
  (issues #1343/#1344/#1345).

The specs therefore probe `GET /api/v1/llm-settings/` first
(`e2e/helpers/llm.ts`): with a non-mock provider they **skip** with an
actionable message instead of failing. To actually exercise the real-provider
path (slower, ~1-2 min per call):

```bash
E2E_REAL_LLM=1 npx playwright test tests/hermes-bugfix-campaign.spec.ts --grep "REQ-128"
```

That grants the request a 180 s budget (aligned with the backend's
`LLM_LONG_RUNNING_TIMEOUT`) and marks the test `slow` (180 s test timeout).
Do not raise the global `actionTimeout` for this: it would hide real hangs in
every other spec.

## Suite-integrity rules (#2148)

Three patterns repeatedly turned environment state into confusing failures.
They are rules, not one-off fixes:

### 1. Credentials come from exactly one place

The E2E admin password is read from `E2E_ADMIN_PASSWORD` in
`helpers/auth.ts` (`TEST_USER`). **There is no literal fallback**: an unset
variable fails fast with a message naming what to set. CI provides it at the
job level of `.github/workflows/playwright.yml`; locally:

```bash
export E2E_ADMIN_PASSWORD=admin12345   # the seed_demo default
```

Never type a password into a spec or a dialog literal. If a spec needs the
credential (a signature dialog, a login form), import `TEST_USER`. A guard test
(`scripts/tests/test_e2e_credentials_single_source.py`) fails if a
password-like literal reappears under `e2e/`.

### 2. List assertions are pagination-agnostic

A list endpoint is paginated (default 25 per page). Never assume "the row I just
created is on page 1" — on an accumulated dev database it is not.

- Request the documented maximum (`?page_size=100`) **and** walk `next` when the
  list can exceed it (see `getWorkspaceId`, `revokeAllApiKeys`).
- Assert on the response envelope's `count`, or locate the row after walking
  every page — never on `results[0]` / `items.find(...)` over a single page.

### 3. Phase fixtures belong to the phase that needs them

A serial chain (e.g. `waterkettle-fullblown.spec.ts`) must not make a later
phase fail on an earlier phase's state. `preparePhase(...)` creates the
fixtures each phase needs and is idempotent, so a phase passes or fails on its
own subject.

### 4. A test's assertion must be able to fail

Do not assert an unconditional wrapper. If the flow is "create X, then see X",
wait for the **write** (`page.waitForResponse(...)` + `assertWriteOk`) and then
assert a node that is conditional on X existing (see
`createTraceLinkViaUI` and Phase 2a).

## Long runs: let the backend be restartable (#2175)

The dev backend runs `uvicorn --reload` as PID 1, with the serving process as
its child. The reload supervisor only respawns on a file change, so an OOM kill
of the serving child leaves the container `Up (unhealthy)` with nothing serving
— and `restart: unless-stopped` never fires. That is what turned one heavy
backup into 262 downstream failures.

For a long reference/certification run, start the stack without the reload
supervisor so the server is PID 1 and Docker's restart policy can recover it:

```bash
BACKEND_RELOAD=0 make up
```

The backup path itself is streamed now (#2175), so it no longer holds several
copies of the dump in memory; `BACKEND_RELOAD=0` remains the safety net, not the
fix for the memory use.

## Vite dependency pre-bundling (#2144)

A Vite "new dependencies optimized" re-bundle mid-run reloads the page and
drops in-memory session/CSRF state, which cascades into login timeouts and 401s.
`frontend/vite.config.ts` therefore pre-bundles the heavy lazy dependencies
(`PREBUNDLED_HEAVY_DEPS`) and warms the route graph (`WARMUP_CLIENT_FILES`) at
server start. If a new heavy dynamic import appears, add it there.
