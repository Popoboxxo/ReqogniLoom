# ReqogniLoom — Deployment Examples

This directory holds the reference Docker Compose deployments for ReqogniLoom. Pick one file (or
combination), run it from the **repository root**, and the stack comes up.

> **After every deploy, run the verification gate in
> [`docs/DEPLOY_RUNBOOK.md`](../docs/DEPLOY_RUNBOOK.md).** A stack that reports healthy can still
> have written an empty database backup, a completely dead LLM, a proxy that 502s on login, and a
> memory worker that never runs — all four were real findings (#1074, #1050, #1051, #1052, #1054).
> Also confirm the running image matches the release you deployed:
> `curl -sf http://localhost:${BACKEND_PORT:-8001}/api/v1/version/` must report
> `app_version` equal to the pinned `REQOGNILOOM_VERSION`/release tag (#2707).

| File | Purpose | Use when |
|---|---|---|
| `docker-compose.yml` | Full stack: postgres, postgres-backup, redis, backend, migrate, celery, celery-beat, frontend. Optional Honcho memory backend (`honcho-postgres`/`honcho-redis`/`honcho-migrate`/`honcho`) gated behind the `honcho` Compose profile — costs nothing unless activated. | Production, or any deployment that needs async task processing and scheduled backups. **Default choice.** |
| `docker-compose.minimal.yml` | Slim stack: postgres, redis, backend, migrate, frontend only. No Celery worker/beat, no backup sidecar, no Honcho. | Quick try-out, or a small install that doesn't need async tasks (webhooks, long-running LLM calls, memory consolidation silently never run — see the file's own header comment) or automated backups. |
| `docker-compose.override.yml` | Dev overlay: hot-reload (`uvicorn --reload` / Vite dev server), source bind-mounts, weaker defaults. Auto-applied by `make up` (see repo-root `Makefile`). | Local development against the full stack only — **not** compatible with `docker-compose.minimal.yml` (it re-adds `celery`/`celery-beat`, defeating the point of minimal). |
| `docker-compose.override.example.yml` | Documentation only — a commented-out template for optional local services (e.g. Ollama). **Never read by Compose itself** (wrong filename on purpose); copy it to `docker-compose.override.yml` and uncomment what you need. | Reference when wiring up an optional local service. |

## No frontend restart after a backend recreate (#1054)

The frontend's nginx resolves its upstreams **per request** through Docker's embedded DNS
(`resolver 127.0.0.11 ipv6=off valid=10s;` plus a `set $…_upstream` variable), for `/api/` and `/mcp/` alike.

**This is resolved — you do not have to restart the frontend after recreating the backend.** The old
`proxy_pass http://backend:8000;` resolved the name once, at worker start, and kept that IP, so every
`up -d` (which gives the backend container a new IP) left the proxy answering 502 on `/api/` and
`/mcp/` until the frontend was restarted too. Because the SPA is served by the same nginx, the UI kept
loading and only the login POST failed — which reads to the user as "wrong password" and is invisible
to every application health check.

The only residual is a `valid=10s` DNS cache window: a request in the first 10 seconds after a backend
recreate can still 502. Retry after 10 s. The verification command is in
[`docs/DEPLOY_RUNBOOK.md`](../docs/DEPLOY_RUNBOOK.md) §4.

## The database backup is verified, not assumed (#1074)

The `postgres-backup` sidecar dumps into the `postgres_backup_data` volume and prunes all but the
newest `BACKUP_RETENTION` dumps. A dump is only **published** if it passes two gates: a valid gzip
stream, and at least `BACKUP_MIN_COPY_BLOCKS` `COPY <table> (…) FROM stdin;` blocks. Anything else is
treated as a failed backup — the file is deleted, the failure is logged on stderr, and the exit status
is non-zero. `BACKUP_ONCE=true` runs exactly one dump and exits with *its* status, which is what the
post-deploy gate calls. Details and the exact commands:
[`docs/DEPLOY_RUNBOOK.md`](../docs/DEPLOY_RUNBOOK.md) §1. The logic is inlined in the compose file by
design (so the stack needs no repo file); `deploy/verify-backup-command.sh` extracts it back out and
regression-tests the failure semantics against a real throwaway Postgres.

A backup is only proven by restoring it (ADR-012). `deploy/verify-restore.sh` is the restore gate:
it produces a dump with the **real** inlined sidecar command block and restores it **atomically**
(`psql --single-transaction`) into an **isolated throwaway Postgres**, asserts every table's row
count matches (15/15), asserts 0 errors, and proves an injected error leaves **no half-restored
database**. The operator-facing contract and isolated-restore command are in
[`docs/DEPLOY_RUNBOOK.md`](../docs/DEPLOY_RUNBOOK.md) §6.

## Data transfer: snapshots and checked restore (P5–P8)

Beyond the sidecar's DR path, the application exposes a **data-transfer** surface for moving
artifacts between workspaces and for a checked target-instance restore:

- **Snapshot export/import** — `POST /api/v1/workspaces/{id}/export/snapshot/` produces a
  versioned full snapshot (all 24 REST/MCP entity types + relations); `POST
  /api/v1/workspaces/{id}/import/snapshot/` imports it into an existing workspace or creates a
  new one (`new_workspace_name`). `dry_run=true` returns the exact plan without writes. The UI
  page **„Datenübernahme"** (`/data-transfer`) exposes export, download, dry-run preview and copy.
- **CSV / ReqIF import semantics** — `dry_run`, `conflict_policy` (`version-guard` default,
  `update`/`skip`/`error` admin-only) and `reconcile_status` (soft-mark via `not_in_source`, never
  delete). The same flags are available in the snapshot import as `conflict_mode`.
- **Checked restore** — `POST /api/v1/admin/restore/` (MCP `admin.restore`) now verifies the
  on-disk SHA-256 against the backup row **before** `loaddata`, validates the stamped
  `format_version`, accepts `dry_run` (plan only, no load, no audit row) and the explicit
  `target_tenant` / `target_workspace`. The RLS session context is armed for the target tenant
  and always restored in a `finally`. MCP and REST accept identical fields.

**Operational boundary (ADR-012):** the sidecar remains the single DR source of truth. The
application restore is a checked, audited overlay into an explicit target instance — it does
**not** replace the `verify-restore.sh` gate, the isolated-target atomic restore, or the 15/15
row-count smoke. Run both: the sidecar restore gate for DR, and the application restore dry-run
for a preflight of a targeted recovery.

## LLM provider misconfiguration fails the deploy (#1050)

`LLM_PROVIDER=opencode_go` requires `LLM_OPENCODE_SESSION` — the Zen-Go endpoint answers
`400 MissingSessionID` without it, which kills every AI feature while `/health` stays 200. The
one-shot `llm-preflight` service checks that combination from the environment alone and exits
non-zero, and `backend`/`celery`/`celery-beat` declare
`depends_on: {llm-preflight, condition: service_completed_successfully}` — so a missing session value
now aborts `up -d` with an actionable message instead of producing a silently dead deployment. The
check is conditional: mock/anthropic/openai/ollama/azure deployments are unaffected.

> **Related (#1153):** this preflight only proves the session value is *present* in the environment.
> A Honcho deployment can still answer incorrectly if the `honcho` image drifts off its verified
> tag/digest — see `## Troubleshooting: Stale Honcho image (#1153)` below.

## Corpus-wide embedding-drift counts on `/health` are opt-in (#1959)

`GET /health/ready?verbose=1` publishes the `embedding_model_drift` advisory. Because `/health*`
is unauthenticated and sets no tenant while the four embedding tables are `FORCE ROW LEVEL
SECURITY`, the app DB role (`DB_APP_USER`, `rolbypassrls=false`) cannot answer a corpus-wide
question: without help it would report `0` — indistinguishable from "no drift" — so the values
are withheld as `unknown` and one warning points at
`manage.py verify_embedding_dimensions --models` (the owner-role view). The status stays
`warning`/HTTP 200 in both modes (ADR-010: advisory only).

`HEALTH_EMBEDDING_DRIFT_AUTHORITATIVE` (default `false`) makes that advisory authoritative:
`persistence/0156_embedding_drift_definer_function` installs the read-only
`public.embedding_model_drift_counts(text)` `SECURITY DEFINER` function, owned by the existing
`DB_DEFINER_USER` role (`NOLOGIN NOSUPERUSER BYPASSRLS`) and executable only by `DB_APP_USER`.
With the flag on, `/health/ready?verbose=1` reports numeric corpus-wide counts for
`pl_requirement`, `pl_tracelink`, `icd_icd` and `mem_memory_entry`, with no `unknown` warning.
No new DB alias or secret is needed. If the function is absent, its `EXECUTE` grant is revoked,
or the call fails for any reason, the endpoint falls back to the historical `unknown` + single
warning — never a false clean bill, never `degraded`/503. There is deliberately **no**
"acknowledge/silence" flag: real drift must keep raising the same warning.

Set it in `.env` after the migration has run:

```ini
HEALTH_EMBEDDING_DRIFT_AUTHORITATIVE=true
```

## Automatic quality assessment is opt-in and needs an agent key (#1578)

`QUALITY_AUTO_ASSESS_ENABLED` (default `false`) turns on event-driven and periodic quality
assessments. Every run is a **paid** completion, so the feature has four independent brakes:

- **Agent key per tenant:** `QUALITY_AUTO_ASSESS_AGENT_KEY_ID` must name an active API key with
  `principal_type=agent`. Without it nothing runs (logged as `skipped:no_agent_key`) — an automatic
  assessment never writes under a real user's identity.
- **Rigor:** only the `extended` preset runs; `minimal`/`standard` skip without a provider call.
- **Throttle:** at most one automatic assessment per artefact per
  `QUALITY_AUTO_ASSESS_MIN_INTERVAL_SECONDS` (default 3600). The manual R/MCP path keeps its own
  `QUALITY_ASSESS_RATE` ceiling (default `60/hour`, never unlimited).
- **Sweep:** `QUALITY_AUTO_ASSESS_INTERVAL_MINUTES` (default 1440) with at most
  `QUALITY_AUTO_ASSESS_SWEEP_BATCH` (default 50) artefacts per run, oldest assessment first.
  `QUAL_P1_MAX_FINDINGS` (default 50) caps the audit finding list and adds one summary finding.

Findings stay `WARNING` only; nothing here can block a baseline. Provider failures are recorded as
a `failed` assessment row and are **not** retried automatically.

## Prompt templates can come from git or a local directory (#2265)

Prompt slots (the bodies behind requirement derivation, interview protocols, memory extraction,
quality assessment, …) can be served from one replaceable source instead of only the database and
the factory text in code. The mode is a single deployment setting — switching sources is not a code
deploy:

| `PROMPT_SOURCE_MODE` | Behaviour | Authority |
|---|---|---|
| `builtin` (default) | Factory templates compiled into the application. Identical to the historical behaviour. | Tool |
| `git-pinned` | Read-only `<slot>.md` files read from a git ref. **`PROMPT_SOURCE_REF` is mandatory and must be a tag or a full commit SHA.** | Git |
| `local` | A directory of `<slot>.md` operator overrides (`PROMPT_SOURCE_LOCAL_DIR`). | Operator |

Resolution order, most specific first — unchanged for `builtin`:

1. active **workspace** `PromptTemplate` row,
2. active **tenant-global** `PromptTemplate` row,
3. the configured **source** (`git-pinned` or `local`),
4. the **factory** default.

Every resolved slot reports its provenance: `source_kind`
(`workspace`/`global`/`git-pinned`/`local`/`factory`), the configured git `ref`, the **resolved
commit SHA** (so the exact prompt behind a rendered answer is reproducible), and the file `path`
inside the source. Both `GET /api/v1/prompt-templates/slots/` and the MCP `prompt_template.get`
tool return it.

`git-pinned` keys:

| Key | Meaning |
|---|---|
| `PROMPT_SOURCE_REPO` | Local repository path or remote URL (`https://…`, `ssh://…`, `git@…`). Never embed credentials in the URL. |
| `PROMPT_SOURCE_REF` | Required. Tag (`v1.4.2`, `refs/tags/v1.4.2`) or full 40-character commit SHA. A branch name — `main`, `master`, `develop`, `HEAD`, `latest` — or `refs/heads/…` is rejected at **startup**. |
| `PROMPT_SOURCE_PATH` | Directory inside the repository (default `slots/`). |
| `PROMPT_SOURCE_CACHE_DIR` | Required for a remote URL: the local bare cache the pinned ref is fetched into. Mount it on persistent storage if you want the cache to survive a recreate. |
| `PROMPT_SOURCE_TIMEOUT` | Seconds per git operation (default 30). |
| `PROMPT_SOURCE_AUTH_TOKEN` | Optional HTTP bearer token for a private repository; passed to git via environment-based config, never on the command line. |

Failure behaviour is **fail closed**:

- an invalid configuration (unknown mode, missing or branch-shaped pin, `local` without a
  directory, a remote repo without a cache directory) aborts startup with
  `ImproperlyConfigured` — it does not fall back to the factory text;
- an unreachable repository, a ref that does not resolve to a tag/commit, a missing `git` binary or
  a timeout raises `PROMPT_SOURCE_UNAVAILABLE` at resolution time — again no silent fallback;
- only a slot that the source does not contain falls through to the factory default (a source may
  override a subset of slots). The committed factory defaults are not required in the repository.

Non-SHA refs are resolved **exclusively** as `refs/tags/<name>`; a branch that happens to share the
name can never be used as a pin. Reads use read-only git plumbing (`rev-parse`, `show`, `ls-tree`)
through an argument list — no shell, no command execution from template content. The backend image
ships `git` for this feature.

### Git prompt libraries configured in the product (ADR-034)

The keys above stay valid, but a prompt library no longer needs them: an admin can configure one or
more **tenant-scoped** git libraries in *System Settings → AI Prompts* (REST:
`/api/v1/system/prompt-sources/`, admin-only, ADMIN-tier API-key capability on mutations). Per
library: label, repository URL, pin, directory, optional access token, priority and an active flag,
plus a "test connection" action that records the resolved commit SHA.

Precedence is **database before environment, never mixed**: while a tenant has at least one enabled
library, only those apply (ascending `priority`, first library that *contains* the slot wins); the
`PROMPT_SOURCE_*` configuration applies only while a tenant has none. The slot resolution order of
#2265 is otherwise unchanged (workspace row → tenant row → source → factory), and a source that
cannot be read still fails closed instead of falling back to a different prompt. The UI states which
half is in effect, so a deployment variable can never act invisibly.

Libraries configured this way are held to **stricter** rules than the environment keys, because the
URL comes from an admin account rather than from deployment access:

| Rule | Enforced by |
|---|---|
| `https://` only — no `http`, `ssh://`, `git@host:path`, `file://` or local path | `application/prompt_source.validate_remote_repo_url` |
| No credentials in the URL (the token has its own encrypted, write-only field) | same |
| Host must resolve to a public address | `llm_adapter/url_guard` via `PROMPT_SOURCE_ALLOW_PRIVATE_REPO` / `PROMPT_SOURCE_ALLOWED_HOSTS` |
| Pin must be a tag or commit SHA | `validate_pinned_ref` (identical to the env path) |

| Key | Meaning |
|---|---|
| `PROMPT_SOURCE_ALLOW_PRIVATE_REPO` | Allow an admin-configured library on a private/loopback address. Default: true outside production, false in production — mirrors `LLM_ALLOW_PRIVATE_BASE_URL` and is deliberately a separate switch. Does **not** affect `PROMPT_SOURCE_REPO`. |
| `PROMPT_SOURCE_ALLOWED_HOSTS` | Comma-separated hosts that may resolve to a private address regardless of the flag (e.g. `gitlab.internal`). Prefer this over the blanket flag. |
| `PROMPT_SOURCE_CACHE_DIR` | Also used by UI-configured libraries. Unset, a directory below the system temp dir is used — mount persistent storage here if the bare cache should survive a recreate. The cache root and every clone must be owned by the application user with mode `0700`; a directory that fails that check is refused instead of read (it lives in a world-writable temp dir by default). |
| `PROMPT_SOURCE_ALLOW_LOCAL_DB_REPO` | Test/local-experiment escape hatch: lets a UI-configured library point at a local repository path instead of an `https://` URL. Default `false` in **every** environment, production included. Leave it off — the strict rule is what keeps an admin-editable field from reading the container's filesystem. |

The access token is Fernet-encrypted at rest (REQ-081), never returned by the API (readers only see
`auth_token_is_set`) and reaches git through `GIT_CONFIG_*` environment, never `argv`. A prompt from
a library can be **imported** into the built-in editor: the body is published as a normal, editable
template version and stops tracking the library from then on.

## One language for every AI answer (`Workspace.ai_language`, #1793/S7)

Every LLM prompt of a deployment — requirement/test-case/risk/ADR derivation, architecture
decomposition, AI review, search summaries (`include_summary`), quality assessment, memory
extraction and the artifact/artifact-type summaries — answers in **one** language per workspace:
`Workspace.ai_language`.

| Value | Effect |
|---|---|
| `auto` (default) | Inherits the content language `Workspace.language`, then falls back to English. This reproduces the pre-S7 behaviour byte for byte, so no migration and no prompt change is needed. |
| `de` / `en` | Pins every AI answer to German/English, independent of the UI language. |

There is **no environment variable** and no extra service: the setting is a workspace column
(`persistence.migrations.0150_workspace_ai_language`), written through
`PATCH /api/v1/workspaces/{id}/` (`ai_language`) and returned by the `workspace` MCP tool.
`Workspace.language` keeps steering the UI — a German-language team can run an English UI with
German AI answers, which is deliberate (spec §7.6/E10). Cache keys that depend on the rendered
prompt (search summary, quality verdict, artifact summaries) include the resolved language, so a
switch never serves stale text in the old language.

## Periodic artifact-type summaries are opt-in and need an agent key (#1793)

The two summary surfaces have **separate switches**, because they answer different questions:

- `ARTIFACT_SUMMARY_ENABLED` (default `false`) allows **any** summary call — the manual refresh in
  the inspector and the `summary.refresh` MCP tool. Off means `skipped:flag_off` without a provider
  call.
- `ARTIFACT_SUMMARY_SWEEP_ENABLED` (default `false`) allows the **periodic** sweep — "may this
  happen unattended". It is deliberately independent of the first switch.

The sweep keeps five brakes, all **before** the provider call, in this order: flag → summary-only
day budget (`SUMMARY_DAILY_TOKEN_LIMIT`, default 200 000, independent of
`TENANT_TOKEN_LIMIT_PER_DAY`) → batch ceiling (`ARTIFACT_SUMMARY_SWEEP_BATCH`, default 25 **per
tenant run**) → agent key (`ARTIFACT_SUMMARY_AGENT_KEY_ID`, an active `principal_type=agent` key;
without it nothing runs) → throttle (`ARTIFACT_SUMMARY_MIN_INTERVAL_SECONDS`, default 3600, set
before the call so a hanging provider cannot start a second run).

Cadence is per workspace (`summary_sweep_interval_minutes`, default 1440, `0` = off, values below
`ARTIFACT_SUMMARY_MIN_INTERVAL_MINUTES` are clamped) and per type list (`summary_scopes`, empty =
the twelve defaults). A stored stand older than twice its interval — or every stand while the sweep
is off — is reported as `stale` **with** its reason, never silently as current. Every paid run
writes exactly one `artifact_summary.generate` audit entry (no content, no titles); cache hits,
unchanged rosters, spent budgets and switched-off runs write none.

There is **no automatic prune**: orphaned artifact-scope rows and type stands outside
`summary_scopes` are cleaned up manually (shell/admin). Env table, cost example, stale rules and
the manual cleanup procedure: **[`docs/AI-SUMMARIES-OPERATIONS.md`](../docs/AI-SUMMARIES-OPERATIONS.md)**.

## Change-impact analysis: async execution, watchdog, scheduled scan and retention (S4.8/S4.12/S7.9)

Structured change-impact runs are synchronous on small workspaces. Two things move a run to a Celery
worker instead: an explicit `async_requested=true`, or a workspace with more artifacts than the
effective `change_impact.max_nodes` ceiling (default `200`). The transport answers a `pending` run;
the worker fills **that same run** and the caller polls it via `impact_context`/the run read, so a
change request never ends up with two runs for one trigger.

| Env var | Default | Meaning |
|---|---|---|
| `CHANGE_IMPACT_WATCHDOG_TIMEOUT_MINUTES` | `15` | A `pending`/`running` run older than this is marked `failed` with `error="timeout"`. |
| `CHANGE_IMPACT_WATCHDOG_TICK_MINUTES` | `5` | Beat cadence of the watchdog sweep (index `(status, created_at)`). |
| `CHANGE_IMPACT_SCHEDULE_TICK_MINUTES` | `5` | Beat cadence of the scheduled-scan tick; the per-workspace interval (`change_impact.schedule_interval_hours`, default 24) is evaluated inside the task. |
| `CHANGE_IMPACT_SCHEDULED_AGENT_KEY_ID` | *(empty)* | Active `principal_type=agent` API key a **scheduled** run executes as. Unset ⇒ the scheduled scan is disabled (it never forges authority for a human user), mirroring `QUALITY_AUTO_ASSESS_AGENT_KEY_ID`. |
| `CHANGE_IMPACT_RETENTION_ENABLED` | `true` | Switches the retention sweep (`application.purge_change_impact_runs`, beat key `change-impact-retention`) on or off. `false` makes the task a no-op. |
| `CHANGE_IMPACT_RETENTION_KEEP_LAST` | `20` | Runs kept per change request **regardless of age**. `<= 0` disables this bound, which (both bounds must allow a delete) purges nothing. |
| `CHANGE_IMPACT_RETENTION_TTL_DAYS` | `180` | A run must be **older** than this to be deletable. `<= 0` disables this bound, which purges nothing. |
| `CHANGE_IMPACT_RETENTION_INTERVAL_MINUTES` | `1440` | Beat cadence of the retention sweep (daily). `<= 0` (or `CHANGE_IMPACT_RETENTION_ENABLED=false`) creates no beat entry; a leftover beat row is inert because the task re-reads the flag. |

The `on_write` trigger is debounced per change request and 60 s (cache key
`change_impact:on_write:<tenant>:<cr>`), so a burst of field saves enqueues exactly one run.
Pinning a run (`pinned`) protects it from retention, **not** from the watchdog: a hung run has no
verdict to protect.

**Retention rule (S7.9).** A run is deleted only when **both** bounds allow it — it is *not* among the
newest `CHANGE_IMPACT_RETENTION_KEEP_LAST` runs of its change request (`created_at DESC, id DESC`)
**and** it is older than `CHANGE_IMPACT_RETENTION_TTL_DAYS` — and nothing protects it. Never deleted
are runs that are `pinned=true`, that a change request names in `summary_run_id` (extended-rigor
gate) or `truncation_waiver_run_id`, that a finding or chain names in `inherited_from_run_id`, or
that carry a decided finding (`disposition != "open"` or `decided_by` set) or a chain override /
chain decision. Deletion is a normal ORM delete, so findings and chains cascade; the task logs the
`{runs, findings, chains, tenants}` summary. Every tenant is processed with its own RLS/tenant
context, so nothing crosses a tenant boundary. The sweep is idempotent.

## Base images are pinned tag + digest (#1391)

Every third-party base image used by the Dockerfiles and the Compose files documented in the table
below is referenced as `IMAGE:TAG@sha256:<manifest-list-digest>`. The tag stays human-readable; the
digest makes the reference immutable, so a re-push of a moving tag (`python:3.15-slim`,
`redis:8-alpine`, `pg16`, …) can no longer change what we build or run without a commit.

| File | Reference |
|---|---|
| `backend/Dockerfile` (builder + runtime) | `python:3.15-slim@sha256:65a65fc7…` |
| `frontend/Dockerfile` | `node:26.13.1-slim@sha256:e6bedef2…`, `nginx:1.31-alpine@sha256:fed7e14b…` |
| `deploy/docker-compose.yml` | `pgvector/pgvector:pg16@sha256:484e8380…` (×3), `redis:8-alpine@sha256:7958cfbb…` (×2) |
| `deploy/docker-compose.yml` (first-party) | `ghcr.io/popoboxxo/reqogniloom-backend:${REQOGNILOOM_VERSION}@sha256:4776dbbd…` (×5), `ghcr.io/popoboxxo/reqogniloom-frontend:${REQOGNILOOM_VERSION}@sha256:023aa467…` |
| `deploy/docker-compose.yml` (optional profiles) | `ghcr.io/plastic-labs/honcho:v3.6.1@sha256:2ced1a95…` (×3), `qdrant/qdrant:v1.20.1@sha256:d18c8e50…` |
| `deploy/docker-compose.minimal.yml` | `pgvector/pgvector:pg16@sha256:484e8380…`, `redis:8-alpine@sha256:7958cfbb…`, first-party backend (×2)/frontend with the same tag+digest pairs as above |
| `testing/docker-compose.test.yml` | `pgvector/pgvector:pg16@sha256:484e8380…`, `redis:8-alpine@sha256:7958cfbb…` |
| `.github/workflows/ci.yml` | `pgvector/pgvector:pg16@sha256:7b822b0a…` (`:121`, `:1003`), `redis:7-alpine@sha256:7f7d30b7…` (`:141`) |

First-party GHCR images are pinned too: the human-readable `${REQOGNILOOM_VERSION}` tag selects the
release while the appended `@sha256:…` digest fixes the exact build (S5.1, enforced by
`scripts/tests/test_deploy_image_pins.py`). Bump tag and digest together — the tag alone is never
authority. The optional Honcho and Qdrant images follow the same tag + digest rule.

### Tag and digest must name the same, published release (#2135)

Docker resolves `repo:tag@sha256:<digest>` **by digest**. The tag is a label shown by `docker ps`;
the digest is the only thing that decides which bytes run. Consequences:

- Tag `X` and digest `Y` **must belong together**: tag `X` must be a release that exists on GHCR and
  whose manifest digest is exactly `Y`. A tag that names a release nobody published is not a harmless
  typo — the stack starts healthy and silently runs the older build (`GET /api/v1/version/` reports
  the old `app_version`, and migrations added after it are simply absent). That is #2135: the release
  cut rewrote only the tag text across four releases, so `1.9.0-beta.9` pulled `1.9.0-beta.2` bytes.
- `REQOGNILOOM_VERSION` in `.env` changes the **label only**. Setting it to a release other than the
  pinned digest does not change what runs; it only makes `docker ps` lie.
- `deploy/first-party-release.json` is the checked-in record of the release the pins name
  (`version`), its per-image digest (`images`) and — if `VERSION` is cut ahead of the publish — the
  still-unpublished release (`unpublished_version`). `unpublished_version` must equal `VERSION`; it
  is the only sanctioned way for the pins to lag behind `VERSION`, and the registry gate fails once
  that tag appears on GHCR so the exemption cannot linger.
- `scripts/image_pin_registry.py --check` is the gate (CI, and `--offline` for a local check): it
  fails when a pinned tag is missing on GHCR, when its manifest digest differs from the pinned one,
  or when the recorded state and the Compose files disagree. It fails closed — an unreachable
  registry is an error, not a skip.
- Release order: publish the images → `python3 scripts/release_digests.py resolve --version "$(cat
  VERSION)"` (rewrites tag + digest and the record) → commit → **create/move the `v<VERSION>` tag
  onto that resolve commit**. A cut whose images are not published yet keeps the last published pin
  and records `unpublished_version`; do not tag such a cut. `scripts/release_compose.py` is the
  release gate (#2208): it fails when the checked-in first-party default tag does not name the tag
  being published, so a tag can never ship a Compose manifest for the previous release.

**Not covered yet (follow-up).** The claim above is scoped to the table. These still reference moving
tags and are **not** pinned:

- `.github/workflows/playwright.yml:45,59` (pgvector, redis)

The two shell-based operational helpers are pinned outside the tables above:
`deploy/verify-restore.sh:50` and `deploy/verify-backup-command.sh:45` run
`pgvector/pgvector:pg16@sha256:484e8380…` — the same digest the Compose services use, so a restore or
backup self-check can never be validated against a different server build than production runs.
`verify-restore.sh` keeps its `RESTORE_SMOKE_PG_IMAGE` override; its digest lives in the default.

**Rule: pin the manifest list, never a platform manifest.** A multi-arch tag resolves to an *index*
(manifest list) whose digest covers every platform; the per-architecture child manifests each have a
different digest. Pinning a child digest makes the build fail on any other architecture
(`no matching manifest for linux/arm64`).

**Resolve or re-resolve a digest.** Take the top-level `Digest:` of the index. Note that the default
output starts with `Name:` — do **not** take the first line, extract the `Digest:` line:

```bash
# Preferred (version-independent): prints the index digest directly (no pull, no daemon state)
docker buildx imagetools inspect redis:7-alpine | sed -n 's/^Digest: *//p'
#   sha256:892022f9f18c26c92c30e15194d132f90044af87b94a491a75429bbc3982eab1

# Same value via --format (buildx ≥ 0.33 — exact template matching landed there):
docker buildx imagetools inspect redis:7-alpine --format '{{.Manifest.Digest}}'
#   On buildx ≤ 0.32.0 the template is prefix-matched, so this prints the whole human
#   block instead of only the digest. Use the `sed` form above on those versions.
```

If the `buildx` plugin is not installed, use the registry API directly:

```bash
# Registry API: HEAD on the tag with the index media types -> Docker-Content-Digest.
# This is exactly the value `docker buildx imagetools inspect` prints.
tok=$(curl -s "https://auth.docker.io/token?service=registry.docker.io&scope=repository:library/redis:pull" | sed -n 's/.*"token":"\([^"]*\)".*/\1/p')
curl -sI -H "Authorization: Bearer $tok" \
  -H "Accept: application/vnd.oci.image.index.v1+json" \
  -H "Accept: application/vnd.docker.distribution.manifest.list.v2+json" \
  https://registry-1.docker.io/v2/library/redis/manifests/7-alpine | grep -i docker-content-digest
```

> **Trap — `docker manifest inspect`.** Only the registry HEAD above (or `buildx imagetools
> inspect`) yields the index digest. `docker manifest inspect -v` lists one entry **per platform**;
> its `Ref:` / `Descriptor.digest:` values are the *child manifest* digests, not the index digest —
> do not copy them. The non-verbose `docker manifest inspect <image>:<tag>` is **not** a substitute
> either: it prints pretty-printed JSON assembled by the client, not the registry's raw manifest
> bytes, so hashing its output does **not** reproduce the registry digest.

**Verify a pin before committing** — the reference must resolve back to the same digest:

```bash
docker buildx imagetools inspect redis:7-alpine@sha256:892022f9f18c26c92c30e15194d132f90044af87b94a491a75429bbc3982eab1
```

**Automated bumps.** Dependabot's `docker` ecosystem owns this: `.github/dependabot.yml` lists one
entry per directory that holds a Docker manifest (`/backend`, `/frontend`, `/deploy`, `/testing`), and
it refreshes the digest while keeping the tag. Renovate, if used instead, needs its two `docker`
managers (`dockerfile`, `docker-compose`) configured for those same four directories, with
`pinDigests` enabled. Both only propose the change — review the diff and let the normal CI
(build + Trivy scan) gate it.

> **Digest pins and OS package patching are orthogonal.** Pinning freezes the *base layer*, but the
> `apk upgrade` / `apt-get upgrade` steps in the Dockerfiles still pull current patches from the
> rolling distro repo at build time. A digest bump is therefore a supply-chain refresh, not a
> substitute for rebuilds — the Trivy `exit-code: 1` gate in `docker-publish.yml` stays the
> authority on known CVEs.

## Optional profiles (off by default)


All three are Compose **profiles**: they cost nothing — no pull, no start — until you name them
(`--profile <name>` / `COMPOSE_PROFILES=<name>`, or the `make` wrappers). The profile choice is
per-invocation: a `down` without the same `--profile` flags leaves those containers running — see
[Teardown and upgrades](#teardown-and-upgrades-include-every-profile-you-ever-started).

| Profile | What | Status |
|---|---|---|
| `honcho` | Optional Honcho memory backend (`honcho-postgres`, `honcho-redis`, `honcho-migrate`, `honcho`). | Optional feature — fine to enable in production if you want it. |
| `qdrant` | Optional Qdrant vector backend (`qdrant`), for `MEMORY_BACKEND=qdrant` and/or `ARTIFACT_VECTOR_BACKEND=qdrant` (ADR-020; the two selectors are independent since T-A2-1). | Optional feature — **pgvector stays the default**; the vector index is regenerable from Postgres. Fine to enable in production if you want it (see below). |

## First Stumbling Block: CSRF Cookie Requires Matching Security Settings

**Before you deploy**, verify that `AUTH_COOKIE_SECURE` and `CSRF_COOKIE_SECURE` are set to the **same value** in `.env`. This is a common misconfiguration in deployments without a TLS-terminating reverse proxy:

- **Without a reverse proxy** (development, HTTP-only deployments): Set both to `False` (empty string in `.env`).
- **Behind a reverse proxy with TLS termination** (HTTPS): Set both to `True`.

If they mismatch, every UI form submission fails with a raw Django 403 CSRF error, even though the session is valid.

**Verify the configuration is correct** after deployment by calling the health check:
```bash
curl http://localhost:8001/health/
```

If `"csrf_cookie_secure_matches_auth"` is `"mismatch"` in the response, you must fix `.env` and restart the backend container.

## Deprecated: bearer token in the login response body (#696)

`POST /api/v1/auth/login/` still returns the JWT as a `token` field in the response
body for API/CI tooling, and such a response is now marked `Deprecation: true`
(RFC 9745). The browser SPA does **not** use that field — it authenticates with the
httpOnly `reqogniloom_access` cookie (REQ-052). A JavaScript caller that stored the
body token would re-open exactly the XSS vector REQ-052 closed, which is why the
field is deprecated.

- **Default:** `AUTH_LOGIN_INCLUDE_BODY_TOKEN=True` — unchanged behaviour, so
  existing scripts keep working.
- **Opt out:** set `AUTH_LOGIN_INCLUDE_BODY_TOKEN=False` in `.env` to omit the field.
  Cookie login, `/auth/refresh/`, `/auth/me/` and API-key callers are unaffected.
- **Planned follow-up:** flip the default to `False` after a deprecation window,
  once tooling has moved to the cookie flow (or to a login-free API key).

## Breaking Change: v1.8.0-beta.7+ Security Hardening & Frontend Permissions (#894)

**If you upgraded from beta.6 and added a local override** (`docker-compose.override.yml` or custom `.env` / deployment script) with `user: root` or `tmpfs` entries for the frontend service: **remove those overrides now.**

- **Beta.6** required `user: root` + tmpfs on `/var/cache/nginx` / `/var/run` because the image expected root-owned paths.
- **Beta.7+** reversed this (SA-48): the frontend image now runs as non-root (uid 102), with `/var/cache/nginx` already app-owned in the image. The base compose files (`docker-compose.yml`, `docker-compose.minimal.yml`) were corrected to remove the tmpfs entry — but if you manually added a beta.6-era hotfix override, you must **delete or comment out** those lines, or the frontend will fail with `Permission denied` when nginx tries to write to the cache directory.

Symptom: frontend container in `Restarting (1)` loop with `mkdir() "/var/cache/nginx/client_temp" failed (13: Permission denied)` in logs. Fix: delete the `user:` and `tmpfs:` overrides from your `.env` or local compose files, then re-run `docker compose up -d`.

## Breaking Change: Diagram creation requires `workspace_id` (#1374, PR-F3b)

`POST /api/v1/diagrams/` and MCP `diagram.create` now reject a body without a
`workspace_id` (`400 VALIDATION_ERROR` / JSON-RPC `-32602`). A Diagram is a
TraceLink endpoint only through its backing Artifact, and an Artifact cannot
exist without a workspace — a workspace-less Diagram could never be linked or
put into a baseline.

Diagrams created before that change may still lack one. Find them, read-only:

```bash
docker compose -f deploy/docker-compose.yml --project-directory . \
  exec backend python manage.py report_unbacked_diagrams
# tenant=<uuid> without_workspace=<n> without_artifact=<n>
```

Assigning such a Diagram to a workspace is an operator decision — the report
writes nothing and nothing is reassigned automatically.

## 2FA: Gerät verloren / neues Staff-Konto

Staff-Konten können einen TOTP-Zweiten Faktor einrichten (sofern
`MFA_STAFF_ENFORCEMENT` nicht `off` ist). Ist das Authenticator-Gerät weg, wurde das
Gerät getauscht, oder sind nach einer Rotation von `FIELD_ENCRYPTION_KEY` die
gespeicherten TOTP-Secrets nicht mehr entschlüsselbar, hilft nur der Break-glass-Reset
auf der Kommandozeile. Dafür gibt es bewusst **keinen** REST- oder MCP-Weg:
`MfaService.reset` verlangt weder TOTP-Code noch Passwort — über eine API exponiert
könnte jeder Aufrufer den zweiten Faktor eines fremden Kontos entfernen.

```bash
docker compose -f deploy/docker-compose.yml --project-directory . \
  exec backend python manage.py mfa_reset <username> --reason "<Grund>"
```

Was der Befehl in **einer** Transaktion tut:

1. löscht TOTP-Gerät **und** alle Recovery-Codes des Kontos (Audit-Eintrag
   `user.mfa_reset`),
2. stellt einen **einmalig verwendbaren** Enrollment-Grant aus (Audit-Eintrag
   `user.mfa_enroll_grant`). Dessen Laufzeit ist auf höchstens 24 h begrenzt
   (`MFA_ENROLL_GRANT_TTL_SECONDS`, Default 86400 s); pro Konto existiert höchstens ein
   gültiger Grant, ein älterer unbenutzter wird dabei als verbraucht markiert.

Der Grant ist das, was das erneute Einrichten unter `MFA_STAFF_ENFORCEMENT=required`
überhaupt erlaubt (Binding Decision ENT-E7 = A). Er wird deshalb immer mit
ausgestellt — ohne ihn bliebe das Konto ausgesperrt. Scheitert einer der beiden
Schritte, wird der andere mit zurückgerollt, das Konto behält also seinen bisherigen
Zustand.

- `--reason` ist **Pflicht** und darf nicht leer sein. Grund und Actor-Label
  (`mfa_reset (CLI)`) stehen in den Audit-Einträgen sowie im Log
  `reqogniloom.security` — dort ohne Secrets oder Codes.
- Unbekannter Benutzername oder leerer Grund → `CommandError` mit Exit-Code 1; ein
  ganz fehlendes `--reason` bricht schon die Argumentprüfung ab (Exit-Code 2). In
  beiden Fällen wird nichts geschrieben.
- Für ein Konto, das nie enrolled war, ist der Aufruf unschädlich und stellt trotzdem
  einen Grant aus.
- Nach stdout/stderr gehen nur Benutzername, Zähler (Gerät/Codes entfernt) und die
  Ablaufzeit des Grants — keine Secrets, TOTP- oder Recovery-Codes (durch Tests
  abgesichert).

**Ablauf für den Nutzer:** innerhalb der Grant-Laufzeit (≤ 24 h) neu einloggen und den
zweiten Faktor einrichten; mit dem ersten bestätigten Code wird der Grant verbraucht.
Verstreicht die Frist, ist ein erneuter `mfa_reset` nötig. Ein deaktiviertes Konto
(`is_active=False`) kann nicht enrollen, solange es nicht reaktiviert ist — der Befehl
weist auf stderr darauf hin.

**Notfall: Rotation von `FIELD_ENCRYPTION_KEY`.** Nach einer Rotation lassen sich
bereits gespeicherte TOTP-Secrets in der Regel nicht mehr entschlüsseln; die
Verifikation schlägt dann fail-closed fehl. Betroffene Staff-Konten einzeln
zurücksetzen:

```bash
for u in alice bob; do
  docker compose -f deploy/docker-compose.yml --project-directory . \
    exec backend python manage.py mfa_reset "$u" --reason "FIELD_ENCRYPTION_KEY rotated"
done
```

Reihenfolge: erst den Schlüssel rotieren und den Dienst neu starten, dann die
betroffenen Konten zurücksetzen — andernfalls könnte ein Konto vor der Rotation noch
ein Gerät mit dem alten Schlüssel ausstellen. Ob ein Konto betroffen ist, zeigt der
Login (die zweite Stufe schlägt fehl) bzw. das `reqogniloom.security`-Log; eine
pauschale Aussage „alle Konten sind betroffen" ist nicht belegt, also einzeln prüfen.

## 2FA: Umschalten auf `required`

`MFA_STAFF_ENFORCEMENT=required` ist ein **Cutover**, kein Konfigurationsdetail: Ab dem
Moment müssen alle Staff-Konten einen zweiten Faktor vorweisen. Bereits ausgestellte
Sessions tragen aber `amr=["pwd"]` — und dieses Claim steht nur im Token, nicht in der
Datenbank. Ein Passwort-only-Token lässt sich deshalb nicht nachträglich „upgraden".
Der Cutover invalidiert daher alle Staff-Sessions, damit sich jedes Konto **einmal** neu
und dabei mit Code anmeldet.

> **Reihenfolge ist bindend:** `required` niemals setzen, bevor der Cutover in dieser
> Deployment-Instanz gelaufen ist. Sonst sitzen alle Staff-Konten mit einer
> Passwort-only-Session in einer Policy fest, die der Login-Pfad nicht reparieren kann.

### 1. Enrollment aller Staff-Konten prüfen

Für jedes Staff-Konto einzeln den Status abfragen (der Endpoint beantwortet nur den
eigenen Zustand, es gibt bewusst keine „alle Konten"-Sicht):

```bash
curl -s -H "Authorization: Bearer <access-token-des-kontos>" \
  http://localhost:8001/api/v1/auth/mfa/status/
```

`enrolled: true` und `confirmed_at != null` bedeuten: das Konto hat einen bestätigten
zweiten Faktor. Der Cutover-Befehl (Schritt 2) listet dieselbe Information je Staff-Konto
(`mfa_enrolled`/`confirmed_at`), die aktive `enforcement`-Stufe und die Zahl
`unenrolled_staff`; steht die Stufe bereits auf `required` und ist ein Konto nicht
enrolled, warnt er namentlich. Ein Konto ohne Gerät vor dem Cutover zurücksetzen und neu
einrichten lassen: siehe Abschnitt
[„2FA: Gerät verloren / neues Staff-Konto"](#2fa-gerät-verloren--neues-staff-konto)
(`mfa_reset` stellt den Enrollment-Grant aus).

### 2. Dry-Run

```bash
docker compose -f deploy/docker-compose.yml --project-directory . \
  exec backend python manage.py mfa_enforce_cutover --dry-run
```

Der Dry-Run zählt nur und schreibt nichts: Staff-Konten, zu widerrufende
Refresh-Familien/Zeilen, zu löschende Django-Admin-Sessions und die nicht widerrufenen
API-Keys mit Staff-Owner (nur Metadaten, **kein** Key-Material). `--format json` liefert
dieselben Zähler maschinenlesbar.

### 3. Cutover ausführen

```bash
docker compose -f deploy/docker-compose.yml --project-directory . \
  exec backend python manage.py mfa_enforce_cutover
```

Was der Befehl tut:

1. widerruft je Tenant alle lebenden Refresh-Token-Familien von Staff-Usern
   (`is_staff or is_superuser`) mit Grund `mfa_cutover` — jedes betroffene Konto erhält
   einen Audit-Eintrag `user.mfa_cutover`,
2. löscht alle `django.contrib.sessions`-Zeilen, deren `_auth_user_id` ein Staff-User ist
   (der Cookie-Login des Django-Admins ist eine zweite Credential, die die
   Refresh-Token-Widerrufung nicht erreicht),
3. listet alle nicht widerrufenen API-Keys mit Staff-Owner auf, **ohne** sie zu widerrufen
   (ENT-E8 = A: Inventur plus `expires_at`-Pflicht für neue Staff-Keys). Für diese Keys
   jetzt ein Ablaufdatum setzen bzw. sie rotieren, solange der Owner noch eingeloggt ist,
4. schreibt je betroffenem Konto mit Tenant einen Audit-Eintrag und eine Summenzeile ins
   Log `reqogniloom.security` — ohne Token-, Session- oder Key-Material.

Der Befehl ist bewusst **nicht** über alle Tenants transaktional: ein Fehler in Tenant B
rollt die bereits widerrufenen Familien in Tenant A nicht zurück. Widerruf und Audit
**eines** Kontos teilen sich aber eine Transaktion — schlägt der Audit-Insert fehl, wird
der Widerruf dieses Kontos zurückgerollt. Scheitert ein Tenant, druckt der Befehl den
bereits erreichten Stand (inklusive `failures`) und beendet sich mit Exit-Code 1; der Lauf
ist idempotent und kann wiederholt werden.

### 4. Enforcement einschalten

```bash
# in .env: MFA_STAFF_ENFORCEMENT=required
make up
```

`make up` (nicht `docker compose restart`): ein reiner Restart liest die `.env` nicht neu,
die Änderung käme also nie im Container an.

### Restrisiko und Rückweg

- **Bereits ausgestellte Access-Tokens** werden vom Cutover nicht ungültig — sie laufen
  bis zu ihrem regulären Ablauf weiter (kurzlebig, `AUTH_JWT_TTL_SECONDS`). Der Cutover
  verhindert nur, dass daraus per Refresh eine neue Session wird.
- **Rückweg:** `MFA_STAFF_ENFORCEMENT=optional` in der `.env` setzen und erneut `make up`.
- **Rotation von `FIELD_ENCRYPTION_KEY`:** Nach einer Rotation sind gespeicherte
  TOTP-Secrets in der Regel nicht mehr entschlüsselbar. Dann **nicht** `required` setzen,
  bevor die betroffenen Staff-Konten einzeln per `mfa_reset` zurückgesetzt und neu
  enrolled sind — Details und Reihenfolge im Abschnitt
  [„2FA: Gerät verloren / neues Staff-Konto"](#2fa-gerät-verloren--neues-staff-konto).

## Admin-Passwort zurücksetzen (Passwort verloren)

Ab `1.8.0-beta.29` gibt es drei Wege, ein Passwort zu ändern — alle widerrufen die
**anderen** Sitzungen, die aktuelle bleibt gültig:

1. **Self-Service (UI):** Profil → Sicherheit → „Passwort ändern". Aktuelles Passwort
   plus neues Passwort (Djangos `AUTH_PASSWORD_VALIDATORS` greifen). Alle anderen
   Refresh-Sitzungen des Kontos werden serverseitig beendet.
2. **REST:** `POST /api/v1/auth/password/change/` mit
   `{"current_password": "...", "new_password": "..."}` → `204`.
   Nur aus einer interaktiven, passwortauthentifizierten Sitzung; ein API-Key erhält
   `403 PASSWORD_CHANGE_REQUIRES_INTERACTIVE_SESSION`. Ein reiner Bearer-Aufrufer ohne
   Refresh-Cookie invalidiert **alle** Sitzungen (der vorgelegte Access-Token läuft
   noch bis `AUTH_JWT_TTL_SECONDS` aus, danach gibt es kein Refresh mehr).
3. **Betreiber-Reset (Passwort komplett verloren):**

   ```bash
   # 1. neues Passwort out-of-band setzen (nicht auf der Kommandozeile übergeben!)
   SYSTEM_ADMIN_PASSWORD='<strong-password>' \
     docker compose -f deploy/docker-compose.yml --project-directory . \
       run --rm backend manage.py bootstrap_admin --reset-password
   # 2. Stack neu hochziehen, damit die Container die geänderte .env lesen
   docker compose -f deploy/docker-compose.yml --project-directory . up -d
   ```

   Der Reset schreibt das Passwort aus `SYSTEM_ADMIN_PASSWORD` und widerruft **alle**
   Refresh-Sitzungen des Kontos. Ohne `--reset-password` bleibt `bootstrap_admin`
   create-only — ein via UI geändertes Passwort wird bei jedem Neustart NICHT
   zurückgesetzt. Das Betreiber-Passwort ist bewusst von den Password-Validatoren
   ausgenommen (Disaster Recovery); nutzergetriebene Anlage und Self-Service-Änderung
   validieren.

## Required flag: `--project-directory .`

These compose files do **not** live in the repository root. Every direct `docker compose`
invocation against them MUST include `--project-directory .`, run from the repo root, in
addition to `-f`. Do not omit this flag — it is not optional convenience, it is required
for the stack to work correctly:

- Without it, Compose looks for `.env` relative to `deploy/` instead of the repo root, so none
  of your configured secrets/overrides are picked up.
- Without it, any relative bind-mount resolves relative to `deploy/` instead of the repo root, and
  the container either fails to start or mounts an empty/wrong directory. `docker-compose.yml` and
  `docker-compose.minimal.yml` themselves have none (every service runs a stock or published
  image, no repo files needed) — this only bites once you add `docker-compose.override.yml`
  (`./backend`, `./docs`, `./frontend`, for local hot-reload development).
- `deploy/docker-compose.override.yml` does **not** auto-merge the way a root-level
  `docker-compose.override.yml` would — Compose's automatic override discovery only triggers
  when both files sit in the same directory and no `-f` flag is passed. Once `-f` is used (which
  it must be here, since the files are not in the default location), the override has to be
  passed explicitly with its own `-f`, every time.

The canonical command shape is always:

```bash
docker compose -f deploy/docker-compose.yml [-f deploy/docker-compose.override.yml] [--profile honcho] --project-directory . <subcommand> [args...]
```

The repo-root `Makefile` wraps the common cases (`make up`, `make down`, `make minimal`,
`make minimal-down`, `make honcho`, `make build`) so day-to-day use does not require typing the
full invocation — but the flags above are what those targets expand to, and are required if you
call `docker compose` directly instead.

## Compose project name: pinned to `reqogniloom` (#2134)

Compose resolves the project name in this precedence: `-p` > `COMPOSE_PROJECT_NAME` (process env
or `.env`) > `name:` in the file > the checkout **directory basename**. Left alone, that made the
dev/minimal/wipe stacks depend on where the repo is cloned and on an exported
`COMPOSE_PROJECT_NAME` — and `make wipe` runs `down -v`, so an un-pinned name deleted the volumes
of whichever project it resolved to (a stack named `reqogniloom` running from a *different*
checkout was reconciled by a `make up` from here).

Both levels are pinned now:

- `make up`, `make down`, `make minimal`, `make minimal-down`, `make honcho`, `make qdrant`,
  `make qdrant-down` and `make wipe` pass `-p $(DEV_PROJECT)` (`reqogniloom` by default). `-p` is
  the only level above `COMPOSE_PROJECT_NAME`, so the exported variable has no effect on them.
  Compose interpolates `${COMPOSE_PROJECT_NAME}` from the *resolved* project name, so the dev
  override's locally built images (`reqogniloom-backend:dev` / `-frontend:dev`) keep matching
  their project (verified: exported `COMPOSE_PROJECT_NAME=eviscerate` + `-p reqogniloom` resolves
  to `reqogniloom` and `reqogniloom-backend:dev`).
- `deploy/docker-compose.yml`, `docker-compose.override.yml` and `docker-compose.minimal.yml`
  declare `name: reqogniloom` as the fallback for a direct `docker compose -f deploy/...` call that
  bypasses the Makefile. A `COMPOSE_PROJECT_NAME` in `.env` still outranks that fallback, which is
  exactly why the Makefile `-p` exists — do not rely on `name:` alone for `make wipe`.

A deliberate second checkout uses the explicit override knob, not the environment variable:

```bash
DEV_PROJECT=reqlo-second make up      # project reqlo-second, images reqlo-second-backend:dev
```

`COMPOSE_PROJECT_NAME` in `.env` is therefore inert for the make targets; keep it unset unless you
invoke `docker compose` directly.

## Full stack — step by step

1. From the repository root:
   ```bash
   cp .env.example .env
   ```
2. Running more than one instance on the same host (e.g. QS + PROD)? Set `BACKEND_PORT`/
   `FRONTEND_PORT` in `.env` to distinct values per instance — this is the exact class of
   collision that caused the 2026-08-31 incident that started this whole compose rework
   (see `docs/UMSETZUNGSPLAN_DOCKER-COMPOSE-2026-08-31.md`). Defaults: `8001`/`5173`.
3. Fill in the required secrets in `.env` — `SECRET_KEY`, `AUTH_JWT_SECRET`,
   `FIELD_ENCRYPTION_KEY`, `DB_PASSWORD`, `DB_APP_PASSWORD` have no default and the stack refuses
   to start without them. `SYSTEM_ADMIN_PASSWORD` is different: leaving it empty does **not**
   abort the stack, it only skips auto-provisioning the admin user (logged, not fatal — see
   `backend/application/self_init.py`); set it if you want an admin account created automatically
   on first start. (See `.env.example` for the full annotated list and generation commands.)
4. Start the stack:
   ```bash
   docker compose -f deploy/docker-compose.yml --project-directory . up -d
   ```
   For local development with hot-reload instead, use `make up` (equivalent to adding
   `-f deploy/docker-compose.override.yml` to the command above).
5. Wait for all services to report healthy:
   ```bash
   docker compose -f deploy/docker-compose.yml --project-directory . ps
   ```
6. Verify the backend is serving:
   ```bash
   curl http://localhost:8001/health/
   # → {"status": "ok", "checks": {"database": "ok"}, ...}
   ```

### Persisted state (named volumes)

Everything that outlives a container is a **named Docker volume** — `docker compose down`
(without `-v`) keeps them, `down -v` wipes the stack. Bind mounts are used only by the dev
override; the minimal stack declares the first two plus `backend_dr_backups`. Stopping a stack
that used profiles needs those profiles on `down` too — see the teardown section below.

| Volume | Mount | Holds |
|---|---|---|
| `postgres_data` | `postgres:/var/lib/postgresql/data` | the database |
| `redis_data` | `redis:/data` | the Celery queue + cache (AOF is on, so it must survive a recreate) |
| `postgres_backup_data` | `postgres-backup:/backups` | nightly `pg_dump` dumps (full stack only) |
| `backend_dr_backups` | `backend:/app/backups` | admin DR dumps (`admin.backup_create`) |
| `honcho_postgres_data`, `honcho_redis_data` | Honcho services | only with `--profile honcho` |
| `qdrant_data` | `qdrant:/qdrant/storage` | Qdrant vector index, only with the `qdrant` profile — **not** in the Postgres dump; regenerable from Postgres (see the Qdrant section) |

## Teardown and upgrades: include every profile you ever started

Profiles are opt-in at **start** time, and Compose only manages the containers whose profiles are
active in the *same* invocation. A plain `docker compose down` therefore leaves profiled containers
(`honcho`, `honcho-*`, `qdrant`) running — and `--remove-orphans` does **not** remove
them: they belong to the project, they are merely profiled. The result after a version upgrade is a
mixed stack in which the default services are recreated while a profiled container keeps running for
days (#1354).

Name the full profile set on `down` (run from the repository root):

```bash
docker compose -f deploy/docker-compose.yml --project-directory . \
  --profile honcho --profile qdrant down
```

`make down` does not activate profiles either; use the command above whenever a profile was ever
started.

**Alternative: pin the profile set for the whole session.** Export the same list so `up` and `down`
cannot disagree:

```bash
export COMPOSE_PROFILES=honcho,qdrant
docker compose -f deploy/docker-compose.yml --project-directory . up -d
docker compose -f deploy/docker-compose.yml --project-directory . down
```

**Warning: `-v` deletes data.** `down` alone keeps the named volumes listed above; adding `-v`
removes them — the database, the Celery queue, Honcho's memory and the Qdrant index. Use it only for
a deliberate reset, and use `make wipe`, not the raw Compose call:

```bash
# DESTRUCTIVE: one verified off-host backup, then down -v
make wipe CONFIRM=yes        # BACKUP_OFFHOST_DIR is taken from .env
```

`make wipe` refuses to run without `CONFIRM=yes`. It first runs the `postgres-backup` sidecar once
with the off-host overlay (`BACKUP_OFFHOST_DIR`, required — set it in `.env` or pass it on the
command line), then `deploy/check-offhost-backup.sh` verifies the newest
`reqogniloom_*.sql.gz` in that directory (younger than 5 minutes, non-empty, valid gzip, with a
`PostgreSQL database dump` header). Only when **both** steps succeed does it execute
`--profile honcho --profile qdrant down -v`. The `postgres_backup_data` volume is deleted by that
last step too, so a missing, stale or truncated off-host export aborts before anything is removed.

**Recommended upgrade sequence:** `down` with the full profile set → `docker compose pull` → `up -d`
with the same profile set. That guarantees no container from the previous release survives the
upgrade.

The minimal stack has no profile-gated services; the same rule applies with
`-f deploy/docker-compose.minimal.yml`.

## Minimal stack

Same sequence, different `-f` path:

```bash
docker compose -f deploy/docker-compose.minimal.yml --project-directory . up -d
docker compose -f deploy/docker-compose.minimal.yml --project-directory . ps
curl http://localhost:8001/health/
```

No Celery worker/beat, no backup sidecar, no Honcho. Async-task-dependent features (LLM
long-running calls, webhooks, GitHub sync, memory consolidation) silently enqueue and never run —
see the header comment in `docker-compose.minimal.yml` for the exact list.

## Optional: Honcho memory backend

Add `--profile honcho` to the full-stack command (not available on the minimal stack):

```bash
docker compose -f deploy/docker-compose.yml --project-directory . --profile honcho up -d
```

Then set `MEMORY_BACKEND=honcho` and `HONCHO_BASE_URL=http://honcho:8000` in `.env` and restart
`backend`/`celery`.

All three Honcho **runtime** services (`honcho`, `honcho-postgres`, `honcho-redis`) carry
`restart: unless-stopped` (#1249), so a crash or host reboot no longer leaves the memory
backend silently down while the stack still reports as started. The one-shot services
(`migrate`, `llm-preflight`, `honcho-migrate`) stay at Compose's default `no` on purpose — an
auto-restart would re-run migrations/preflight in a loop. The contract is regression-guarded by
`backend/memory/tests/test_honcho_deploy_contract.py`.

**Ollama keep-alive (G2.4, #1401):** when `EMBEDDING_PROVIDER=ollama`, `EMBEDDING_KEEP_ALIVE`
is sent with every embedding request (`"30m"` by default). Ollama unloads an idle model after
5 minutes, so without it the first embedding after a quiet period pays the model-load cost
again. Unset/empty leaves the field out and Ollama's own default applies.

Honcho needs a reachable OpenAI-compatible embedding endpoint before it can write memories.
There is **one** embedding configuration per deployment, not two. `HONCHO_EMBEDDING_MODEL` and
`HONCHO_EMBEDDING_VECTOR_DIMENSIONS` are **overrides**: unset, every Honcho service falls back to
the deployment-wide `EMBEDDING_MODEL_NAME` / `EMBEDDING_VECTOR_DIMENSIONS` that `backend`/`celery`
embed with, so switching the app's provider cannot silently leave Honcho at a different width. The
compose services read these four vars from `.env` (defaults shown, `${…:-${…:-…}}` = "Honcho
override, else deployment-wide EMBEDDING_*, else the literal default"). `honcho-migrate` and
`honcho` both use them for the embedding config, and `backend`/`celery` read the raw vars for the
`/health` `memory_backend` health probe (#911):

| Variable | Default | Notes |
|----------|---------|-------|
| `HONCHO_EMBEDDING_BASE_URL` | `http://host.docker.internal:11434/v1` | Includes the `/v1` suffix. Deliberately **not** derived from the app's settings — Honcho always needs `/v1` and the app has no embedding URL. Targets a host-run Ollama; `extra_hosts` maps `host.docker.internal` so it resolves on Linux too (built-in on Docker Desktop). Use `http://ollama:11434/v1` for an in-stack `ollama` service. |
| `HONCHO_EMBEDDING_MODEL` | *inherited from* `EMBEDDING_MODEL_NAME` (else `nomic-embed-text`) | Override only when Honcho must embed with a different model than the app. |
| `HONCHO_EMBEDDING_VECTOR_DIMENSIONS` | *inherited from* `EMBEDDING_VECTOR_DIMENSIONS` (else `768`) | Must match the model's output width — see the pitfall below. |
| `HONCHO_EMBEDDING_TRANSPORT` | `openai` | OpenAI-compatible transport. |

Without a reachable endpoint, Honcho cannot embed. Since #1823/#1824 that state is **degraded, not
down** — see the next subsection for exactly what each surface reports.

### Memory writes and readiness when the embedding provider is missing (#1823, #1824)

A Honcho deployment can be *half* available: the API answers (reads work, because the mirror rows live
in ReqogniLoom's own `mem_memory_entry` table) while its embedding endpoint is unreachable (writes
cannot be stored). The two failure modes are now kept apart instead of collapsing into "down":

| State | `POST …/memory/entries/` | `GET /health/` (`memory_backend`) | Memory response envelope |
|---|---|---|---|
| Honcho API unreachable | **503** `SERVICE_UNAVAILABLE` with `backend`/`ok:false`/`detail`/`degraded:true` | `error` → HTTP **503** (`dependency_down`) | `ok:false`, `degraded:true` |
| API reachable, embedding missing/unreachable | **503** `SERVICE_UNAVAILABLE`, `detail: "embedding_unavailable: …"` | **`ok`** → HTTP **200** | `ok:true`, `degraded:true`, `detail:"embedding_unavailable: …"` |
| Fully healthy | 201 | `ok` → HTTP 200 | `ok:true`, `degraded:false` |

Why the write is 503 and not 500: the raw SDK error (`ServerError`, `ConnectError`, timeout) is
translated at the backend boundary into `MemoryBackendUnavailableError`; REST answers 503 with the
same `backend`/`ok`/`detail`/`degraded` keys a read returns, MCP answers the tool-execution error
`SERVICE_UNAVAILABLE`. A client can therefore retry instead of treating it as a server defect.

Why readiness stays green when only the embedding endpoint is missing: an unreachable *API* is an
outage (503), but an API that answers and merely cannot embed never blocks a read, so failing the
container probe over it would restart-loop a working deployment. The degradation is still visible in
the memory envelope and in the admin health row (`detail: "embedding_unavailable: …"`,
`status: degraded`). If you need the container to go red in that case, run Honcho with a reachable
embedding endpoint — that is the actual misconfiguration.

**Latency:** the Honcho SDK client is built with `max_retries=0` (was the SDK default of 2). A failed
conclusion create used to cost ~38 s (3 × the server-side embedding timeout); one attempt keeps the
503 below ~13 s. Set `HONCHO_MAX_RETRIES` (integer, e.g. `1`) if your Honcho legitimately answers
transient 5xx — but note that a conclusion create is **not** idempotent, so a retry after a 5xx the
server did persist can duplicate the memory entry.

Switching `MEMORY_BACKEND` to `honcho` neither deletes nor migrates what is already stored: the
existing memory rows stay in Postgres' `mem_memory_entry` table untouched and simply stop being
read. Switch back to `pgvector` and they are visible again. Do not drop them to "clean up" — they
are the only copy of those memories.

**Embedding-dimension pitfall:** the resolved width (`HONCHO_EMBEDDING_VECTOR_DIMENSIONS`, else
`EMBEDDING_VECTOR_DIMENSIONS`) decides the width of Honcho's own pgvector columns. `alembic
upgrade head` alone would leave them at Honcho's baked-in default (`vector(1536)`), so the
`honcho-migrate` service runs Honcho's own
`scripts/configure_embeddings.py --yes` immediately afterwards — that step ALTERs the columns to
this value, and is a no-op when they already match. Set the variable correctly *before* the first
`--profile honcho` start against a fresh `honcho_postgres_data` volume: that is the supported,
data-preserving path. A later change is re-applied by the next `honcho-migrate` run as well, but
pgvector cannot cast between widths, so already-stored memory vectors at the old width cannot
survive a resize. See the `honcho`/`honcho-migrate` service comments in `docker-compose.yml`.

### Honcho engine modules (deriver, peer card, summary, dream, dialectic)

Honcho does its reasoning **server-side**: the Python SDK exposes no provider/model/API-key/base-URL
parameter at all, so which model these modules use is entirely the `honcho` container's business.
`docker-compose.yml` pins all five active modules to this project's `opencode_go` provider
(the deployment's `LLM_MODEL` on `https://opencode.ai/zen/go/v1`, reusing `LLM_API_KEY`; there is no
baked-in model fallback, #1736) and turns each on explicitly —
`DERIVER_ENABLED`, `PEER_CARD_ENABLED`, `SUMMARY_ENABLED`, `DREAM_ENABLED` (all default to `true`
upstream; pinned so they are visible and flippable). None of this runs unless the profile is started:

```bash
docker compose -f deploy/docker-compose.yml --project-directory . --profile honcho up -d
```

**Two things the pins alone do not buy you.**

**(a) The `x-opencode-session` header (#1051).** The Zen-Go endpoint rejects every server-side call
without it (`400 MissingSessionID`), so a pinned base URL is not enough — Dialectic answers HTTP 500
and every engine module dies in the background. Honcho's escape hatch is
`ModelConfig.provider_params["extra_headers"]`, which reaches the SDK as the `extra_headers` kwarg.
The variable names that requires contain a **dash**. An earlier note here attributed the shim to
Docker dropping dashed names — that is **false** for Docker 29.8.1 (#1187, from the #1153 spike):
`docker run -e`, `docker run --env-file`, Compose `environment:` and Compose `env_file:` all
preserve a name with a hyphen (verified by counting what arrives in the container). The nine
per-module variables are still *not* set literally — not because Docker would drop them, but to keep
a single source of truth for the session value and to stay portable to older Docker versions and
other runtimes. The `LLM_OPENCODE_SESSION` value is passed instead, and the `honcho` /
`honcho-deriver` entrypoints materialise all nine names at container start (Python's `os.environ`
accepts them; `sh`'s `export` does not). Set it in `.env` — required for `LLM_PROVIDER=opencode_go`
too, and enforced by the `llm-preflight` service (#1050).

**(b) A deriver process (#1052).** Those pins describe what the deriver, the summary job and the dream
job *should* use, but Honcho runs them in a **separate process** (`python -m src.deriver`; upstream's
`DeriverSettings.SCHEDULER` defaults to `deriver`, not `api`). The image's own entrypoint starts only
the API server, so the API alone never drains the queue: work units stay `processed = false` forever
and no `document_sources` are written — the derived memory layers never materialise while the pins
look configured. The `honcho-deriver` service runs it, sharing the API service's entire environment
from one YAML anchor (`x-honcho-env`) so the two halves cannot drift apart. Verify with:

```bash
docker compose -f deploy/docker-compose.yml --project-directory . --profile honcho logs honcho-deriver \
  | grep -E 'Running main loop|ReconcilerScheduler started'
```

**Failure mode when a module's model is left unpinned:** Honcho's built-in default for these modules
is `transport=openai, model=gpt-5.4-mini`, but the only key in the container is the `opencode_go` one
— not a real OpenAI key. An unpinned module therefore tries to authenticate against a model/endpoint
it cannot reach and fails in the background; memory **reads** keep working, so nothing surfaces in
ReqogniLoom's UI — the summary/dream job simply never lands. Pin `SUMMARY_MODEL_CONFIG__*`,
`DREAM_DEDUCTION_MODEL_CONFIG__*` and `DREAM_INDUCTION_MODEL_CONFIG__*` alongside the
deriver/dialectic block (see the `honcho` service comments; RFC #1002 finding F6).

**Pinned image (#1153, #1315).** Everything above only holds for the *verified* image. All three
services that run the Honcho image (`honcho`, `honcho-deriver`, `honcho-migrate`) are pinned to a
**stable release tag plus digest**:
`ghcr.io/plastic-labs/honcho:v3.3.0@sha256:5bb8cf7a60845e08f83fed66f01907afa0969dd1d02e414ed576102f3b12dfe8`.
The tag names the release that is running, the digest makes the bytes immutable, so neither a moved
`:latest` nor an untagged digest can silently change the image. For the failure mode, the recreate
command and the upgrade procedure, see `## Troubleshooting: Stale Honcho image (#1153)` below.

### Derivation visibility (`derivation_status`) and the Zen-Go quota dependency (#1155)

Everything above can fail **silently**: the API stays up, memory reads keep working, and yet the
Deriver never produces anything — the beta.18 symptom, where every document stayed `level="explicit"`
(0 derived artefacts) while the UI still showed "healthy". Since AP-B5.1 the Deriver's state is
reported machine-readably, independent of the read's own `degraded` flag. Two surfaces carry the
field, and they answer different questions:

- **per scope** — `memory.digest` (MCP) and `GET /api/v1/workspaces/<id>/memory/digest/` (REST, plus
  the artifact variant): `derivation_status` + `derived_count` describe *this* scope's deriver.
- **scope-less** — the memory response envelope (`memory.list` / `memory.query` / `memory.forget`
  over MCP, the REST memory endpoints, and the admin `memory` health row): only the *capability*
  answer, because that surface has no scope to probe.

| `derivation_status` | Meaning |
|---|---|
| `ok` | *Per scope:* this scope **has produced** derived output at some point (non-empty peer representation/card, or a conclusion at level `deductive`/`inductive`/`contradiction`). `derived_count` carries the exact count when the probe could bound it, else `null`. **`ok` does not mean "the deriver is currently healthy"** — read the quota limit below. |
| `none` | *Per scope:* probed cleanly — nothing derived (yet). Writes exist, but all are `explicit`. **Not** an outage. |
| `failed` | *Per scope:* demonstrable failure — Honcho's `queue_status` accounting shows units vanished without completing (`total > completed + in_progress + pending`), the #1052 class. This **outranks `ok`**: a Deriver that dies after having produced output reads `failed`, while the digest text still carries that output. |
| `unknown` | *Per scope:* engine unreachable (or scope rejected) — the state is not determinable, never collapsed into `none`. |
| `unsupported` | The active backend has no deriver at all (pgvector) — on both surfaces. On the scope-less envelope `honcho` answers `unknown` ("can derive, not probed here"); its per-scope truth appears only on a digest. |

**Quota limit of this signal (read this before trusting `ok`).** The dominant #1155 root cause is the
Zen-Go endpoint's rate limit (HTTP 429): the Deriver dies *server-side* and Honcho counts the affected
work units as processed. The SDK surface (verified against `honcho-ai==2.5.1`) exposes **no per-unit
error flag** and no last-error/last-run detail, so such a loss leaves **no accounting gap** and is
client-undetectable: a scope that had already derived something keeps reading `ok`, a scope without
any output reads `none` — neither reads `failed`. `failed` fires only on the provable gap. Therefore:

- digests persistently reporting `none` despite growing explicit writes → check the quota and the
  `honcho-deriver` logs (section (b) above);
- digests reporting `ok` while the derived artefact stops growing → same checks; `ok` is a
  *historical* statement about the scope, not a liveness probe of the deriver.

Both cases are the documented blind spot of a client-side view, not a backend bug.

### Honcho dialectic header: runtime backport of upstream #1441 (#1153, #1247)

`memory.ask` on `MEMORY_BACKEND=honcho` is answered by Honcho's **server-side** dialectic engine.
The operator's `provider_params.extra_headers.x-opencode-session` is correctly resolved inside the
pinned image, but v3.6.1 still drops it on the wire in the Dialectic/Complete path. Upstream
[PR #1441](https://github.com/plastic-labs/honcho/pull/1441) injects the header from the Honcho
conversation context right before the provider call; it is not in any release up to v3.6.1.

**Fix in this deployment:** both `honcho` and `honcho-deriver` mount `deploy/honcho-patch/`
read-only at `/tmp/honcho-patch` and their entrypoint shims run `apply_patch.py` *before*
`src.config` is imported. The script is idempotent and applies #1441 with exact, asserted
replacements, so a base-image change fails loudly. The vendor tag+digest pin stays unchanged; only
the container layer is patched. Verify with
`docker logs reqogniloom-honcho-1 2>&1 | grep honcho-patch` — expect
`upstream fix #1441 applied` (or `already applied` after a restart).

If `memory.ask` (or the dialectic endpoint) still returns HTTP 500 / `400 MissingSessionID`:

1. Check the `[honcho-patch]` startup log first. A missing mount is **fail-closed** since the
   audit fix: the container refuses to start with `FATAL: … apply_patch.py is missing`. A
   `partial patch across files` line means an interrupted earlier run — recreate the service
   (`docker compose up -d --force-recreate honcho honcho-deriver`) so the backport re-runs.
2. Run the pinned-image config-resolution spike (the command in
   `backend/memory/tests/test_honcho_deploy_contract.py::test_pinned_image_resolves_opencode_session_sdk_param`).
   It proves the nine names become `extra_headers`.
3. If both are green, escalate upstream. `memory.ask` keeps returning a **loud** `degraded: true`
   with a non-empty `detail`, never a silent empty answer.

The full deploy-runbook escalation is in
[`docs/DEPLOY_RUNBOOK.md`](../docs/DEPLOY_RUNBOOK.md) §3.1.

**#1153 / #1247.** #1153 was closed as fixed, but #1247 proved the defect persisted on the vendor
side; the runtime backport above closes it for this deployment. `backend/requirements.txt` and
`backend/requirements.lock` both pin `honcho-ai==2.9.0`, and the running `backend` image imports
exactly that (`importlib.metadata.version("honcho-ai")` inside the container); verify it on any
other deployment before diagnosing `memory.ask` — a stale image is the only way the two can
disagree.

### SDK vs HTTP: the v3.3.0 capability spike (T-A4-1)

Plan A's A4 follow-ups (dream scheduling, derived search, session summaries, scopes, webhooks) each
depend on *how* the capability is reachable, so this section fixes one path per capability before
any of them is implemented.

**Evidence base.** `honcho-ai==2.5.1` (the pin in both `requirements.txt` and `requirements.lock`,
and the version the `backend` image actually imports) introspected from its installed
`site-packages`, plus Honcho's official v3 API reference. **No call was made against a running
Honcho** — T-A4-1 must not depend on T1 — so every statement about *server* behaviour below is
"documented for v3", never "observed on the pinned `ghcr.io/plastic-labs/honcho:v3.3.0` image".
What that leaves unproven is listed at the end of this section.

**Call shape shared by every SDK surface below.** `Honcho(...)` binds one `workspace_id`, and the
first workspace-scoped call issues `POST /v3/workspaces {"id": …}` (get-or-create) once per client
instance. Failures arrive as SDK exceptions mapped from the HTTP status (`NotFoundError` 404,
`PermissionDeniedError` 403, `UnprocessableEntityError` 422, `ConflictError` 409, `RateLimitError`
429, `ServerError` 5xx); 429 and 500/502/503/504 are retried twice by the transport before raising.

| Capability | Path | Evidence | Note |
|---|---|---|---|
| `peer.search` | **SDK** — `Peer.search(query, filters=None, limit=10)` | `POST /v3/workspaces/{ws}/peers/{peer_id}/search`, body `{query, filters, limit}`; `200` → a bare array of `Message`, `422` on validation; `limit` is 1–100 | Returns **messages authored by that peer**, not conclusions — message-level recall, *not* the derived-fact read T-A4-3 needs, so `source="derived"` must keep using `peer.conclusions.query()` (already in use today) or `peer.context(search_query=…)`. **(Superseded by the implementation note below.)** `filters={"session_id": …}` narrows it to one session. |
| Workspace search | **SDK, but only with `scope=`** — `Honcho.search(query, filters=None, limit=10, scope=…)` | `POST /v3/workspaces/{ws}/search`, body `{query, filters, limit[, scope]}`; `200` → array of `Message`; `scope` restricts to that scope's member sessions and is fail-closed; mutually exclusive with a `session_id` filter | A workspace-wide (hence tenant-wide) call is **forbidden** by QR-S04. Usable only as a scope-narrowed read, i.e. behind the native-scopes flag (T-A4-6); otherwise the peer-scoped `peer.search` is the only admissible surface. |
| `peer.context` | **SDK** — `Peer.context(target=None, search_query=None, search_top_k=None, search_max_distance=None, include_most_frequent=None, max_conclusions=None)` | `GET /v3/workspaces/{ws}/peers/{peer_id}/context` with those as query parameters; `200` → `{peer_id, target_id, representation, peer_card}` | One round trip replaces `representation()` + `get_card()` (T-A4-4). **It has no `session` parameter**, so it is *not* a drop-in for today's session-scoped `peer.representation(session=…)`; the session-scoped equivalent is `Session.context(peer_target=…, limit_to_session=True)` (`GET …/sessions/{sid}/context`, `200`, `peer_representation`/`peer_card`). T-A4-4 must choose one deliberately — replacing the two calls silently would drop session scoping from the digest. |
| `session.summaries` | **SDK** — `Session.summaries()` → `SessionSummaries` | `GET /v3/workspaces/{ws}/sessions/{sid}/summaries`; `200` → `{id, short_summary, long_summary}`, each `{content, message_id, summary_type, created_at, token_count}` or `null` | Summaries are produced asynchronously and only appear once enough messages exist, so `null`/`null` is a clean empty answer, not a failure. The route documents **only `200` and `422`** — an unknown session does *not* document a `404`, so T-A4-5's "foreign or unknown session → 404" must be enforced in ReqogniLoom and never inferred from Honcho. |
| `schedule_dream` | **SDK** — `Honcho.schedule_dream(observer, session=None, observed=None)` | `POST /v3/workspaces/{ws}/schedule_dream`, body `{observer, observed, session_id, dream_type: "omni"}`; the SDK discards the response body, so success is `2xx` (OpenAPI: `204`), `422` on validation | The documented schema requires `observer` + `dream_type`, with `observed` defaulting to `observer`. Manual dreams bypass the threshold/cooldown but are still deduplicated per `(workspace, observer, observed)`, and they **only run if a deriver process is up** — which is why `honcho-deriver` is part of this stack. |
| Webhooks | **HTTP** (`httpx`) — the SDK has no webhook surface at all (`grep -i webhook` over the installed package: no match) | Register: `POST /v3/workspaces/{ws}/webhooks {"url": …}` → `200` existing / `201` created; list `GET …/webhooks` `200`; test emit `GET …/webhooks/test`; delete `DELETE …/webhooks/{endpoint_id}`. `409` over the per-workspace limit, `422` for a non-absolute URL or a private/loopback/link-local IP literal | Inbound: Honcho `POST`s `{type, data, timestamp}` (`queue.empty`, `test.event`) with `X-Honcho-Signature` = hex `HMAC-SHA256(raw body, WEBHOOK_SECRET)`; verify over the **raw bytes** in constant time. Delivery is best-effort with a 30 s timeout and **no retries**; it requires `WEBHOOK_SECRET` set server-side *and* a running deriver, while registration still succeeds when nothing will ever be delivered. |
| Scopes | **SDK** — `Honcho.scope(id, metadata=…)`, `Honcho.get_scope(id)`, `Honcho.scopes()`, `Scope.add_sessions` / `remove_session` / `sessions` / `status` | `POST …/scopes` get-or-create (`201` created / `200` existing); `GET …/scopes/{id}` (`404` → `NotFoundError` when it must not be created); `POST …/scopes/list`; `POST …/scopes/{id}/sessions` `{session_ids}` (≤100 per call, `404` if any session is missing); `DELETE …/scopes/{id}/sessions/{sid}`; `GET …/scopes/{id}/status` → per-session `{state: pending\|completed\|failed[, docs_copied]}` | Every scopes route — and every read that passes `scope` — **requires a workspace-level or admin key**; peer- and session-scoped keys are rejected with `401`, so the single per-tenant `HONCHO_API_KEY` this backend already uses must be workspace-scoped for T-A4-6. IDs are unprefixed, `^[a-zA-Z0-9_-]+$`, ≤506 chars, and `scope.` is reserved. A scope is a visibility boundary over sessions, **not an observer**: it is rejected in any `target`/observed position, including as a dream target. Membership changes copy `explicit` conclusions asynchronously rather than re-deriving them, so poll `status()` before reading a freshly backfilled scope. |

**What this means for the A4 follow-ups.** `consolidation` and `summaries` are reachable purely
through the SDK, as their capability flags anticipate. `search_derived` is *not* what `peer.search`
delivers (messages, not derived conclusions) and must not be built on the workspace-wide route
(QR-S04). **Superseded by the implementation note below:** T-A4-3 ships `source="derived"` on
`peer.search` after all, so the "not what `peer.search` delivers" sentence above no longer holds;
the QR-S04 workspace-wide prohibition still does. `webhooks` is the one capability with no SDK
surface, so it is a raw-HTTP integration in both directions. `peer.context` exists, but only the
`Session.context(peer_target=…)` variant preserves today's session scoping.

**Implementation note (T-A4-3, PR-A25).** `source="derived"` is implemented on `peer.search`, so its
honest name is *peer-scoped message-level recall*: it searches one peer (the requested, already
authorised scope) and drops every message whose `peer_id` is not that peer. It is not a derived-
conclusion read and it never calls the workspace-wide route. The two alternatives named in the spike
table above were rejected for that reason: `peer.conclusions.query()` *is* the `facts` read, so
routing `derived` through it would only relabel the same answer, and `peer.context(search_query=…)`
returns a peer representation, not a result set, so it cannot serve a search.

**Implementation note (T-A4-4, PR-A25).** The digest uses `peer.context()` for both fields, i.e.
peer-level rather than session-level. That is a deliberate no-op for this backend: one peer carries
exactly one stable session, so peer context and session context cover the same message set today
(see `_engine_digest_body`'s docstring for the trigger to revisit).

**What this spike does not prove.** No Honcho server was called, so the following is **unproven**
and belongs to the PR that first exercises the surface on a T1/deployment host:

- that the pinned **v3.3.0 image** serves every route above — the official reference never names a
  server release and is demonstrably ahead of `honcho-ai==2.5.1` (it documents `remove_sessions`
  and `dream_type: card_refresh`, neither of which the installed SDK has), so it is not proof for
  the image; only the SDK's own `routes.py` proves what the SDK *targets* (`/v3`);
- that `schedule_dream` is accepted by v3.3.0 (route plus the `dream_type: "omni"` payload) and
  that a scheduled dream actually lands;
- that webhook registration and `X-Honcho-Signature` delivery work against v3.3.0 — the documented
  API is explicitly unavailable on Honcho Cloud (`405`) and only self-hosted exposes it;
- whether the peer/workspace/session **search response envelope** is the bare array the SDK parses
  (`for item in data`) or the `{"items": […]}` object one of the two official pages shows — they
  disagree, and the SDK would raise a validation error on the object form;
- whether an unknown session on `…/summaries` answers `200` with nulls or `404`;
- any latency, rate-limit or quota behaviour, and the provider-side `x-opencode-session`
  constraint described above — that failure mode is deployment-bound, not SDK-bound.


## Memory backend capability matrix (#1251)

`MEMORY_BACKEND` picks the AI-memory store; the three implementations answer
different questions. This matrix is the single place that names what each backend
can and cannot do, so an `ask`/`digest` that "does nothing" can be read as intended
degradation rather than a bug:

| Backend (`MEMORY_BACKEND`) | Per-scope `derivation_status` | `memory.ask` | `memory.digest` | External dependency |
|---|---|---|---|---|
| `pgvector` (**default**) | `unsupported` — no deriver at all | **`ask_available = false`**: a defined degradation (`degraded: true`, empty `answer`), never an error | facts-based digest; `derivation_status: "unsupported"`, `derived_count: null` | none beyond Postgres/pgvector |
| `honcho` (optional `honcho` profile) | `ok` / `none` / `failed` / `unknown` — the Deriver probe | **`ask_available = true`**: answered by the server-side dialectic engine (`peer.chat`, scoped to the session); `degraded: false` on success, `degraded: true` on engine/transport failure | deriver-backed digest with `derivation_status` + `derived_count` | Honcho server (`HONCHO_BASE_URL`) **plus** an external LLM (Zen-Go) and an embedding endpoint |
| `qdrant` (optional `qdrant` profile) | `unsupported` — no deriver | **`ask_available = false`**: **always** `degraded: true` with `detail: "no dialectic engine"` | facts-based digest; `derivation_status: "unsupported"` | Qdrant service (`QDRANT_BASE_URL`); **no auto-fallback** to pgvector (ADR-020 §4) |

The scope-less capability that rides the memory response envelope
(`memory.list`/`memory.query`/`memory.forget`, the admin health row) has no scope
to probe, so it reports only the capability: `unsupported` for `pgvector` and
`qdrant`, `unknown` for `honcho` ("can derive, not probed here").

### LLM capability IDs are not MCP tool names (#1251)

The four names in `LLM_CAPABILITIES` (`.env.example`) are **LLM capability IDs**,
gating the AI-provider router — they are **not** MCP tool names, even where they
look like one. This distinction is the source of the "`check_consistency` tool is
missing" confusion:

| LLM capability ID (`LLM_CAPABILITIES`) | Dispatch | MCP tool(s) that drive it |
|---|---|---|
| `validate_artifact` | sync | `requirement.validate` |
| `decompose_requirement` | async (Celery) | `requirement.decompose` |
| `check_consistency` | async (Celery) | `requirement.check_consistency` (+ `requirement.check_consistency_status`) |
| `derive_requirements` | async (Celery) | *(legacy)* — no active tool: today's derivation tools (`needs.derive_requirements`, `ai_derivation.derive_requirements_from_need`) go through the `ai_derivation` service, which routes **outside** `CapabilityRouter` and is therefore **not** gated by `LLM_CAPABILITIES` |

A capability that is gated off answers the distinct error code
`LLM_CAPABILITY_DISABLED` with "Set `LLM_CAPABILITIES` to include it" — it is
**not** an unknown tool (`UNKNOWN_TOOL`). The canonical MCP tool list is
`docs/agent-templates/tool-manifest.json`; the full reference is
[`docs/api/MCP-SURFACE.md`](../docs/api/MCP-SURFACE.md) §4 and §8.

## Optional: Qdrant vector backend (ADR-020)

`pgvector` remains the **default** memory backend; Qdrant is an opt-in second operating mode, only
available on the full stack (the minimal stack stays pgvector-only). Add `--profile qdrant`:

> **Pinned.** The `qdrant` service runs `qdrant/qdrant:v1.19.2@sha256:b7b0444c…` (tag + manifest-list
> digest, [rule above](#base-images-are-pinned-tag--digest-1391)) — the index layout and the payload
> format are part of what the backend talks to, so a moving `v1.19.2` tag is not acceptable here.

```bash
docker compose -f deploy/docker-compose.yml --project-directory . --profile qdrant up -d
# or the wrapper: make qdrant
```

Then set these in `.env` (not committed) and **recreate** `backend`/`celery` (`up -d`, not
`restart` — `env_file` is read at container creation):

```bash
MEMORY_BACKEND=qdrant
QDRANT_BASE_URL=http://qdrant:6333
```

`QDRANT_BASE_URL` reaches the app the same way `HONCHO_BASE_URL` does: through `env_file: .env`.
The compose file injects nothing into `backend`/`celery` itself.

The service is **internal-only** — no host port is published; see *Operating requirement (QR-S23)*
below for the exact endpoints and the debug-bind rule.

**Multi-tenant security — set an API key.** With `QDRANT_API_KEY` empty, Qdrant is an
**unauthenticated** store. That is acceptable only when a single app/tenant talks to it on an
isolated network. As soon as **more than one tenant shares a Qdrant instance** — the normal case
here, where tenant isolation is a first-class guarantee (ADR-03) — an API key is **required**: set
`QDRANT_API_KEY` (and the matching `QDRANT__SERVICE__API_KEY` on the `qdrant` service) so the store
can tell callers apart.

| Variable | Default | Notes |
|----------|---------|-------|
| `QDRANT_BASE_URL` | *(empty)* — set `http://qdrant:6333` | Internal HTTP/REST endpoint. |
| `QDRANT_API_KEY` | *(empty)* | Only if Qdrant's API-key check is enabled; empty = no auth — acceptable **only** on a non-production deployment. Required in **any** production deployment with the artifact selector set (`memory.W003` is selector ∧ production, independent of the tenant count — see the security note above). The gate does **not** cover a memory-only Qdrant (`MEMORY_BACKEND=qdrant` with the artifact selector off), so set the key there too. Must match `QDRANT__SERVICE__API_KEY` on the `qdrant` service. |
| `QDRANT_TIMEOUT` | `5` | Seconds (matches `DEFAULT_QDRANT_TIMEOUT` in `persistence/qdrant_config.py`). |
| `QDRANT_DISTANCE` | `cosine` | Same metric as pgvector's `vector_cosine_ops`; `dot`/`euclid` are deliberate exceptions. |
| `QDRANT_COLLECTION_PREFIX` | `reqlo` | One collection per workspace/scope, in two separate families. **AI-memory** (`QdrantMemoryBackend`): `<prefix>_<tenant>_<workspace>`, `<prefix>_<tenant>_user`, and the legacy unversioned `<prefix>_<tenant>_<workspace>_artifacts`. **Artifact port** (`ARTIFACT_VECTOR_BACKEND=qdrant`): `<prefix>_<tenant>_<workspace>_artifacts_v2`, read through the stable `<prefix>_<tenant>_<workspace>_artifacts_live` alias. |
| `QDRANT_HNSW_M` / `QDRANT_HNSW_EF_CONSTRUCT` | `16` / `64` | Mirror the pgvector HNSW index already shipped (`memory/models.py`). |
| `QDRANT_PREFER_GRPC` | `false` | `true` uses the gRPC port `6334`. |

**Embedding-dimension pitfall — there is no `QDRANT_VECTOR_DIMENSIONS`.** The width is deliberately
**not** a separate setting: Qdrant collections are created at `EMBEDDING_VECTOR_DIMENSIONS` (the
single source of truth for every embedding column — see *Optional: switch the embedding provider
(and resize the schema)* below). A second, independent dimension variable could silently disagree
with the model's actual output width, so a drift must fail loud instead. Change the provider and its
width **together**, then rebuild the Qdrant collections at the new width (the index is regenerable —
see the backup note).

**No automatic fallback.** If `MEMORY_BACKEND=qdrant` is set and Qdrant is unreachable, memory is
reported **degraded** — it does **not** silently fall back to pgvector (ADR-020 §4). A silent
fallback would return stale or empty results and hide the outage. Switch back with
`MEMORY_BACKEND=pgvector` in `.env` and recreate `backend`/`celery`; the pgvector data was never
touched.

### Artifact vector search (`ARTIFACT_VECTOR_BACKEND`, ADR-020 V2)

`MEMORY_BACKEND` governs only the **AI memory** store. **Artifact** ANN search — semantic search over
Requirements/TraceLinks/ICDs and the `find_similar_*` helpers — is a **separate** port that switches
to Qdrant only through an explicit second selector:

| Variable | Default | Notes |
|----------|---------|-------|
| `ARTIFACT_VECTOR_BACKEND` | `pgvector` | Artifact vector store: `pgvector` \| `qdrant`. Independent of `MEMORY_BACKEND` — the artifact store is never switched as a side effect of another knob (ADR-020 §4). |
| `QDRANT_QUANTIZATION` | `int8` | **Artifact v2 collections only**: `int8` \| `none` (also `off`, `false`, `0`, `no`). Creation-time only — a change needs `index_artifact_vectors --recreate`. See [quantization and RAM](#quantization-and-ram). |

Leave it at `pgvector` (the default) unless the artifact index on the **target system** has
actually been built. The Qdrant artifact adapter, the backfill command and the index hooks exist,
but a deployment's per-workspace `<prefix>_<tenant>_<workspace>_artifacts_v2` collections start
empty: semantic search there returns no hits until they are populated.

**Rollout rule (QR-T16).** Enable `ARTIFACT_VECTOR_BACKEND=qdrant` on a target system only after
`python manage.py index_artifact_vectors` has run **there** and reported `failed:0`, and the
artifact index hooks are active (i.e. the deployment carrying them is already live). Until then
the default stays `pgvector`: a Qdrant store switched on before its backfill answers semantic
search from an empty collection, which looks like "no results" rather than like an error.

Selecting `qdrant` requires **all** of: the explicit `ARTIFACT_VECTOR_BACKEND=qdrant` (or the same
value stored through the Admin UI — see below), an importable `qdrant_client` package, and a
configured `QDRANT_BASE_URL`. If any condition is missing the artifact port stays on pgvector — it
never switches implicitly. The selection is deliberately **independent of `MEMORY_BACKEND`**: that
knob governs the AI-memory store only, so an artifact Qdrant store can serve in front of a Honcho or
pgvector memory backend.

**Admin UI equivalent (ADR-020 extension).** *System Settings → Vektorstore* exposes the artifact
selector and every `QDRANT_*` field for this store (base URL, collection prefix, distance, timeout,
HNSW, gRPC, quantization, API key) plus the effective-vs-requested diagnostic. A stored value
overrides the environment variable; *Reset to environment* clears it. The store is backed by its own
singleton (`persist_system_artifact_vector_settings`), so a write there never changes the memory
backend — and the memory settings page never changes the artifact store. Writes require a Django
superuser, mirroring `/system/memory-settings/`. The index itself is still built with
`manage.py index_artifact_vectors`; the UI shows the selection, not a reindex trigger.

**The key requirement applies to the artifact store too.** This port puts **tenant artifact
vectors** into Qdrant, so `QDRANT_API_KEY` (plus the matching `QDRANT__SERVICE__API_KEY` on the
`qdrant` service) is **required in any production deployment once this selector is set**. The
`memory.W003` gate is the conjunction `ARTIFACT_VECTOR_BACKEND=qdrant` ∧ production (`DJANGO_ENV`
is not a declared non-production value) ∧ no key resolves — it is **not** conditioned on the tenant
count, so a single-tenant production deployment is covered too. The gate holds even when
`MEMORY_BACKEND` is *not* `qdrant` (T-A2-1 decoupled the two selectors). Without it, a production
deployment **warns** — `memory.W003` from `manage.py check` (and therefore from `migrate`, which
runs the checks) — and `/health/?verbose=1` publishes
`advisory.qdrant_api_key=missing` plus `advisory.qdrant_api_key_missing=true`. It is a warning, not
a failure: neither `check` nor `migrate` aborts, and the service still serves. The two **advisory
keys** are `?verbose=1`-only so an anonymous caller is not handed the store's posture; the **warning
text** is unconditional, because that is what a plain `/health/` poll must carry. `/health*` is
therefore not internet-reachable — it is a probe for the compose network, and this split is
deliberate.

**Operating requirement (QR-S23).** Production therefore requires `QDRANT_API_KEY` (with the same
value as `QDRANT__SERVICE__API_KEY`, or the client gets 401) and, when Honcho is the memory backend,
`HONCHO_API_KEY`. **Do not conflate the two services' reachability** — they differ:

* **Qdrant publishes no host port.** It is reachable only on the compose network as
  `qdrant:6333` (REST) / `qdrant:6334` (gRPC). A local debugging bind must be `127.0.0.1`-only and
  must ship together with an API key.
* **Honcho *is* published, loopback-only, and ships unauthenticated.** `127.0.0.1:8010:8000` is the
  shipped default (`deploy/docker-compose.yml:1336-1337`) and `AUTH_USE_AUTH: "false"` ships with it
  (`deploy/docker-compose.yml:86`). The loopback bind keeps the port off the network, not off the
  host: anything that can reach `127.0.0.1:8010` talks to an unauthenticated memory service. Set
  `AUTH_USE_AUTH=true` plus a real key before using it beyond a single-developer local stack, and
  set `HONCHO_API_KEY` to a token that the auth-enabled Honcho server then accepts — the compose
  file wires no server-side counterpart variable, so the app's client bearer token must match
  whatever the server is configured with.

**What an unauthenticated Qdrant means.** With `QDRANT__SERVICE__API_KEY` empty the compose network
is the only boundary: every container on it can enumerate every collection
(`GET /collections`), read and delete every tenant's vectors
(`POST /collections/{collection}/points/delete`) and create, download and delete snapshots
(`/collections/{collection}/snapshots`, `/snapshots`) — i.e. read the tenant artifact corpus out of
the store and destroy it. Checked against the pinned image: with the key set, those same requests
answer **401**; keyless, they answer **200**.

**Similarity endpoints (workspace-scoped, T-A2-8).** `find_similar_trace_links` and
`find_similar_icds` address their source's workspace: with a scope they use the workspace alias,
without one they fall back to pgvector with `degraded_reason="no_workspace_scope"` instead of
failing. Neither ever scans another workspace's collection. See
[what is degraded](#what-is-degraded-while-the-artifact-backend-is-qdrant) below.

**Backup / restore of the Qdrant index.** The Postgres sidecar (ADR-012, `postgres_backup_data`)
does **not** cover `qdrant_data` — the vector index is a separate named volume and is **not** in the
`pg_dump`. That is acceptable because it is **regenerable**: Postgres (`mem_memory_entry` /
`pl_requirement` / `pl_tracelink` / `icd_icd`) stays the source of truth and Qdrant holds only
vectors plus a payload. The **point id** differs per family: it is `MemoryEntry.id` in the memory
collections, but the **entity UUID** (`Requirement.id` / `TraceLink.id` / `Icd.id`) in the artifact
`..._artifacts_v2` points, whose payload also carries `tenant_id`, `workspace_id` and `entity_type`.
After a restore or a rebuild, reconcile and reindex:

```bash
# READ-ONLY drift report: canonical Postgres rows vs. the external Qdrant points
docker compose -f deploy/docker-compose.yml --project-directory . \
  exec backend python manage.py memory_reconcile

# Re-generate the vectors from the canonical rows (reindex/backfill path)
docker compose -f deploy/docker-compose.yml --project-directory . \
  exec backend python manage.py backfill_embeddings
```

The ADR-012 gates (`deploy/verify-restore.sh`, `deploy/verify-backup-command.sh`) prove the
**Postgres** side and do **not** apply to the Qdrant volume; a genuine volume snapshot would be a
separate, deliberate operation (stop `qdrant`, then copy `qdrant_data` with the usual volume
tooling).

#### Snapshots of the artifact collections

A snapshot is the cheap way back: a rebuild re-walks every canonical row of the tenant and re-upserts
its point (a row whose stored pgvector column already matches the active embedding model costs no
embedding call — the indexer reuses it), while a restore is a single copy. Qdrant publishes no host
port and its image bundles no HTTP client, so every call goes through a container — the `backend`
image ships `curl` and already has `QDRANT_BASE_URL` / `QDRANT_API_KEY` from `env_file: .env`.

*Discover the concrete collection names.* `<prefix>` is `QDRANT_COLLECTION_PREFIX` (default `reqlo`)
and the tenant/workspace segments are the raw UUIDs, so list them instead of guessing:

```bash
docker compose -f deploy/docker-compose.yml --project-directory . exec backend sh -c \
  'curl -fsS -H "api-key: $QDRANT_API_KEY" "$QDRANT_BASE_URL/collections"'
# {"result":{"collections":[{"name":"reqlo_<tenant>_<workspace>_artifacts_v2"}]},"status":"ok"}

docker compose -f deploy/docker-compose.yml --project-directory . exec backend sh -c \
  'curl -fsS -H "api-key: $QDRANT_API_KEY" "$QDRANT_BASE_URL/aliases"'
# {"result":{"aliases":[{"alias_name":"reqlo_<tenant>_<workspace>_artifacts_live",
#                        "collection_name":"reqlo_<tenant>_<workspace>_artifacts_v2"}]},"status":"ok"}
```

A key that exists **only** in `SystemMemorySettings.qdrant_api_key` is not exported into the
container env, so `$QDRANT_API_KEY` is empty there. Never type it into the command line: an argument
is kept in shell history and stays visible in `ps` output to every local user (CWE-214). Read it
without echo and forward the *variable* instead — `exec -e QDRANT_API_KEY` copies it from this shell
into the container, so the value never becomes argv, and only the container's `sh` expands
`-H "api-key: $QDRANT_API_KEY"`:

```bash
# Prompts without echo; `-s` keeps the key out of the terminal and out of history.
read -rs QDRANT_API_KEY && export QDRANT_API_KEY
```

The same `-e QDRANT_API_KEY` applies to every `curl` call below that reads the variable.

```bash
# One snapshot per collection. Address the CONCRETE collection: an alias resolves, but the file
# then lands under the resolved name while an empty <alias> directory is left behind.
docker compose -f deploy/docker-compose.yml --project-directory . \
  exec -e QDRANT_API_KEY backend sh -c \
  'curl -fsS -X POST -H "api-key: $QDRANT_API_KEY" \
   "$QDRANT_BASE_URL/collections/<prefix>_<tenant>_<workspace>_artifacts_v2/snapshots?wait=true"'

# List / download / delete (name from the POST response, "result.name")
docker compose -f deploy/docker-compose.yml --project-directory . \
  exec -e QDRANT_API_KEY backend sh -c \
  'curl -fsS -H "api-key: $QDRANT_API_KEY" \
   "$QDRANT_BASE_URL/collections/<collection>/snapshots"'
# GET .../collections/<collection>/snapshots/<name>  -> the .snapshot file (200)
# DELETE .../collections/<collection>/snapshots/<name>
```

*Where the files land.* `/qdrant/snapshots/<collection>/<name>.snapshot` plus a
`.snapshot.checksum` sidecar inside the **qdrant container**. Only `/qdrant/storage` is the
`qdrant_data` volume, so `/qdrant/snapshots` lives in the container's writable layer and is **lost
on `docker compose up -d --force-recreate qdrant`**, a re-pull or a volume prune. Copy it out (or
stream it with the `GET .../snapshots/<name>` route) before you touch the container:

```bash
# NEVER into the checkout: a snapshot is a full copy of the tenant index (vectors
# plus the tenant_id / workspace_id / entity_id payload), i.e. tenant data.
# Treat it like a database dump: keep it outside the repository, restrict access.
# 700/600 on purpose: /var/tmp is world-writable and survives a reboot, so a
# default-mode copy (directory 1777, file 0644) would be readable by every local
# user. `install -d -m 700` also tightens a directory an earlier copy created.
install -d -m 700 /var/tmp/reqlo-snapshots
docker compose -f deploy/docker-compose.yml --project-directory . \
  cp qdrant:/qdrant/snapshots/<collection>/<name>.snapshot /var/tmp/reqlo-snapshots/
chmod 600 /var/tmp/reqlo-snapshots/<name>.snapshot
```

The host copy is a staging point only: move it encrypted to off-box storage, and delete it from
`/var/tmp` as soon as the restore (or the verification that it restores) is done.

*Retention.* Qdrant never prunes snapshots: each one is a full copy of the collection's storage
(segments plus payload), so they cost on the order of the collection itself and accumulate until
deleted — nobody deletes them for you. Delete the ones you have copied off-box, and keep at most one
on-container copy. A full-storage snapshot (`POST /snapshots`, file
`/qdrant/snapshots/full-snapshot-<timestamp>.snapshot`) also exists, but it contains **all tenants'
vectors in one file** — it is a whole-instance backup, **not** a per-tenant one, so it cannot be
handed to a single tenant's operator or restored into a shared instance without leaking one
tenant's data into another. The pinned `v1.19.2` build also exposes **no HTTP restore route for it**
(`/snapshots/recover` answers 404) — the restorable unit is the **per-collection** snapshot.

*Restore* (one collection, verified on the pinned image; `priority=snapshot` replaces the local
points with the snapshot's, so it is also the way to roll a collection back in place):

```bash
# 1. In place, from a file already inside the qdrant container (file:// URI).
#    -f makes curl exit non-zero on 401/404, so a rejected restore cannot print
#    an error body and still look successful.
docker compose -f deploy/docker-compose.yml --project-directory . exec backend sh -c \
  'curl -fsS -X PUT -H "api-key: $QDRANT_API_KEY" -H "Content-Type: application/json" \
   "$QDRANT_BASE_URL/collections/<collection>/snapshots/recover" \
   -d "{\"location\": \"file:///qdrant/snapshots/<collection>/<name>.snapshot\", \"priority\": \"snapshot\"}"'

# 2. From a file on the host: upload it (multipart, field name "snapshot").
#    -T keeps stdin attached so curl reads the `-F "snapshot=@-"` part; without
#    it Compose allocates a TTY and the upload hangs.
docker compose -f deploy/docker-compose.yml --project-directory . exec -T backend sh -c \
  'curl -fsS -X POST -H "api-key: $QDRANT_API_KEY" \
   "$QDRANT_BASE_URL/collections/<collection>/snapshots/upload?priority=snapshot" \
   -F "snapshot=@-"' < /var/tmp/reqlo-snapshots/<name>.snapshot
```

*Read window.* While a `recover` with `priority=snapshot` runs, the collection answers partially or
empty — and the `..._artifacts_live` alias still points at it, so readers see that immediately. Do
not run a restore under live search traffic: set `ARTIFACT_VECTOR_BACKEND=pgvector` and recreate
`backend`/`celery` (or stop traffic) first, restore, then switch back and re-verify with `/health/`.

*Name it right.* `snapshots/upload` **creates** a collection that does not exist yet, so a typo in
`<collection>` silently produces a new, empty, unread collection instead of an error — confirm the
target with `GET /aliases` afterwards. Keep the `_artifacts_v2` suffix on any restored collection:
the health probe matches that suffix, and a collection restored under any other name reads as
`collections=0` in `advisory.qdrant_artifact_points`.

#### Rebuilding the artifact index (`index_artifact_vectors`)

`python manage.py index_artifact_vectors` is the only supported way to build (or rebuild) the
artifact vectors: it re-embeds from the canonical Postgres rows and upserts into the **concrete**
`..._artifacts_v2` collection (`backend/application/artifact_indexer.py:222-225` builds the name,
`:294-301` upserts it) — only *readers* go through the `..._artifacts_live` alias
(`backend/application/vector_port.py:723-737`). It runs against the configured Qdrant **regardless
of `ARTIFACT_VECTOR_BACKEND`** (the selector decides the read path and the live index hooks, not
this explicit backfill command), so a backfill or rebuild never needs the selector flipped — and
therefore never exposes a half-built index to search.

```bash
# 1. Cost report. Writes nothing — not even the collection — and reports embed_calls per tenant.
docker compose -f deploy/docker-compose.yml --project-directory . exec backend \
  python manage.py index_artifact_vectors --tenant <tenant-uuid> --dry-run

# 2. Real run. --workspace scopes it to one workspace of that tenant; the rate limit keeps the
#    embedding provider inside its quota (0 disables throttling).
docker compose -f deploy/docker-compose.yml --project-directory . exec backend \
  python manage.py index_artifact_vectors --tenant <tenant-uuid> \
  --max-embeds-per-minute 120

# 3. Verify: the per-tenant report must show "failed": 0 for every type, and the command must
#    exit 0 (a run with failures still prints its report and then exits non-zero).
```

The report is JSON Lines, one object per tenant:
`{"tenant": ..., "by_type": {"Requirement": {"upserted": N, "skipped": M, "failed": 0}, ...},
"failures": {"<reason>": N}, "embed_calls": K, "duration_s": S}`. `failed: 0` in every `by_type`
entry is the gate from the rollout rule above; the per-tenant figure is the **sum of that report's
`upserted` values**. `/health/`'s `advisory.qdrant_artifact_points` is *not* per-tenant: it
aggregates **every** `*_artifacts_v2` collection of the whole Qdrant instance — all tenants and
workspaces — so read it as "is the corpus non-empty", not as this run's result.

`--recreate` is **destructive and never implicit**:

* it requires `--tenant` (a tenant is never guessed), refuses to run together with `--dry-run`,
  and refuses a `--workspace` that is not in that tenant (`CommandError`, exit non-zero) — the
  blast radius can never span tenants and an empty rebuild can never be mistaken for a success;
* it **deletes** each in-scope `..._artifacts_v2` collection and its `..._artifacts_live` alias,
  then re-provisions an empty collection, and only the same run rebuilds the vectors. An aborted
  `--recreate` therefore leaves an **empty** collection behind: re-run without `--recreate`, or
  restore a snapshot.

Use it for an index that is known-bad, a quantization change, or a payload change that cannot be
expressed through the collection version. Bumping `ARTIFACT_COLLECTION_VERSION` already changes the
collection name (`..._artifacts_v3`) and needs **no** `--recreate`; only a change that keeps the same
versioned name (new payload field, new vector config) does. Budget the dry run's `embed_calls` and
take a snapshot first.

#### Rolling back a bad v2 build

Readers never address `..._artifacts_v2` directly; the port reads the stable `..._artifacts_live`
alias. That splits the rollback into two cases:

* **Code revert is enough** when the defect is in the query/projection layer: set
  `ARTIFACT_VECTOR_BACKEND=pgvector` and recreate `backend`/`celery`. Nothing *reads* the artifact
  family while the selector says pgvector — the query port and the outbox index hooks are both
  behind it — so the collections keep their vectors and no data is lost. Writes still happen if
  someone runs `index_artifact_vectors` (that command always talks to Qdrant, by design); don't run
  one during a rollback. Artifact writes made while the selector is off are not indexed, so re-run
  the backfill before switching back on.
* **Repoint or restore the data** when the *build* is bad. Either restore a snapshot over the live
  collection (`PUT .../snapshots/recover` with `priority: snapshot`, above — selector off or traffic
  stopped, per the read window above — no alias move needed and the durable option), or restore it
  under another name and move the alias in **one** call, which deletes and creates in the same
  request (no window in which readers see no alias):

```bash
# ONE request, so readers never see an alias-less window. -f makes curl exit non-zero on 4xx,
# so a rejected update_collection_aliases cannot print an error body and still look successful.
docker compose -f deploy/docker-compose.yml --project-directory . exec backend sh -c \
  'curl -fsS -X POST -H "api-key: $QDRANT_API_KEY" -H "Content-Type: application/json" \
   "$QDRANT_BASE_URL/collections/aliases" \
   -d "{\"actions\": [{\"delete_alias\": {\"alias_name\": \"<prefix>_<tenant>_<workspace>_artifacts_live\"}}, {\"create_alias\": {\"collection_name\": \"<restored-collection>\", \"alias_name\": \"<prefix>_<tenant>_<workspace>_artifacts_live\"}}]}"'

# current target of every alias
docker compose -f deploy/docker-compose.yml --project-directory . exec backend sh -c \
  'curl -fsS -H "api-key: $QDRANT_API_KEY" "$QDRANT_BASE_URL/aliases"'
```

**The alias move is not durable across a backfill.** `ensure_artifact_collection`
(`backend/application/artifact_vector_store.py:160-190,299`) re-points `..._artifacts_live` at the
concrete `..._artifacts_v2` collection on *every* run — including a plain `index_artifact_vectors`
without `--recreate` — so any later run silently undoes an alias move made during a rollback and
readers go back to the bad build. If the rollback must survive a backfill, use the in-place
`PUT .../snapshots/recover` instead. In both cases the restored collection must keep the
`_artifacts_v2` suffix, otherwise `/health/` no longer counts it (see *Name it right* above).

#### Quantization and RAM

The v2 collections are created with **int8 scalar quantization** (`quantile=0.99`,
`always_ram=true`): the float32 vectors stay on disk and only the int8 approximation is kept in RAM,
i.e. about **a quarter** of the vector RAM the raw corpus would need, at the price of approximate
(denormalized) scores.

| `QDRANT_QUANTIZATION` | Effect |
|-----------------------|--------|
| `int8` (default) | int8 scalar quantization, `always_ram=true`. |
| `none` — also `off`, `false`, `0`, `no` | no quantization at all: **lossless** exact scores, about 4× the vector RAM for the same corpus. |
| anything else | falls back to `int8` with one warning (a typo is not fatal). |

Both modes are **creation-time only**: the setting is read when a collection is created, so changing
it on an existing collection does nothing until `index_artifact_vectors --recreate` rebuilds it.
The knob applies to the **artifact** collections only — the AI-memory collections are created
without quantization (`memory.qdrant_backend`).

#### What is degraded while the artifact backend is Qdrant

| Situation | Behaviour |
|-----------|-----------|
| Qdrant unreachable mid-request | `GET /api/v1/search/` answers **200** with `degraded: true`, `degraded_reason: "qdrant_unavailable"` and `vector_backend: "pgvector"`. The semantic leg is served from pgvector, so the entity types that have **no embedding column** contribute no semantic hits to that response (the cross-type query has no pgvector equivalent and degrades to an empty list). Documented limitation, never a 500. A cross-type-only failure reports `cross_type_query_failed` instead and keeps `vector_backend: "qdrant"`. |
| Similarity endpoints | Workspace-scoped (T-A2-8). Without a workspace scope they degrade to pgvector with `degraded_reason: "no_workspace_scope"`. |
| Hybrid BM25 | The dense leg plus a **server-side** `bm25` sparse leg, fused with RRF. The pinned `v1.19.2` computes the sparse vector itself (`qdrant/bm25`), so no `fastembed` and no extra embedding call on the client. If a collection lacks the sparse vector, the hybrid query fails (`Not existing vector name error: bm25`) and the request degrades to pgvector like any other outage — which is why `/health/` reports `advisory.qdrant_sparse_ready`: `false` for any inspected `..._artifacts_v2` collection without `bm25`, `unknown` when the probe run did not finish (see `qdrant_artifact_index_complete` below). |
| Empty or partially built index | Search returns "no results" with HTTP 200 (it looks healthy). Read `advisory.qdrant_artifact_points` (`collections=<n>,points=<n>`) — published only while the artifact backend actually is Qdrant — or run the `--dry-run` report above. Both numbers are bounded per run (#2587): the probe inspects at most 64 collections from a rotating window, so a run reports `qdrant_artifact_index_complete=false` plus `qdrant_artifact_collections_inspected=<n>/<total>` instead. A partial window is advisory only — it never turns `/health/` into `warning`. |

**Verify a rollout on the running system.** `/health/?verbose=1` publishes
`advisory.vector_backend_active` (`qdrant` only when all three gates hold), the fallback reason when
it does not, plus `advisory.qdrant_artifact_points` and `advisory.qdrant_sparse_ready`. Enable
`ARTIFACT_VECTOR_BACKEND=qdrant` only when the backfill ran **on that system** with `failed: 0`, the
hooks are live, `vector_backend_active` says `qdrant`, `qdrant_artifact_points` is non-zero and
`qdrant_sparse_ready` is `true`. On a store with more than 64 artifact collections a single run is a
rotating window (`qdrant_artifact_index_complete=false`); re-read after a few probe intervals until
it reports `complete=true` before judging the gate.


## Troubleshooting: LLM calls fail with ConnectError (backend container DNS)

**Symptom.** Every AI feature fails while the API itself stays up. For example
`POST /api/v1/interviews/{id}/chat/` returns 400 `VALIDATION_ERROR` with:

```
LLM provider 'opencode_go' call failed (transient_exhausted): TransientError: Connection error.
```

The very same request works when you call the LLM endpoint from the host — only the backend
container cannot reach it.

**Cause.** The backend container resolves no external names at all. A container created with a
stale or empty resolver shows this in its own `/etc/resolv.conf`:

```
# NO EXTERNAL NAMESERVERS DEFINED
```

This is a hosting / container-lifecycle defect, not application code. Other containers on the same
host (for example `honcho`) resolve fine, which is what makes the fault container-specific.

**Detect.** Run these from the repository root:

```bash
docker compose -f deploy/docker-compose.yml --project-directory . exec backend cat /etc/resolv.conf
docker compose -f deploy/docker-compose.yml --project-directory . exec backend getent hosts opencode.ai
```

A healthy container lists at least one real `nameserver` (for example the Docker embedded resolver
at `127.0.0.11`) and `getent` prints one or more resolved addresses. The failure markers are the
`NO EXTERNAL NAMESERVERS DEFINED` comment above and/or an empty `getent` result.

Without Compose, the equivalent commands are:

```bash
docker exec <backend-container> cat /etc/resolv.conf
docker exec <backend-container> getent hosts opencode.ai
```

**Fix.** Recreate the backend container so it picks up the host's DNS configuration:

```bash
docker compose -f deploy/docker-compose.yml --project-directory . up -d --force-recreate backend
```

`docker compose restart backend` is **not** sufficient: a restart reuses the existing container's
resolver, and only recreation re-reads the Docker daemon's DNS configuration. Afterwards re-run the
detection commands above and confirm a real round trip (a working AI feature, or a successful
`getent hosts opencode.ai`).

**Second, independent failure on the same endpoint.** Once DNS is fixed, the Zen-Go endpoint can
still answer:

```
400 {"type":"error","error":{"type":"MissingSessionID","message":"Request is missing x-opencode-session …"}}
```

Set `LLM_OPENCODE_SESSION` (documented in `.env.example`) — it is required for
`LLM_PROVIDER=opencode_go`. Put it in `.env` and follow with `up -d`, not `restart`, because `.env`
is read at container creation.

**Start the Honcho profile alongside the standard start.** The optional memory backend is a Compose
profile and is otherwise `Exited (0)` / never started, which makes "backend down" indistinguishable
from "nothing remembered". Start the full stack *with* the profile:

```bash
docker compose -f deploy/docker-compose.yml --project-directory . --profile honcho up -d
```

`MEMORY_BACKEND=honcho` and `HONCHO_BASE_URL=http://honcho:8000` must be set, as the Honcho section
above describes.

**Verify memory health after the start.** Check the `memory_backend` row is healthy (as the Honcho
section notes, `/health` reports `memory_backend` down when the embedding endpoint is unreachable):

```bash
curl http://localhost:8001/health/
```

Optionally confirm the memory containers are actually up:

```bash
docker compose -f deploy/docker-compose.yml --project-directory . ps
```

`honcho` and `honcho-postgres` must be `running`/`healthy`.

See RFC #1002 §F12 (and issue #918).

## Troubleshooting: Stale Honcho image (#1153)

**Symptom.** The optional Honcho engine answers incorrectly while everything *looks* healthy.
Honcho's dialectic endpoint returns HTTP 500 — or the underlying provider call surfaces
`400 {"type":"error","error":{"type":"MissingSessionID", …}}` — and the background engine modules
(deriver, summary, dream) fail in the background. Memory **reads** keep working and
`GET /health/` looks green, so nothing surfaces in ReqogniLoom's UI and the summary/dream layers
simply never land.

**Cause.** A **stale/moved `:latest` image**, not a repo-code bug. When the Honcho services were
deployed by tag, `ghcr.io/plastic-labs/honcho:latest` was a *moving* tag: a host that pulled it at a
different time ran a different build than the one the stack was verified against. The compose wiring
already reaches the SDK parameters correctly — the `x-opencode-session` shim and the
`extra_headers` kwarg are all in place — but the running container came from a different build than
the verified one. The pin is now a **stable tag + digest** (#1315), so neither half can move again.

**Fix.** Recreate the two long-running engine services so they pick up the pinned image — run from
the repository root:

```bash
docker compose -f deploy/docker-compose.yml --project-directory . --profile honcho up -d --force-recreate honcho honcho-deriver
```

`docker compose restart <service>` is **not** sufficient: a restart reuses the existing container
and its already-pulled image, so a stale image is never replaced. Only a recreate
(`--force-recreate`, or a re-run `up -d` after the image reference changed) re-resolves and
re-creates the container. If the pin changed *across a release*, run `honcho-migrate` as well — a
version jump is a migration event (see **Upgrade** below).

**Tag + digest pin.** All three services that run the Honcho image — `honcho`, `honcho-deriver` and
`honcho-migrate` — are pinned to the verified immutable reference (an application of the general
rule in [Base images are pinned tag + digest](#base-images-are-pinned-tag--digest-1391): use the
manifest-list digest, not a platform digest):

```
ghcr.io/plastic-labs/honcho:v3.3.0@sha256:5bb8cf7a60845e08f83fed66f01907afa0969dd1d02e414ed576102f3b12dfe8
```

`honcho-migrate` is pinned as well on purpose: if migrations ran on a different build than the
server, the Alembic/embedding schema could drift from what the API and deriver expect.

**Which version runs?** Read the tag (and cross-check it against the image label):

```bash
docker buildx imagetools inspect ghcr.io/plastic-labs/honcho:v3.3.0 | head -n 5
docker inspect --format '{{ index .Config.Labels "org.opencontainers.image.version" }}' \
  "$(docker compose -f deploy/docker-compose.yml --project-directory . --profile honcho ps -q honcho)"
```

**Upgrade.** Pick a *released* tag (never `latest`/`staging`), re-resolve its manifest-list digest
and update both in all three places that pin them: the three `image:` lines in
`deploy/docker-compose.yml`, this README, and `_EXPECTED_TAG`/`_EXPECTED_DIGEST` in
`backend/memory/tests/test_honcho_deploy_contract.py`; then re-run the guard test above. Copy the
value from the manifest-list/index `Digest:` field — not `config.digest`. A Honcho version jump is a
**migration event**: `honcho-migrate` applies Honcho's own alembic migrations and
`configure_embeddings.py`, so smoke-test a memory read **and** write afterwards.

**Spike evidence.** The deploy contract was established with the #1153 spike, which imports
`src.config.settings` inside the *pinned* image and asserts
`sdk_params["extra_headers"]["x-opencode-session"]` is the configured value. The v3.3.0 pin was
re-checked against the real image: it still ships `scripts/configure_embeddings.py` (with `--yes`),
`alembic`, and an importable `src.config.settings` (Python 3.13). Re-run the spike command from the
guard test's docstring after every tag bump to re-prove the header resolution. The deploy contract is
regression-guarded, Docker-free and Django-free, by
`backend/memory/tests/test_honcho_deploy_contract.py`; run it on the host with:

```bash
cd backend && PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 python -m pytest memory/tests/test_honcho_deploy_contract.py -q
```

The guard asserts the shared `x-honcho-env` session value, the nine-module entrypoint shim for both
`honcho` and `honcho-deriver`, and the stable-tag + digest pin (all three services sharing one
image).

## Optional: switch the embedding provider (and resize the schema)

The bundled default (`EMBEDDING_PROVIDER=sentence-transformers`) embeds in-process at 384
dimensions and needs no configuration. To use another provider, the pgvector column width and the
provider's output width must change **together** — setting the provider alone silently disables
embedding writes and semantic search. Set both in `.env`:

```bash
EMBEDDING_PROVIDER=ollama            # or openai
EMBEDDING_VECTOR_DIMENSIONS=768      # sentence-transformers=384, ollama=768, openai=1536
```

`EMBEDDING_VECTOR_DIMENSIONS` is the width of every embedding column. Because it changes the
database schema, switching it needs a schema resize + backfill, not just a restart. How you resize
the columns depends on how you deployed:

**Source checkout (dev overlay, `./backend` bind-mounted):**

```bash
# 1. Generate the migration (the dev overlay bind-mounts ./backend, so the
#    generated file survives the container):
docker compose -f deploy/docker-compose.yml -f deploy/docker-compose.override.yml \
  --project-directory . run --rm backend python manage.py makemigrations

# 2. Commit the migration, deploy, and let the `migrate` service apply it (or run
#    `... run --rm migrate` / `... exec backend python manage.py migrate`).
```

**Image deployment (prebuilt images, no writable source mount):** the `makemigrations` path does
**not** work here. The generated migration file is written into the container's ephemeral
filesystem and is discarded on the next `up -d`, so the physical columns silently keep their old
width while the models follow the environment. Use `align_embedding_dimensions` instead — it
resizes the live columns directly (DDL only, nothing to persist on disk) and is idempotent, so a
second run is a no-op. It must run as the Postgres superuser, so go through the one-shot `migrate`
service rather than `exec backend` (the backend runs as the least-privilege `DB_APP_USER`, which
does not own the tables):

```bash
docker compose -f deploy/docker-compose.yml --project-directory . \
  run --rm migrate python manage.py align_embedding_dimensions
```

It resizes every embedding column and recreates the HNSW index behind each one, and prints a loud
warning with the non-NULL row count before it discards any existing vectors.

**Do not run it through `backend` (#1053).** The backend runs as the least-privilege
`DB_APP_USER`, which does not own the tables or their HNSW indexes, so that path fails with a raw
`django.db.utils.ProgrammingError: must be owner of index mem_entry_embedding_hnsw` — an error that
says nothing about what to do. The `migrate` service above is the documented path because it connects
as the Postgres superuser. If you must run it in a running backend container, pass the owner
credentials explicitly:

```bash
P=$(docker compose -f deploy/docker-compose.yml --project-directory . exec -T postgres printenv POSTGRES_PASSWORD)
docker compose -f deploy/docker-compose.yml --project-directory . exec -e DB_APP_USER=reqogniloom \
  -e DB_APP_PASSWORD="$P" -e DB_USER=reqogniloom -e DB_PASSWORD="$P" \
  backend python manage.py align_embedding_dimensions
```

`verify_embedding_dimensions` is the cheap pre-deploy check (same rule: run it through `migrate`),
and `GET /health/`'s `checks.embedding_dimensions` field is the runtime signal.

**Both paths — regenerate the vectors afterwards** (the resize discards them, because pgvector
cannot cast between widths):

```bash
docker compose -f deploy/docker-compose.yml --project-directory . \
  exec backend python manage.py backfill_embeddings
```

A mismatched provider/column pair is otherwise silent: embedding writes and semantic search are
skipped, not errored. `manage.py check` flags it as `llm_adapter.W001`, and
`python manage.py verify_embedding_dimensions` compares the live DB columns against the configured
provider and exits non-zero on a mismatch — run it before deploying. `GET /health/` also reports it
while the stack runs: `checks.embedding_dimensions` becomes `"mismatch"` and a warning is added
(HTTP stays 200 — a width mismatch disables semantic search but does not make the service
unhealthy, so container probes must not restart-loop over it). pgvector cannot cast between
widths, so resizing discards existing vectors and the backfill regenerates them.

## Data hygiene and embeddings (maintenance)

Long-lived deployments accumulate four kinds of drift: orphaned artifacts,
structurally broken hierarchies, missing embeddings and stale planner
statistics. Every one of them has a command; none runs automatically — a soft
delete and a hierarchy rewrite are operator decisions, not housekeeping.

### Orphaned artifacts (#1410)

`audit_orphan_artifacts` reports every active, linkable artifact with **zero**
trace links in either direction. It is read-only unless you pass `--apply`, and
`--apply` sets the backing artifact's lifecycle flag to `outdated` (soft
delete: recoverable, audit trail intact) — it never hard-deletes.

```bash
D="docker compose -f deploy/docker-compose.yml --project-directory ."
# 1. Report (default). Review the list before you touch anything.
$D exec backend python manage.py audit_orphan_artifacts
# 2. Narrow it down while you review (both filters are repeatable/scoped):
$D exec backend python manage.py audit_orphan_artifacts --workspace <uuid> --type Requirement
# 3. Apply, once the list is agreed on.
$D exec backend python manage.py audit_orphan_artifacts --apply --workspace <uuid>
```

Non-linkable types (`MainGoal`, `ChangeRequest`, `Diagram`, `GlossaryTerm`) are
excluded by design, so a healthy workspace does not report them as defects.

### Broken hierarchies and ICD contract lists

- `repair_architecture_cycles` — self-parent / cyclic `ArchitectureElement`
  rows. A cycle makes the recursive level/tree CTEs non-terminating, i.e. a 500
  on every tree read of that workspace. Dry-run by default; `--apply` detaches
  exactly one element per cycle (smallest UUID, deterministic and repeatable);
  `--workspace <uuid>` scopes the scan.
- `repair_icd_contract_lists` — ICD rows whose parameter objects were persisted
  as plain list entries instead of the `parameters` structure. It ships with the
  ICD cluster of this release; `python manage.py help` lists the commands your
  image actually contains.

Both follow the same pattern: report → review → `--apply`.

### Missing or pending embeddings (#1401)

Create/update no longer generate embeddings on the request thread. The row is
committed first, then `embed_rows_task` runs in the `celery` service, so a
freshly created Requirement or TraceLink has **no vector for a few seconds**:

- Requirement similarity search self-heals: it generates and stores the vector
  on the first read (`find_similar_requirements`, #847).
- TraceLink similarity search answers "no embedding" until the worker has run.
- The **`celery` service must be running.** Without it nothing is ever embedded
  and the backfill below is the only way to fill the columns.

A broker outage never fails the write — it logs `could not enqueue embedding` at
WARNING and leaves the row persisted. That warning, a provider/schema change
(see the embedding-provider section above) and any suspicion of a gap all have
the same repair path:

```bash
$D exec backend python manage.py backfill_embeddings                      # all models, all tenants
$D exec backend python manage.py backfill_embeddings --model requirement   # or tracelink / icd
$D exec backend python manage.py backfill_embeddings --dry-run             # count only, no writes
# ANALYZE needs table ownership, so go through the superuser service:
$D run --rm migrate python manage.py analyze_embedding_indexes
```

### Index and query changes need a measurement, not a hunch (#1399/#1411)

`idx_scan = 0` in `pg_stat_user_indexes` is **not** evidence that an index is
useless. PostgreSQL ignores an index on a small table because a sequential scan
is cheaper, and the counter only reflects queries that ran since the last
statistics reset. On a table with a few thousand rows, an unused FTS or HNSW
index is the expected and correct plan.

Do not drop an index or rewrite a query on that signal. Decide with a plan on
production-like data:

```sql
EXPLAIN (ANALYZE, BUFFERS) <the exact query>;
```

Only a sequential scan **and** a latency that actually matters justifies a
change — and then as its own reviewed task with before/after plans. Anything
else is recorded as "no defect at the current data size".

## For AI agents

If you are an AI agent deploying this system unattended, the canonical, verified command
sequence is:

```bash
# From the repository root of this checkout:
cp .env.example .env
# Fill SECRET_KEY, AUTH_JWT_SECRET, FIELD_ENCRYPTION_KEY, DB_PASSWORD, DB_APP_PASSWORD in
# .env before proceeding — the stack refuses to start without them. Also set
# SYSTEM_ADMIN_PASSWORD if you want an admin user auto-created on first start (optional:
# if left empty, admin provisioning is skipped, logged, not fatal).

docker compose -f deploy/docker-compose.yml --project-directory . up -d
docker compose -f deploy/docker-compose.yml --project-directory . ps
curl -sf http://localhost:8001/health/
```

Facts:
- Always run from the repository root. Always include `--project-directory .` on every
  `docker compose` call against files in this directory — see "Required flag" above for why.
- Health check URL: `http://localhost:8001/health/` — HTTP 200 with `{"status": "ok"}` means the
  stack is fully up (`migrate` completed, `postgres`/`redis`/`backend` are healthy).
- `/health/` is an **unauthenticated** probe, not an API: it is **not** meant to be
  internet-reachable. Keep it on the internal network (or behind the reverse proxy's own auth) —
  it publishes deployment diagnostics, and the artifact store's security posture only with
  `?verbose=1`.
- If a service does not reach `healthy` within a few minutes, inspect its logs:
  ```bash
  docker compose -f deploy/docker-compose.yml --project-directory . logs <service-name>
  ```
- Do not delete or rename `docker-compose.override.yml` to "fix" a production deploy — it is
  never applied unless explicitly passed via `-f`, so its mere presence in this directory changes
  nothing for a plain `up -d` without `-f deploy/docker-compose.override.yml`.
- Prefer `docker-compose.minimal.yml` only when explicitly asked for a minimal/slim deployment;
  default to the full stack (`docker-compose.yml`) otherwise.
- Admin provisioning is create-only: changing `SYSTEM_ADMIN_PASSWORD` in `.env` and
  re-running `up -d` does **not** reset an already-existing admin's password. It only takes
  effect the very first time, against an empty database.
- `.env` changes are read at container **creation**, not live. `docker compose restart
  <service>` does NOT pick up a changed `.env` — re-run `up -d` (recreates containers whose
  resolved config changed) instead.
- Deploying a second instance (e.g. QS alongside PROD) on the same host: set distinct
  `BACKEND_PORT`/`FRONTEND_PORT` per instance in each `.env`. Do not reuse the defaults
  (`8001`/`5173`) across instances — port collision between instances is a real incident
  this repo has already had.

## Resource requirements

The base Compose limits are measured against a full stack under load. They are
deliberately env-overridable so a small VM can run lower instead of being
killed silently:

| Service | Default | Measured |
|---|---|---|
| `backend` | `${BACKEND_MEM_LIMIT:-1536M}` | ~968 MiB **without the embedding model loaded** (see below) |
| `celery` | `${CELERY_MEM_LIMIT:-1024M}` | ~744 MiB |
| `migrate` | `${MIGRATE_MEM_LIMIT:-1024M}` | index builds (FTS-GIN/HNSW) |
| `postgres` | 384M + `${POSTGRES_SHM_SIZE:-256mb}` shared memory | ~86 MiB idle |

### The embedding model is loaded once PER WORKER (#2136)

`BACKEND_WORKERS` and `BACKEND_MEM_LIMIT` are one decision, not two:

- `llm_adapter/embedding_service.py` keeps the `sentence-transformers` model in a
  **class-level lazy singleton** — one copy per *process*. Gunicorn with N workers
  holds N copies, so the container-wide limit has to cover all of them.
- The model is loaded on the first request that needs an embedding, not at boot.
  That is why the ~968 MiB figure above looks comfortable: an idle or
  embedding-free stack never loads it. The 1536M default was derived from that
  figure and therefore does **not** include any model copy.
- Measured (issue #2136): with the default limit of 1536M, **4** workers were
  `OOMKilled` and restart-looped under embedding load; **1** worker stayed up.
  The per-worker model footprint itself was **not** measured, so no per-worker
  megabyte figure is claimed here — measure it (`docker stats`, or
  `docker inspect --format '{{.State.OOMKilled}}'`) before sizing a bigger stack.
- Because of that, the default is **one** worker: `deploy/docker-compose.yml`
  passes `--workers ${BACKEND_WORKERS:-1}` and the image CMD
  (`backend/Dockerfile`, which the minimal stack runs) uses `--workers 1`.
  Concurrency per worker is bounded by `BACKEND_THREADS` (default 16, #1166), so
  the default stack serves 16 concurrent requests per process. When the bound is
  hit, uvicorn itself answers the next request with `503`
  `SERVICE_UNAVAILABLE`, `Retry-After: 1`, an `X-Request-ID` and the canonical
  JSON envelope (#2359, `reqogniloom/overload.py`): clients should retry with
  backoff, it is a capacity signal rather than an outage. Raise
  `BACKEND_THREADS` (mind the PostgreSQL slot budget above) or add workers for
  headroom; every open MCP/SSE stream holds one slot for its lifetime.
- Raising `BACKEND_WORKERS` logs a warning at worker startup
  (`reqogniloom/worker_memory.py` via `BoundedUvicornWorker`): it names the worker
  count and the cgroup limit and states the multiplication. Raise
  `BACKEND_MEM_LIMIT` in the same change; a worker that is OOM-killed is
  SIGKILLed without a Python traceback, so the restart loop is the only symptom.
- The dev stack (`make up`) is unaffected: `deploy/docker-compose.override.yml`
  replaces the command with a single `uvicorn --reload` process.

The migrate container intentionally gets more than its idle footprint: it runs
the one-shot index builds (`CREATE INDEX ... USING GIN/HNSW`), which are the
real OOM candidate on a 6-GB host. Raise `POSTGRES_SHM_SIZE` to `1gb` for large
restores (`pg_restore --jobs`).

`TZ` (default `Europe/Berlin`) only changes log/process rendering. The database
stays UTC (`USE_TZ=True`, `TIME_ZONE=UTC`); do not change Django's `TIME_ZONE`
to "fix" log timestamps.

## Production TLS

The base stack publishes plain HTTP. For a real deployment put a
TLS-terminating proxy in front — this repo ships a ready Caddy overlay:

```bash
cp deploy/Caddyfile.example deploy/Caddyfile   # edit the domain
# .env:
#   REQOGNILOOM_DOMAIN=reqogniloom.example.com
#   SECURE_SSL_REDIRECT=true
#   AUTH_COOKIE_SECURE=true
#   SESSION_COOKIE_SECURE=true
#   CSRF_COOKIE_SECURE=true
#   CSRF_TRUSTED_ORIGINS=https://reqogniloom.example.com
docker compose -f deploy/docker-compose.yml \
               -f deploy/docker-compose.tls.example.yml \
               --project-directory . up -d
```

Caddy sets `X-Forwarded-Proto: https`; the backend trusts it only when
`SECURE_SSL_REDIRECT=true` (`settings.py` gates `SECURE_PROXY_SSL_HEADER` on
that flag, so a forged header is ignored otherwise). An nginx/Traefik setup
works the same way: terminate TLS, forward `X-Forwarded-Proto`, and set the
same four `.env` flags.

**HTTP is a test mode, not a production mode.** Over plain HTTP the admin
password, JWTs, API keys (`X-API-Key`) and session cookies travel in clear text.
The `bool("False")` trap in `.env` is real: write the flags as `True`/`False`
and verify them via `GET /health/` (`csrf_cookie_secure_matches_auth`).
