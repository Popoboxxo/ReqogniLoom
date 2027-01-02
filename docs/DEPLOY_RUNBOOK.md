# Deployment Runbook — Post-Deploy Verification Gate

**Run this after every `docker compose … up -d`. A deploy is not done until this gate is green.**

Everything here exists because a deployment could report success while being broken
(#1074, #1050, #1051, #1052, #1053, #1054, #1247, #1249). Each check below has a
failure mode that is invisible from the UI, from `docker ps`, and from the container
health status.

Run from the **repository root**. The canonical command shape is always:

```bash
docker compose -f deploy/docker-compose.yml [--profile honcho] --project-directory . <subcommand>
```

Set a shorthand once:

```bash
DC="docker compose -f deploy/docker-compose.yml --project-directory ."
BACKEND=http://localhost:${BACKEND_PORT:-8001}
```

---

## 1. Backup verification (#1074) — a file existing is not a backup

The automatic `pg_dump` sidecar used to write a **389-byte file containing no table
data** and log `wrote …`, because `pg_dump … | gzip > f` reports the exit status of
`gzip` (always 0), not of `pg_dump`. The first dump also landed on a freshly
migrated, empty database, with the next attempt 24 h away.

```bash
# 1a. Is the newest dump real? (COPY-block count, NOT file existence)
$DC exec postgres-backup sh -c '
  f=$(ls -1t /backups/reqogniloom_*.sql.gz | head -1)
  echo "file=$f size=$(stat -c%s "$f")"
  n=$(gunzip -c "$f" | grep -c "^COPY ")
  echo "COPY blocks=$n"
  [ "$n" -ge 1 ] || { echo "FAIL: dump contains no table data"; exit 1; }
  cat /backups/.last_backup_status
'
```

**PASS** = `COPY blocks >= 1` and `.last_backup_status` says `status=ok`.
**FAIL** = 0 blocks, or the marker says `status=failed`, or no dump file at all.
A dump of a migrated ReqogniLoom database always has one `COPY` block per table.

```bash
# 1b. Force a fresh dump and let its exit code BE the verdict.
#     BACKUP_ONCE runs exactly one dump and exits with the dump's own status,
#     so a broken backup fails this command instead of passing quietly.
#     BACKUP_INITIAL_DELAY=0 because a gate does not wait 5 minutes.
$DC run --rm -e BACKUP_ONCE=true -e BACKUP_INITIAL_DELAY=0 postgres-backup \
  && echo "backup gate OK"
```

Then re-run 1a. A **newly deployed** instance has no dump until
`BACKUP_INITIAL_DELAY` (default 300 s) has elapsed — that is intended (#1074), so
run 1b explicitly right after a deploy rather than waiting.

Restore drill (optional but this is the only thing that proves restorability):

```bash
gunzip -c /backups/reqogniloom_<ts>.sql.gz | head -50   # real DDL, not just a header
```

**Failure semantics** — the sidecar exits non-zero when `pg_dump` fails, when the
dump has fewer than `BACKUP_MIN_COPY_BLOCKS` `COPY` blocks, when `gzip` fails,
when the published file is not a valid gzip stream, or when the companion roles
artifact (`reqogniloom_<ts>.roles.sql`, #2701) cannot be written. A failed backup
is **deleted**, never left behind looking like a backup. After
`BACKUP_MAX_CONSECUTIVE_FAILURES` (3) consecutive failures the process exits
non-zero on purpose, so the container shows as restarting in `docker ps` instead
of rotating empty files forever.

Regression self-check for the script itself (needs bash, docker, python3+PyYAML):

```bash
deploy/verify-backup-command.sh
```

---

## 2. Health, including embedding dimensions (#1053)

```bash
curl -sf $BACKEND/health/ | python -m json.tool
```

**PASS** = `"status": "ok"` and `checks.embedding_dimensions` is **not**
`"mismatch"`.

```bash
# Pre-deploy, as the superuser role via the one-shot `migrate` service:
$DC run --rm migrate python manage.py verify_embedding_dimensions

# If it reports a mismatch, fix it with the same service — NOT with
# `exec backend`. The backend runs as the least-privilege DB_APP_USER, which
# does not own the tables or their HNSW indexes, so that path dies with
#   django.db.utils.ProgrammingError: must be owner of index mem_entry_embedding_hnsw
$DC run --rm migrate python manage.py align_embedding_dimensions
$DC exec backend python manage.py backfill_embeddings   # the resize discards vectors
```

**Backfill cost — do not run it uncapped (#2152).** `backfill_embeddings` is
CPU-bound and runs sentence-transformers *in-process*. torch/OpenMP/OpenBLAS/MKL
default to one thread per **host** core, which a container cannot see: an
uncapped run inside the dev `backend` was measured at 256 threads, ~1997 % of a
2005 % cgroup budget and ~1000 rows/hour, with `/health/` timing out for the
whole run. The dev overlay (`deploy/docker-compose.override.yml`) and the test
stack already cap these (`OMP_NUM_THREADS`/`OPENBLAS_NUM_THREADS`/
`MKL_NUM_THREADS`, `TOKENIZERS_PARALLELISM=false`), and
`EMBEDDING_TORCH_THREADS` (default 2, clamped 1–8) caps torch from inside the
provider before the model is used. A deployment with a small CPU quota should
set the same four variables in its own `.env` instead of running the backfill
next to live traffic.

`/health` deliberately stays **HTTP 200** on a width mismatch (it disables
semantic search without making the service unhealthy), so a container probe will
never restart-loop over it — this gate is the only thing that catches it.

### 2.1 Redis memory sizing — `celery_worker=error` is often a Redis OOM (#2702)

The `redis` service doubles as Celery broker + result backend with
`maxmemory-policy noeviction`, so once Redis reaches `REDIS_MAXMEMORY` every
write fails with `OOM command not allowed when used memory > 'maxmemory'`
(commonly first visible as `SETEX celery-task-meta-*` failures). The stack stays
up and `/health/` turns `degraded` with `celery_worker=error`, which looks like
a Celery crash until Redis is inspected.

Diagnose before resizing:

```bash
$DC exec redis sh -c 'redis-cli $([ -n "$REDISCLI_AUTH" ] && echo "-a $REDISCLI_AUTH") INFO memory' \
  | grep -E 'used_memory_human|maxmemory_human|maxmemory_policy'
$DC logs --tail=200 redis | grep -E 'OOM|maxmemory'
```

Tune `REDIS_MAXMEMORY` in `.env` (default in `deploy/docker-compose.yml` and
`.env.example` is `512mb`; old `192mb` defaults OOM under normal task/result
churn):

- keep it **below** the Redis container/machine memory limit; AOF rewrite forks
  a copy of the dataset and needs headroom (leave at least ~30–40 % headroom).
- `noeviction` stays: evicting broker keys silently loses queued jobs/results.
  Raising `REDIS_MAXMEMORY` is the safe lever, not switching to `allkeys-lru`.
- task results are transient Celery metadata; if memory keeps growing, inspect
  `result_expires` / `CELERY_RESULT_EXPIRES` and bound the task-result TTL in
  addition to sizing. Check `/health/` for `outbox` backlog symptoms after the
  OOM window, since expired task metadata can hide errors.

---

## 3. LLM provider, including `x-opencode-session` (#1050, #1051)

`LLM_PROVIDER=opencode_go` without `LLM_OPENCODE_SESSION` is a **fully dead LLM**:
every AI feature returns `400 MissingSessionID` while `/health` stays 200 and the
UI loads normally.

**Stored `LlmSettings` row vs. `.env` (#276).** Precedence: a row saved via the
UI/API wins over the environment; the environment wins over the bootstrap-seeded
default row (`is_operator_configured=false`, only created on a first run without
real `LLM_*` configuration — the shipped `LLM_PROVIDER=mock` default does not
count). A row that overrides a *different* environment value is
reported with both values — in the `migrate` log, the backend log,
`GET /api/v1/llm-settings/` (`config_source`, `env_override`) and the admin
Systemstatus:

```bash
$DC logs migrate | grep 'LLM settings'
# -> "... the stored database row overrides the environment configuration
#     (provider: LLM_PROVIDER='anthropic' is overridden by the stored value 'mock')"
$DC exec backend python -c \
  "from llm_adapter.providers import resolve_env_provider_config as e; c=e(); \
   print('env :', c.provider_name, c.model_name)"
# To follow .env again, overwrite the row (PUT /api/v1/llm-settings/) or delete it.
```

Rollback of the accompanying schema migration (`0161`): `python manage.py migrate
persistence 0160_workspace_id_fk_constraints` drops the `is_operator_configured`
column. No row or configuration is removed — every remaining row is then
authoritative again, which is exactly the pre-0161 behaviour.

```bash
# 3a. The preflight gate. It must say OK; if it FAILED, the deploy aborted
#     and backend/celery/celery-beat never started.
$DC logs llm-preflight

# 3b. Prove the value actually reaches the running containers.
$DC exec backend printenv LLM_OPENCODE_SESSION
$DC exec backend python -c \
  "from llm_adapter.providers import resolve_provider_config as r; c=r(); \
   print(c.provider_name, c.model_name, c.opencode_session)"
#     -> opencode_go <LLM_MODEL> reqogniloom-<instance>    PASS
#     -> opencode_go <LLM_MODEL> None                      FAIL (#1050)

# 3c. Prove a real call goes through, not just the config.
$DC exec backend python -c \
  "from llm_adapter.providers import get_provider; \
   print(get_provider().complete('Answer with one word: capital of France?'))"
#     400 MissingSessionID                                 FAIL
```
A `MissingSessionID` also means the variable was changed but the container was only
**restarted**: `.env` is read at container creation, so re-run `up -d`.

The gate rejects two values, not one: an **empty** `LLM_OPENCODE_SESSION`, and the
unedited **placeholder** from `.env.example` (`…change-me…`, case-insensitive). The
second one matters because a copy-paste deployment would otherwise ship the same
session id as every other installation that never edited the line — configured, and
still wrong.


**Honcho side (#1051)**: the same value also feeds the nine Honcho engine-module
header variables, derived at container start. (Docker 29.8.1 *can* carry a dashed
env name — the original "Docker drops it" note was false, #1187 — but the shim is
kept deliberately: harmless, and portable to older Docker versions. See the note
in `deploy/docker-compose.yml`.)

The shim writes the nine names and `os.execv`s the engine **in the same process**,
so they live in **PID 1's** environment — *not* in the environment of a
`docker exec` shell, which receives the container's *creation* environment. A
fresh `exec … env` therefore shows `0` even when the shim worked; that is why this
gate reads PID 1 directly instead:

```bash
# 3d. The nine derived names are actually set in the engine process (PID 1).
#     Stronger than the log line below: the compose comments warn that the log
#     line can lie (a shim that writes into a dead sub-process still prints
#     "derived 9 module(s)").
$DC --profile honcho exec honcho sh -c \
  'tr "\0" "\n" < /proc/1/environ | grep -c "EXTRA_HEADERS__x-opencode-session"'
#     9                                                                    PASS
#     0                                                                    FAIL

$DC --profile honcho logs honcho | grep 'derived x-opencode-session'
#     "[honcho] derived x-opencode-session for 9 engine module(s)"         PASS
#     "[honcho] LLM_OPENCODE_SESSION is empty"                             FAIL
```

### 3.1 Honcho dialectic header: runtime backport of upstream #1441 (#1153, #1247)

`memory.ask` on `MEMORY_BACKEND=honcho` goes through Honcho's **server-side**
dialectic engine. The operator's `provider_params.extra_headers` is correctly
resolved inside the pinned image, but v3.6.1 still drops it on the wire in the
Dialectic/Complete path. Upstream fix
[plastic-labs/honcho#1441](https://github.com/plastic-labs/honcho/pull/1441)
injects `x-opencode-session` from the Honcho conversation ID immediately before
the provider call; it is **not** in any released version as of v3.6.1.

**Fix in this repo (since #1247):** both `honcho` and `honcho-deriver` mount
`deploy/honcho-patch/` read-only into `/tmp/honcho-patch` and their entrypoint
shims execute `apply_patch.py` *before* `src.config` is imported. The script
applies #1441 with exact, asserted replacements and is idempotent across
`docker restart`. The vendor tag+digest pin stays untouched; only the container
layer is patched. Recreate the services after changing the patch:
`make honcho` (or `docker compose ... up -d --force-recreate honcho honcho-deriver`).

**Verify the patch is active:**

```bash
docker logs reqogniloom-honcho-1 2>&1 | grep 'honcho-patch'
# -> "[honcho-patch] upstream fix #1441 applied" (or "already applied")
docker exec reqogniloom-honcho-1 /app/.venv/bin/python -c \
  "from src.llm.runtime import with_opencode_session_header as w; print(w.__name__)"
# -> with_opencode_session_header
```

**Wire-level reproduction (optional):** point `HONCHO_LLM_BASE_URL` at an
OpenAI-compatible mock that logs request headers and call `peer.chat`. Note that
#1441 deliberately injects only for `https://opencode.ai/zen/go/...`.

**Escalation — run when `memory.ask` still answers HTTP 500 /
`400 MissingSessionID` after 3a–3d and the patch log above are green:**

```bash
# Step 1 — prove the pinned image resolves the nine names into the SDK kwarg
# (config resolution: one seam short of the wire). Same command as the docstring
# of test_pinned_image_resolves_opencode_session_sdk_param.
LLM_OPENCODE_SESSION=spike \
docker compose -f deploy/docker-compose.yml --project-directory . \
  --profile honcho run --rm --entrypoint /app/.venv/bin/python honcho -c \
  'import os
   SUFFIX="MODEL_CONFIG__OVERRIDES__PROVIDER_PARAMS__EXTRA_HEADERS__x-opencode-session"
   for m in ["DERIVER_","SUMMARY_","DREAM_INDUCTION_","DREAM_DEDUCTION_"] + [
       "DIALECTIC_LEVELS__{}__".format(l)
       for l in ("minimal","low","medium","high","max")]:
       os.environ[m+SUFFIX] = os.environ["LLM_OPENCODE_SESSION"]
   from src.config import settings
   p = settings.DERIVER_MODEL_CONFIG.overrides.provider_params
   assert p["extra_headers"]["x-opencode-session"] == "spike"
   print("OK", p["extra_headers"])'
```

- Step 1 **fails** → the shim/env wiring is wrong on this image; pin/rebuild it.
- Step 1 **passes** but `memory.ask` still 400s/500s → check the patch log above
  first; if the patch is active, the gap is inside the vendor image and must be
  escalated upstream. The degradation stays loud (`memory.ask` returns
  `degraded: true` with a non-empty `detail`), never a silent empty answer.

**#1153 / #1247.** #1153 was closed as fixed but #1247 proved the defect
persisted on the vendor side. The runtime backport above closes that gap for
this deployment; track upstream PR #1441 for the permanent vendor release.

**Related SDK drift (resolved).** `backend/requirements.txt` and
`backend/requirements.lock` now both pin `honcho-ai==2.9.0`; the lock previously
still said `honcho-ai==2.8.0`, which made a CVE check against the lock answer for
a client that was not deployed. The parity is guarded — the two files drifting
apart again fails `test_honcho_sdk_lock_matches_requirements` in
`backend/memory/tests/test_honcho_deploy_contract.py`, which reads both pins and
runs in the `set-4-features` backend CI leg (`.github/workflows/ci.yml`) — that
leg does not need a compose file. The client SDK version
decides which server API routes `memory/honcho_backend.py` can call, so it is
still worth confirming which version the running backend actually imports before
diagnosing a `memory.ask` failure (`python -c "import importlib.metadata as m;
print(m.version('honcho-ai'))"` inside the `backend` container). One stale
reference remains: the image-pin comment in `deploy/docker-compose.yml` still
describes v3.3.0 as carrying the routes of the 2.3.0 client. That file is not
edited here; correct it together with the next compose change (T-A0-3) and do
not treat it as the authoritative SDK version.

---

## 4. nginx resolves upstreams per request (#1054) — no frontend restart needed

**Resolved per request.** A backend recreate used to leave the frontend proxy
answering 502 on `/api/` and `/mcp/` until the *frontend* was also restarted: nginx
resolves a literal `proxy_pass http://backend:8000;` once, at worker start, and
keeps that IP. The SPA is served by the same nginx, so the UI loaded and only the
login POST failed — which reads to the user as "wrong password" and is invisible to
every application health check.

`frontend/nginx.conf` now uses Docker's embedded DNS per request
(`resolver 127.0.0.11 ipv6=off valid=10s;` + `set $…_upstream` + `proxy_pass
$…_upstream;`) for `/api/` and `/mcp/`.

```bash
# After any backend recreate, WITHOUT restarting the frontend:
curl -s -o /dev/null -w 'login via frontend proxy: %{http_code}\n' \
  -X POST -H 'Content-Type: application/json' \
  -d '{"username":"admin","password":"'"$ADMIN_PW"'"}' \
  http://localhost:${FRONTEND_PORT:-5173}/api/v1/auth/login/
#     401 (bad credentials, backend reachable)   PASS  <- a 401 still proves the proxy works
#     502                                          FAIL  <- nginx is holding a stale backend IP
```

**No frontend restart after a backend recreate is required.** Worst case is a
`valid=10s` DNS cache window, so a request issued in the first 10 s after a recreate
can still 502; retry after 10 s. If a 502 persists beyond that, the frontend
container is running an old image — re-run `up -d frontend`, it is not a
configuration problem.

---

## 5. Honcho worker and derived memory layers (#1052)

Honcho's reasoning (deriver, peer card, summary, dream) runs **server-side in a
separate process**. The image's own entrypoint starts only the API server, so
without a worker the queue is never drained: work units stay `processed = false`
forever, no `document_sources` are written, and the derived memory layers never
materialise — while the model pins sit in the compose file looking configured. The
memory **read** path stays green, so this is invisible from the UI.

```bash
$DC --profile honcho ps honcho honcho-deriver
#     honcho            Up (healthy)
#     honcho-deriver    Up (healthy)              PASS  <- option (a) is in place
#     honcho-deriver    Exited / Restarting       FAIL  <- queue will never drain

$DC --profile honcho logs honcho-deriver | grep -E 'Running main loop|ReconcilerScheduler started'
#     "Running main loop"
#     "ReconcilerScheduler started with 3 tasks: ['sync_vectors', 'cleanup_queue', 'backfill_document_sources']"
```

```bash
# Does the queue actually drain?  Write a message, then watch the work unit.
$DC --profile honcho exec honcho-postgres psql -U honcho -d honcho -c \
  "SELECT count(*) FILTER (WHERE processed) AS done, count(*) FILTER (WHERE NOT processed) AS pending FROM queue;"
#     pending stays constant and done stays 0        FAIL (#1052 regressed)
```

Honcho batches by token threshold, so a low-traffic deployment can legitimately
leave a work unit `pending` for up to `REPRESENTATION_BATCH_MAX_AGE_SECONDS`
(upstream default 1800 s). Judge the worker by its process and log lines above;
`DERIVER_FLUSH_ENABLED=true` (Honcho's own flag) bypasses batching if an immediate
flush is needed for a test.

---

## 6. Restore — a backup is only proven by restoring it (ADR-012, DATA-02)

> #2703 / ADR-012: the detached restore flow must survive SSH drops and the
> migration checklist must cover Qdrant reindex and config-drift checks.

### 6.0 Migrations- und Restore-Checkliste (detached)

Für Host-Migrationen/Restore nicht interaktiv über eine fragile SSH-Sitzung
laufen lassen. Stattdessen in `tmux`/`screen` oder als `systemd-run` starten
und den Status in eine Datei schreiben:

```bash
# Beispiel: Restore/Restore-Drill detached starten
systemd-run --unit=reqogniloom-restore --working-directory=/opt/reqogniloom   bash -lc './deploy/verify-restore.sh --keep-on-failure > /var/log/reqogniloom-restore.log 2>&1; echo $? > /var/log/reqogniloom-restore.status'
systemctl status reqogniloom-restore --no-pager
cat /var/log/reqogniloom-restore.status
```

Vor dem Restore/Migration:
- `./scripts/check_env_example_keys.py` / Compose-Config prüfen (Config-Drift).
- Embedding-Dimension vorab prüfen: `docker compose ... exec backend python manage.py verify_embedding_dimensions`.
- Sicherstellen, dass das DB-Dump/Backup-Artefakt und benötigte Rollen/Secrets vorhanden sind.

Nach dem Restore:
- `./deploy/verify-restore.sh` bzw. produktiver Smoke-Check.
- Qdrant-Vektorindex neu aufbauen, falls der Vektorstore separat läuft:
  `docker compose -f deploy/docker-compose.yml --project-directory . exec backend python manage.py index_artifact_vectors --reconcile`
  (RC=2 bedeutet offene Fehlerpunkte; Log prüfen, nicht still ignorieren).
- `/health/` und `/health/ready` prüfen.


Backup and restore have exactly **one** source of truth (ADR-012): the
`postgres-backup` sidecar. The former `scripts/backup.sh` / `scripts/restore.sh`
were removed — they could never succeed, and their in-place `--clean --if-exists`
restore was not atomic. There is no second path.

### 6.1 Format / location contract

| Property | Value |
|----------|-------|
| Producer | `postgres-backup` sidecar only (`deploy/docker-compose.yml`) |
| Format | plain `pg_dump` SQL, gzip-compressed: **`reqogniloom_<YYYYmmdd_HHMMSS>.sql.gz`** (+ companion **`reqogniloom_<YYYYmmdd_HHMMSS>.roles.sql`**, #2701) |
| Companion roles artifact | `pg_dumpall --roles-only --no-role-passwords` (roles + memberships only, **no password verifiers**); default on via `BACKUP_ROLES_ENABLED=true`; deliberately not `*.sql.gz` |
| Location | named Docker volume **`postgres_backup_data`**, mounted at `/backups` inside the sidecar — **never** a host `./backups` folder |
| Marker | `/backups/.last_backup_status` = `<iso8601> status=<ok\|failed\|offhost_failed> copy_blocks=<n> file=<path>` |
| Retention | newest `BACKUP_RETENTION` dumps (default 7) every `BACKUP_INTERVAL` s (default 21600 = 6 h) → default horizon ≈ 42 h; applies to `.sql.gz` and `.roles.sql` pairs |
| Not part of the contract | no `.dump`/`.sql`-only variant, no second producer |

The recovery horizon is only `BACKUP_RETENTION × BACKUP_INTERVAL`; widen both in
`.env` for a longer on-host history.

### 6.2 Off-host export (opt-in, DATA-02)

```bash
# .env: an absolute path on a genuinely separate filesystem/remote mount
BACKUP_OFFHOST_DIR=/mnt/nfs/reqlo-backups

docker compose -f deploy/docker-compose.yml -f deploy/docker-compose.offhost.yml \
  --project-directory . up -d postgres-backup
```

The sidecar then copies each verified `.sql.gz` and (with #2701) its companion
`.roles.sql` to the mount. If a copy fails the **local dump is kept** and the run
reports `status=offhost_failed` (non-zero) — an absent off-host copy is never
silent. Without the overlay nothing changes.

**Residual risks (ADR-012 — named, not fixed here):** the exported artifact is
still **unencrypted** (`gzip` is compression, not encryption); **remote
retention is not implemented** (the sidecar prunes only the local volume); and
the repository cannot verify that the configured path is genuinely off-host.
Media/user uploads are not in the dump and the **minimal stack has no sidecar at
all** (`docker-compose.minimal.yml`) — those two require a manual route.

### 6.2a Restore-Grenze Rollen/Grants/Owner (#2701)

Der Standard-Dump ist bewusst portabel (`pg_dump --no-owner --no-privileges`) und
enthält **keine** Cluster-Rollen, Grants, `ALTER DEFAULT PRIVILEGES` oder
`SECURITY DEFINER`-Ownership. Der Sidecar schreibt deshalb standardmäßig ein
Companion-Artefakt (seit #2701) daneben: `reqogniloom_<ts>.roles.sql` aus
`pg_dumpall --roles-only --no-role-passwords` (Rollen + Memberships, keine
Passwörter; `BACKUP_ROLES_ENABLED=true`, abschaltbar `false`). Retention und
Offhost-Export gelten für beide Dateien.

**Der `.sql.gz`-Dump allein ist für Disaster-Recovery auf einem frischen Cluster
NICHT ausreichend.** Ohne den Ensure-Schritt fehlen `DB_APP_USER`
(`reqogniloom_app`), `DB_DEFINER_USER` (`reqogniloom_definer`) und
`DB_ARCHIVER_USER` (`reqogniloom_archiver`); Tabellen-/Sequenz-Grants und
Default-Privileges sind weg; `SECURITY DEFINER`-Funktionen wären wieder dem
Restore-Superuser zugeordnet und hätten PostgreSQLs Default-`PUBLIC EXECUTE`.
Der Companion `.roles.sql` ist Referenz/Inventar — nicht blind in ein bestehendes
Cluster einspielen (CREATE-ROLE-Konflikte/Bootstrap-Superuser); Passwörter kommen
ausschließlich aus der Umgebung (`DB_APP_PASSWORD`).

**Restore-Reihenfolge (frisches Cluster / DR):**

1. Ziel-DB anlegen und den neuesten `.sql.gz`-Dump atomar einspielen
   (`psql --single-transaction -v ON_ERROR_STOP=1`, §6.3). Rollen sind
   cluster-global und nicht Bestandteil des Dumps.
2. Rollen/Grants/Owner nachziehen — idempotent, mit **Superuser/Owner-Verbindung**
   (`DB_USER`/`DB_PASSWORD`, nie die App-Rolle):
   - bevorzugt im Backend-Image über den `migrate`-Service (Besitzer-Creds +
     `.env`):
     `docker compose -f deploy/docker-compose.yml --project-directory . run --rm migrate python manage.py ensure_db_roles`
     (verlangt `DB_APP_PASSWORD`; setzt Rollenattribute,
     `LOGIN`/`BYPASSRLS` wie in den Migrationen, Passwort, Grants, Default
     Privileges, Definer-Ownership, PUBLIC-EXECUTE-Revoke und
     Archiver-Membership), oder
   - ohne Backend-Image mit `deploy/postgres/ensure-roles-grants.sql`:
     `psql -v ON_ERROR_STOP=1 -d "$DB_NAME" -f deploy/postgres/ensure-roles-grants.sql`
     (liest `DB_APP_PASSWORD` per `\getenv` aus der Umgebung;
     `DB_APP_USER`/`DB_DEFINER_USER`/`DB_ARCHIVER_USER` optional).
3. Vor Traffic-Freigabe verifizieren:
   `python manage.py ensure_db_roles --check` (read-only, Exit != 0 bei Drift)
   bzw. `deploy/verify-restore.sh`. Geprüft werden Rollenattribute
   (`LOGIN NOSUPERUSER NOBYPASSRLS` / `NOLOGIN NOSUPERUSER BYPASSRLS`),
   Tabellen-/Sequenz-Grants, Default Privileges, SECURITY-DEFINER-Owner =
   `DB_DEFINER_USER` mit `NOT rolsuper`, `PUBLIC`-EXECUTE widerrufen,
   Audit-Archiver-Grants/Membership und Extension `vector`.
4. Erst danach Backend/Celery starten (und Qdrant-Vektorindex ggf. neu
   aufbauen, §6.0).

### 6.3 Atomic restore into an isolated target

Never restore into the live database and never run `--clean --if-exists` against
it. The procedure below creates a **throwaway target**, restores the newest real
dump in **one transaction** (`--single-transaction`: any error rolls the whole
restore back) and leaves the live database untouched.

```bash
PG_IMAGE=pgvector/pgvector:pg16
VOLUME="$(docker volume ls -q --filter name=postgres_backup_data | head -1)"
NET=reqlo-restore-$$; TGT=reqlo-restore-pg-$$

docker network create "$NET"
docker run -d --name "$TGT" --network "$NET" --network-alias target \
  -e POSTGRES_DB=restored -e POSTGRES_USER=rt -e POSTGRES_PASSWORD=rt "$PG_IMAGE"
until docker exec "$TGT" pg_isready -U rt -d restored >/dev/null 2>&1; do sleep 2; done

docker run --rm --network "$NET" -v "$VOLUME":/backups:ro -e PGPASSWORD=rt \
  "$PG_IMAGE" bash -c '
    set -euo pipefail
    f=$(ls -1t /backups/reqogniloom_*.sql.gz | head -1)
    echo "restoring $f"
    gzip -t "$f"
    gunzip -c "$f" | psql -h target -U rt -d restored \
      --single-transaction -v ON_ERROR_STOP=1 -q -o /dev/null
    echo "restore committed"
  '

# inspect (optional):  docker exec "$TGT" psql -U rt -d restored -c '\dt'
docker rm -f "$TGT"; docker network rm "$NET"
```

`exit 0` + `restore committed` means the dump is restorable. Any error aborts the
transaction and leaves the target with zero tables — that is the property that
replaces the old non-atomic restore.

**Automated gate (preferred):** `deploy/verify-restore.sh` runs this whole
procedure against a self-contained 15-table source using the **real** inlined
sidecar command block, asserts **15/15 tables / 0 errors**, proves that an
injected error rolls back to zero tables, and since #2701 also proves the
security/privilege restore contract: companion `.roles.sql` present without
password verifiers, the idempotent post-restore ensure step
(`deploy/postgres/ensure-roles-grants.sql`) succeeds twice, roles exist with
expected attributes, app table/sequence privileges + default privileges are
restored, the `SECURITY DEFINER` function is owned by
`reqogniloom_definer` (non-superuser, `PUBLIC` EXECUTE revoked), and the
`vector` extension is present.

```bash
deploy/verify-restore.sh
```

---

### 6.4 Host migration / long restore (detached)

For a real host migration (fresh stack + data restore from dumps), do not rely
on an interactive SSH session for the restore command. Use the detached helper
and follow the checklist in
[`docs/runbooks/host-migration-restore.md`](runbooks/host-migration-restore.md).

```bash
# Detached, fail-closed, atomic restore with log + status marker:
scripts/restore-from-dump.sh \
  --dump /path/reqogniloom_YYYYMMDD_HHMMSS.sql.gz \
  --db reqogniloom --db-user reqogniloom \
  --container reqogniloom-postgres-1 --detach

# Monitor (survives SSH disconnect):
grep '^state=' /tmp/reqogniloom_restore.status
tail -f /tmp/reqogniloom_restore.log
```

The helper writes `/tmp/<name>_restore.status` (`state=running|done|failed`)
and a full log; the actual restore runs with `--single-transaction -v
ON_ERROR_STOP=1`.

---

## Release image digests (#2076)

The release compose pins first-party images by **tag + manifest digest**. A tag
move must not change what runs, and the digest must belong to the tag the
compose names. After publishing the release images (and before creating the
release tag), run on the release branch:

```bash
python3 scripts/release_digests.py resolve --version "$(cat VERSION)"
python3 scripts/release_digests.py check   --version "$(cat VERSION)"
```

`resolve` updates every `ghcr.io/popoboxxo/reqogniloom-{backend,frontend}`
reference in **all** `deploy/docker-compose*.yml` files that carry one, keeping
the `${REQOGNILOOM_VERSION:-<tag>}` form and its deploy-time override, moves the
active `REQOGNILOOM_VERSION` in `.env.example` to the new version, and clears
`unpublished_version` in `deploy/first-party-release.json`. `check` fails when a
tag does not equal VERSION or a digest does not match the published manifest.
The CI gate `scripts/tests/test_deploy_image_pins.py::test_first_party_image_tags_match_version`
catches a tag that drifts from `VERSION` without a registry call. Commit the
rewritten files before tagging.

The matching **cut** half is `scripts/bump_version.py`: while the images do not
exist yet it keeps every pin on the recorded published release and sets
`unpublished_version` to the new `VERSION`, so the offline pin gate stays green
between cut and publish.

---

## 7. Release version / digest consistency (#2707) — post-deploy check

A release tag can pin a digest whose image self-reports a *different* version
(the #2707 failure: `v1.9.0-beta.16` pinned a digest that reported
`1.9.0-beta.15`). Docker resolves by digest, so the stack "works" while
reporting the wrong version. Verify the running instance after every deploy:

```bash
# Expected version = the release you deployed (tag / REQOGNILOOM_VERSION).
EXPECTED=1.9.0-beta.18
curl -sf "$BACKEND/api/v1/version/" | python3 -c \
  "import json,sys; v=json.load(sys.stdin); print(v); \
   sys.exit(0 if v.get('app_version')=='$EXPECTED' else 1)"
```

**PASS** = `app_version` equals the pinned `REQOGNILOOM_VERSION` / release tag.
**FAIL** = any other value (including `unknown`) — the running image is not the
release you think you deployed.

The same check is available as a script (also used by the version-drift guard):

```bash
python3 scripts/check_release_consistency.py --version "$EXPECTED" \
  --deployed-url "$BACKEND/api/v1/version/"
```

Pre-publish, the static guard catches compose/record/VERSION drift without
network:

```bash
python3 scripts/check_release_consistency.py --version "$EXPECTED"
# CI/release also runs: --check-registry (verifies the pinned digest's
# org.opencontainers.image.version OCI label matches the release version).
```

## Gate summary

| # | Check | PASS signal |
|---|-------|-------------|
| #1074 | `COPY` blocks in the newest dump + `status=ok`; `BACKUP_ONCE` run exits 0 | `COPY blocks >= 1` |
| ADR-012 | `deploy/verify-restore.sh` / §6 atomic isolated restore | ALL CASES PASSED (15/15, 0 errors, rollback) |
| #2701 | `verify-restore.sh` roles/grants/definer assertions + `ensure_db_roles` / §6.2a | companion `.roles.sql` ok, roles/grants/default privileges/definer owner pass |
| #1053 | `/health` `status: ok`, `embedding_dimensions` not `mismatch` | both |
| #1050 | `llm-preflight` OK, session reaches the container, one real LLM call succeeds | no `MissingSessionID` |
| #1051 | Honcho engine PID 1 carries the 9 `…EXTRA_HEADERS__x-opencode-session` names (3d) **and** logs `derived x-opencode-session for 9 engine module(s)` | 9, and the log line |
| #1054 | login through the frontend proxy after a backend recreate, no frontend restart | 401, never 502 |
| #1052 | `honcho-deriver` running and logging `Running main loop` | both lines |
| #1153/#1247 | 3a–3d green; Honcho dialectic wire is **not** observable in-repo → escalate per §3.1 | documented escalation + #1153 reopened |
| #2707 | deployed `/api/v1/version/` `app_version` equals pinned `REQOGNILOOM_VERSION` / release tag | values match |

## Related issues

#1074 (empty-but-successful backup), #1054 (nginx stale backend IP),
#1050 (missing `LLM_OPENCODE_SESSION`), #1051 (Honcho engine modules cannot
authenticate), #1052 (no Honcho deriver/queue worker), #1053
(`align_embedding_dimensions` fails against the app role),
ADR-012 (sidecar is the single backup source; the dead `scripts/backup.sh` /
`scripts/restore.sh` were removed; §6 is the atomic restore contract),
#1153 (**must be reopened** — the Honcho header seam is vendor-internal; §3.1),
#1247 (memory.ask regression: the wire proof stops at the vendor boundary),
#1249 (Honcho restart policies — all runtime services keep-alive),
#2707 (release compose pinned a digest whose image self-reported a different
version; guard + post-deploy app_version check),
