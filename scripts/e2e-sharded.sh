#!/usr/bin/env bash
# ReqogniLoom — local sharded E2E runner.
#
# WHY: a full `make test-e2e` is one stack, `workers: 1`, ~86 minutes for ~620
# tests. `--shard` splits the suite, but the shards still need somewhere to run:
# pointing N Playwright processes at ONE stack does not help (they fight over
# the same seeded rows — every spec creates and deletes fixtures in the demo
# workspace), and it does not help the wall clock either, because the suite is
# latency-bound on a single Vite/Django/Postgres trio. So this script brings up
# N INDEPENDENT stacks and runs one shard against each.
#
# WHAT IT DOES (in order)
#   1. preflight   - tools, images, .env, free host ports, RAM headroom, and a
#                    refusal if a previous run's `reqogniloom-shard-*` project
#                    is still up;
#   2. stack up    - one compose project per shard, each with its own project
#                    name, host ports, database name, volumes and network;
#   3. seed        - migrate + seed_demo + seed_toothbrush +
#                    bootstrap_attribute_definitions inside that shard's
#                    backend (same commands as `make test-e2e-reseed`);
#   4. run         - `npx playwright test --shard=i/N` per shard, in parallel,
#                    with that shard's FRONTEND_URL/BACKEND_URL;
#   5. summary     - per-shard pass/fail/skip counts, per-stack peak memory and
#                    the aggregate;
#   6. cleanup     - `down -v --remove-orphans` for every project this script
#                    created, on EVERY exit path (success, failure, Ctrl-C,
#                    SIGTERM). Only projects it created are touched.
#
# SHARD SEMANTICS (`--shard=i/N`): Playwright distributes TEST FILES, not
# individual tests, across the N shards (balanced by recorded file timings), and
# then runs each shard's share in file order with `workers: 1`. Two consequences
# matter here:
#   * a 1-file suite cannot be split — shard 2 would be empty;
#   * if a shard ends up with ZERO tests the run is a LIE, not a pass: it would
#     report green while covering nothing. This script therefore fails loudly on
#     an empty shard instead of summarising it as success.
#
# MODES
#   * REFERENCE / CERTIFICATION mode is `make test-e2e`: one stack, one serial
#     Playwright run, no sharding. Sharded runs are a speed harness for local
#     iteration; treat the reference run as the authority when the two disagree
#     (parallel shards exercise the same specs against *different* stacks, so a
#     cross-spec ordering dependency can only show up in the reference run).
#
# SEED CACHE (why a sharded run is not 13 minutes of seeding)
#   `migrate` + `seed_demo` + `seed_toothbrush` + `bootstrap_attribute_definitions`
#   costs ~13.5 min per stack and parallel shards only OVERLAP it, so it used to
#   be the wall-clock floor of every run. Instead the seed is paid ONCE into a
#   template database and each shard's database is a cluster-level copy:
#
#     CREATE DATABASE reqogniloom_shard_<i> TEMPLATE reqogniloom_e2e_seed_template
#
#   That is a ~1s file copy instead of ~13.5min of ORM work. The template lives
#   in the long-lived seed project (testing/docker-compose.e2e-seed.yml) with a
#   named volume; `CREATE DATABASE ... TEMPLATE` is a cluster operation, so the
#   cluster is shared while every shard keeps its OWN database, project, ports
#   and redis.
#
#   The template is reused only when its stored fingerprint still matches the
#   working tree — sha256 over every `*/migrations/*.py` (path + content), the
#   three seed command modules, and the demo admin/MFA passwords (they are baked
#   into the seeded rows). A new migration, an edited seed command or a changed
#   password therefore invalidates the cache automatically instead of producing
#   a stack that is subtly stale. `E2E_SEED_TEMPLATE_REBUILD=1` forces a rebuild,
#   `E2E_SEED_TEMPLATE=0` bypasses the cache entirely (full seed per shard).
#
# USAGE
#   bash scripts/e2e-sharded.sh                    # 2 shards, whole suite
#   E2E_SHARDS=3 bash scripts/e2e-sharded.sh       # 3 shards (RAM permitting)
#   E2E_ONLY="tests/user-profile.spec.ts" bash scripts/e2e-sharded.sh
#   E2E_GREP="@smoke" E2E_SHARDS=2 bash scripts/e2e-sharded.sh
#   E2E_SEED_TEMPLATE_REBUILD=1 bash scripts/e2e-sharded.sh   # ignore the cache
#   bash scripts/e2e-sharded.sh --drop-template    # delete the cached template
#
# ENVIRONMENT
#   E2E_SHARDS               number of stacks (default 2, hard cap 4)
#   E2E_ONLY                 space-separated spec paths/globs (passthrough)
#   E2E_GREP                 Playwright `--grep` passthrough
#   E2E_EXTRA_ARGS           extra args appended to every playwright command
#   E2E_BACKEND_PORT_BASE    first shard's backend port   (default 18100)
#   E2E_FRONTEND_PORT_BASE   first shard's frontend port  (default 19100)
#   E2E_SHARD_CLEAN=1        remove leftover shard projects instead of refusing
#   E2E_ALLOW_TIGHT_RAM=1    proceed even if the RAM estimate says it is too much
#   E2E_WORKERS_UP           parallel stack bring-up, 0 = serial (default 1)
#   E2E_SEED_TEMPLATE        0 = never use/refresh the seeded template (default 1)
#   E2E_SEED_TEMPLATE_REBUILD 1 = rebuild the template even if the fingerprint hits
#   E2E_SHARD_ADMIN_PASSWORD demo admin password baked into the seed (default from
#                            testing/e2e-shard.env.example)
#   E2E_SHARD_MFA_PASSWORD   MFA account password baked into the seed (default from
#                            testing/e2e-shard.env.example)
#   E2E_SHARD_ENV_FILE       file the two password defaults are read from
#                            (default testing/e2e-shard.env.example)
#
# EXIT STATUS: 0 only when every shard ran, none was empty, and every shard
# passed. Any other outcome is non-zero (and the stacks are still torn down).
set -uo pipefail

REPO_ROOT=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
cd "$REPO_ROOT" || { echo "cannot cd to repo root" >&2; exit 1; }

COMPOSE_FILE="testing/docker-compose.e2e-shard.yml"
SEED_COMPOSE_FILE="testing/docker-compose.e2e-seed.yml"
# Fixed (not per-run) on purpose: the seeded template is a CACHE that must
# survive the run's teardown and be found again next time.
SEED_PROJECT="reqogniloom-e2e-seed"
SEED_TEMPLATE_DB="reqogniloom_e2e_seed_template"
SEED_BUILD_DB="reqogniloom_e2e_seed_build"
SHARDS=${E2E_SHARDS:-2}
MAX_SHARDS=4
RUN_ID="$(date -u +%Y%m%d-%H%M%S)-$$"
LOG_ROOT="$REPO_ROOT/.tmp/e2e-sharded/$RUN_ID"
BACKEND_PORT_BASE=${E2E_BACKEND_PORT_BASE:-18100}
FRONTEND_PORT_BASE=${E2E_FRONTEND_PORT_BASE:-19100}
PARALLEL_UP=${E2E_WORKERS_UP:-1}
# Seed cache switches (see the header). 1 = use the template, 0 = full seed.
SEED_TEMPLATE_MODE=${E2E_SEED_TEMPLATE:-1}
SEED_TEMPLATE_REBUILD=${E2E_SEED_TEMPLATE_REBUILD:-0}

# Projects this run created. NOTHING else is ever torn down (see cleanup()).
CREATED_PROJECTS=()
STARTED_AT=$SECONDS
SAMPLER_PID=""
CLEANED=0
# Where the seed cluster's fingerprint/timing bookkeeping is written.
SEED_STACK_UP=0
TEMPLATE_READY=0

# --- output helpers --------------------------------------------------------
if [ -t 1 ]; then C_RESET=$'\033[0m'; C_BOLD=$'\033[1m'; C_RED=$'\033[31m'; C_GREEN=$'\033[32m'; C_YEL=$'\033[33m'
else C_RESET=""; C_BOLD=""; C_RED=""; C_GREEN=""; C_YEL=""; fi

log()  { printf '%s[e2e-sharded]%s %s\n' "$C_BOLD" "$C_RESET" "$*"; }
warn() { printf '%s[e2e-sharded] WARN%s %s\n' "$C_YEL" "$C_RESET" "$*" >&2; }
fail() { printf '%s[e2e-sharded] ERROR%s %s\n' "$C_RED" "$C_RESET" "$*" >&2; }
ok()   { printf '%s[e2e-sharded] OK%s %s\n' "$C_GREEN" "$C_RESET" "$*"; }

die() { fail "$*"; exit 1; }

# --- seeded demo passwords -------------------------------------------------
# The admin/MFA passwords hashed into every seeded shard database. Their single
# documented origin is testing/e2e-shard.env.example — the same public demo
# defaults the compose files and backend/seed_demo.py already use. Reading them
# from there, instead of restating the literals in this script, keeps exactly one
# place to change and stops the runner from looking like a secret assignment.
# An exported E2E_SHARD_ADMIN_PASSWORD / E2E_SHARD_MFA_PASSWORD always wins (the
# compose files interpolate the same variables, so the two stay aligned).
SHARD_ENV_DEFAULTS=${E2E_SHARD_ENV_FILE:-testing/e2e-shard.env.example}
ADMIN_PW=""
MFA_PW=""

# Print KEY's value from $SHARD_ENV_DEFAULTS. Deliberately a reader, not a
# `source`: sourcing would overwrite an exported override (the file is the
# fallback, not the authority), and this is the same trivial KEY=VALUE scan the
# summary uses — no eval on file content.
shard_env_default() {
  local key=$1
  [ -f "$SHARD_ENV_DEFAULTS" ] || return 0
  sed -n "s/^[[:space:]]*${key}=//p" "$SHARD_ENV_DEFAULTS" | tail -1
}

# Resolve once, from main(): only a run that actually seeds needs the values, so
# the maintenance paths (--clean-leftovers, --drop-template) stay dependency-free
# and safe to run at any time.
resolve_demo_passwords() {
  ADMIN_PW=${E2E_SHARD_ADMIN_PASSWORD:-$(shard_env_default E2E_SHARD_ADMIN_PASSWORD)}
  MFA_PW=${E2E_SHARD_MFA_PASSWORD:-$(shard_env_default E2E_SHARD_MFA_PASSWORD)}
  { [ -n "$ADMIN_PW" ] && [ -n "$MFA_PW" ]; } \
    || die "no demo passwords: export E2E_SHARD_ADMIN_PASSWORD/E2E_SHARD_MFA_PASSWORD or restore $SHARD_ENV_DEFAULTS"
}

# --- compose wrapper ------------------------------------------------------
# `-p` is the only precedence level above COMPOSE_PROJECT_NAME, so a developer
# with COMPOSE_PROJECT_NAME exported cannot redirect a shard onto another stack.
#
# The compose FILE interpolates ${E2E_SHARD_*} with `:?` (unset = hard error),
# which protects a hand-run `docker compose` from silently reusing the core
# stack's ports or database. That guard only helps if every invocation carries
# the values — including the ones from the cleanup trap, which runs outside the
# subshell that exported them. The per-run env file is therefore the single
# source of truth and is re-sourced here on every call.
compose_for() {
  local project=$1; shift
  local envf="$LOG_ROOT/env-$project"
  if [ -f "$envf" ]; then
    set -a
    # shellcheck disable=SC1090  # generated, per-run, no-spaces values
    . "$envf"
    set +a
  fi
  docker compose -p "$project" -f "$COMPOSE_FILE" --project-directory . "$@"
}

shard_project() { printf 'reqogniloom-shard-%s-%s' "$1" "$RUN_ID"; }
shard_db()      { printf 'reqogniloom_shard_%s' "$1"; }
shard_bport()   { printf '%s' $(( BACKEND_PORT_BASE + 10 * $1 )); }
shard_fport()   { printf '%s' $(( FRONTEND_PORT_BASE + 10 * $1 )); }
shard_dir()     { printf '%s/shard-%s' "$LOG_ROOT" "$1"; }

# Remove every container/network/volume that carries this compose project
# label. Used (a) by the trap after a normal `down`, because a `down` that was
# itself interrupted can leave half-created containers behind, and (b) for
# leftovers of an older run, where no env file exists any more so `down` cannot
# interpolate `${E2E_SHARD_*}`. Selection is by label only — a foreign stack
# cannot match `com.docker.compose.project=<this project>`.
force_remove_project() {
  local project=$1 ids nets vols n
  ids=$(docker ps -aq --filter "label=com.docker.compose.project=$project" 2>/dev/null)
  if [ -n "$ids" ]; then
    # shellcheck disable=SC2086  # word-splitting the id list is intended
    docker rm -f $ids >/dev/null 2>&1 || true
  fi
  nets=$(docker network ls --format '{{.Name}}' 2>/dev/null | grep -E "^${project}[_-]" || true)
  for n in $nets; do docker network rm "$n" >/dev/null 2>&1 || true; done
  vols=$(docker volume ls --filter "label=com.docker.compose.project=$project" -q 2>/dev/null)
  if [ -n "$vols" ]; then
    # shellcheck disable=SC2086  # word-splitting the id list is intended
    docker volume rm -f $vols >/dev/null 2>&1 || true
  fi
  docker ps -aq --filter "label=com.docker.compose.project=$project" 2>/dev/null
}

# --- seed cluster + template cache ----------------------------------------
# The seed cluster is a FIXED project of its own (never `reqogniloom-shard-*`),
# because `CREATE DATABASE ... TEMPLATE` only works inside one cluster and the
# template has to outlive a run. See testing/docker-compose.e2e-seed.yml.
seed_compose() {
  docker compose -p "$SEED_PROJECT" -f "$SEED_COMPOSE_FILE" --project-directory . "$@"
}

# Container id of the seed cluster's postgres (not a name guess: compose decides
# the name, and `ps -q` always answers the current one).
seed_pg_container() {
  seed_compose ps -q postgres-seed 2>/dev/null | head -1
}

# Run SQL in the seed cluster as the superuser. psql lives in the postgres
# image, so all database-level operations (clone, drop, marker) are executed
# there rather than through Django — `CREATE DATABASE` cannot run inside a
# transaction, which rules out the ORM.
seed_psql() {
  local db=$1 sql=$2 cid
  cid=$(seed_pg_container)
  [ -n "$cid" ] || { fail "seed cluster is not running"; return 1; }
  docker exec -i "$cid" psql -U "${E2E_SHARD_DB_USER:-reqogniloom}" -d "$db" \
    -v ON_ERROR_STOP=1 -tAX -c "$sql"
}

# Kill every other backend on the named database(s). `DROP DATABASE` and
# `CREATE DATABASE ... TEMPLATE` both refuse to run while a session is attached,
# so a leftover connection (a shard backend from an interrupted run) must be
# cleared first — that is the "no active connections" guard the template relies
# on, made explicit.
seed_terminate() {
  local dbs=$1 list
  list=$(printf "'%s'," $dbs); list=${list%,}
  seed_psql postgres "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname IN ($list) AND pid <> pg_backend_pid();" >/dev/null 2>&1 || true
}

start_seed_stack() {
  # Set the flag BEFORE the `up`: if the start itself is interrupted, cleanup
  # must still know the stack may exist and take it down.
  SEED_STACK_UP=1
  seed_compose up -d --wait --wait-timeout 180 postgres-seed redis-seed \
    >>"$LOG_ROOT/seed-stack.log" 2>&1 || return 1
}

# Fingerprint of everything that makes a seeded database "the right one":
#   * every migration file (path + content) — a new/changed/removed migration
#     changes the schema;
#   * the three seed command modules — changed seed CONTENT must invalidate too,
#     otherwise a run would silently test an older fixture;
#   * the demo admin/MFA passwords — they are hashed INTO the seeded rows, so a
#     different password means a template that answers 401.
compute_seed_fingerprint() {
  local migrations seed_cmds pw_digest
  migrations=$(cd backend && find . -name '*.py' -path '*migrations*' | sort | xargs sha256sum)
  seed_cmds=$(sha256sum \
    backend/auth_tenancy/management/commands/seed_demo.py \
    backend/auth_tenancy/management/commands/seed_toothbrush.py \
    backend/attribute_definitions/management/commands/bootstrap_attribute_definitions.py)
  pw_digest=$(printf 'admin=%s\nmfa=%s\n' "$ADMIN_PW" "$MFA_PW" | sha256sum | cut -d' ' -f1)
  printf '%s\n%s\n%s\n' "$migrations" "$seed_cmds" "$pw_digest" | sha256sum | cut -d' ' -f1
}

# Fingerprint recorded inside the template database (empty when it does not
# exist or predates the marker table).
template_fingerprint() {
  seed_psql "$SEED_TEMPLATE_DB" \
    "SELECT fingerprint FROM e2e_seed_cache ORDER BY built_at DESC LIMIT 1;" 2>/dev/null \
    | tr -d '[:space:]'
}

template_migration_count() {
  (cd backend && find . -name '*.py' -path '*migrations*' | wc -l | tr -d ' ')
}

# Build the template: seed a throwaway database, stamp it, then promote it into
# the template name. Two-step on purpose — an interrupted build can never damage
# the template a previous run is still using, because the template is replaced
# only after the build finished AND the marker was written.
build_seed_template() {
  local fp=$1 started=$SECONDS migrations
  migrations=$(template_migration_count)
  log "seed cache: building template '$SEED_TEMPLATE_DB' (one-off seed, ~13min)"
  log "seed cache: fingerprint ${fp:0:16}… over ${migrations} migration files + seed commands + demo passwords"

  seed_terminate "$SEED_BUILD_DB $SEED_TEMPLATE_DB"
  seed_psql postgres "DROP DATABASE IF EXISTS $SEED_BUILD_DB;" >/dev/null || return 1
  seed_psql postgres "CREATE DATABASE $SEED_BUILD_DB;" >/dev/null || return 1

  # The seeding connection lives only as long as this one-shot container: once
  # it exits, the database has no sessions and is therefore cloneable.
  seed_compose --profile builder run --rm --no-deps \
    -e DB_NAME="$SEED_BUILD_DB" \
    -e SYSTEM_ADMIN_PASSWORD="$ADMIN_PW" \
    -e E2E_MFA_PASSWORD="$MFA_PW" \
    backend-seed sh -lc \
      'python manage.py migrate && python manage.py seed_demo && python manage.py seed_toothbrush && python manage.py bootstrap_attribute_definitions' \
    >>"$LOG_ROOT/template-build.log" 2>&1 || {
      fail "seed cache: template build failed (see $LOG_ROOT/template-build.log)"
      return 1
    }

  # Marker row: the fingerprint travels INSIDE the database, so it is copied
  # into every clone and cannot drift from the data it describes.
  seed_psql "$SEED_BUILD_DB" \
    "CREATE TABLE IF NOT EXISTS e2e_seed_cache (
       fingerprint text PRIMARY KEY NOT NULL,
       built_at timestamptz NOT NULL DEFAULT now(),
       migration_count integer NOT NULL,
       source_commit text
     );
     DELETE FROM e2e_seed_cache;
     INSERT INTO e2e_seed_cache (fingerprint, migration_count, source_commit)
       VALUES ('$fp', $migrations, '$(git rev-parse --short HEAD 2>/dev/null || echo unknown)');" \
    >/dev/null || { fail "seed cache: could not stamp the marker table"; return 1; }

  # Promote. Termination is repeated right before the copy: the only window in
  # which a session could reappear is between the build exit and here.
  seed_terminate "$SEED_BUILD_DB $SEED_TEMPLATE_DB"
  seed_psql postgres "DROP DATABASE IF EXISTS $SEED_TEMPLATE_DB;" >/dev/null || return 1
  seed_psql postgres "CREATE DATABASE $SEED_TEMPLATE_DB TEMPLATE $SEED_BUILD_DB;" >/dev/null || return 1
  seed_psql postgres "DROP DATABASE IF EXISTS $SEED_BUILD_DB;" >/dev/null || return 1

  printf 'TEMPLATE_RESULT=rebuilt\nTEMPLATE_FINGERPRINT=%s\nTEMPLATE_BUILD_SECONDS=%s\nMIGRATION_COUNT=%s\n' \
    "$fp" "$(( SECONDS - started ))" "$migrations" > "$LOG_ROOT/template.env"
  ok "seed cache: template built in $(( SECONDS - started ))s (fingerprint ${fp:0:16}…)"
}

# Make sure a usable template exists. Returns 0 when `TEMPLATE_READY=1`.
ensure_seed_template() {
  local fp current started=$SECONDS
  fp=$(compute_seed_fingerprint)
  current=$(template_fingerprint)

  if [ -n "$current" ] && [ "$current" = "$fp" ] && [ "$SEED_TEMPLATE_REBUILD" != "1" ]; then
    TEMPLATE_READY=1
    printf 'TEMPLATE_RESULT=hit\nTEMPLATE_FINGERPRINT=%s\nTEMPLATE_BUILD_SECONDS=0\nMIGRATION_COUNT=%s\n' \
      "$fp" "$(template_migration_count)" > "$LOG_ROOT/template.env"
    ok "seed cache: HIT (fingerprint ${fp:0:16}…) — shards get a ~1s database copy"
    return 0
  fi

  if [ "$SEED_TEMPLATE_REBUILD" = "1" ] && [ "$current" = "$fp" ]; then
    log "seed cache: E2E_SEED_TEMPLATE_REBUILD=1 — rebuilding although the fingerprint matches"
  elif [ -n "$current" ]; then
    log "seed cache: STALE (cached ${current:0:16}… != current ${fp:0:16}…) — rebuilding"
  else
    log "seed cache: no template found — first run pays the seed once"
  fi

  build_seed_template "$fp" || return 1
  TEMPLATE_READY=1
  return 0
}

# Clone the template into this shard's database. Measured cost: ~1-3s.
clone_shard_db() {
  local i=$1 db started
  db=$(shard_db "$i")
  started=$SECONDS
  seed_terminate "$db"
  seed_psql postgres "DROP DATABASE IF EXISTS $db;" >/dev/null || return 1
  seed_psql postgres "CREATE DATABASE $db TEMPLATE $SEED_TEMPLATE_DB;" >/dev/null || return 1
  printf 'SEED_KIND=clone\nSEED_SECONDS=%s\n' "$(( SECONDS - started ))" > "$(shard_dir "$i")/timing.env"
  log "shard $i: cloned database '$db' from the template in $(( SECONDS - started ))s"
}

# Fallback path (no template / E2E_SEED_TEMPLATE=0): full seed into this shard's
# database. Same commands as `make test-e2e-reseed`, just against DB_NAME of the
# shard instead of the core stack.
seed_shard_db_full() {
  local i=$1 db started
  db=$(shard_db "$i")
  started=$SECONDS
  seed_terminate "$db"
  seed_psql postgres "DROP DATABASE IF EXISTS $db;" >/dev/null || return 1
  seed_psql postgres "CREATE DATABASE $db;" >/dev/null || return 1
  compose_for "$(shard_project "$i")" run --rm --no-deps \
    -e SYSTEM_ADMIN_PASSWORD="$ADMIN_PW" \
    -e E2E_MFA_PASSWORD="$MFA_PW" \
    backend-e2e sh -lc \
      'python manage.py migrate && python manage.py seed_demo && python manage.py seed_toothbrush && python manage.py bootstrap_attribute_definitions' \
    >>"$(shard_dir "$i")/seed.log" 2>&1 || return 1
  printf 'SEED_KIND=full\nSEED_SECONDS=%s\n' "$(( SECONDS - started ))" > "$(shard_dir "$i")/timing.env"
  return 0
}

# Drop this shard's database. Called from the trap: shard databases are part of
# this run, the TEMPLATE is a cache and is deliberately left alone.
drop_shard_db() {
  local i=$1 db
  db=$(shard_db "$i")
  seed_terminate "$db" || return 0
  seed_psql postgres "DROP DATABASE IF EXISTS $db;" >/dev/null 2>&1 || true
}

# --- cleanup --------------------------------------------------------------
# Runs on EXIT/INT/TERM. Removes ONLY the projects this run registered, always
# with an explicit `-p` and an explicit file, so no other stack can match.
cleanup() {
  [ "$CLEANED" = 1 ] && return
  CLEANED=1
  trap - EXIT INT TERM

  # Stop the memory sampler before Docker work so its `docker stats` call
  # cannot interleave with `down`.
  if [ -n "$SAMPLER_PID" ]; then kill "$SAMPLER_PID" 2>/dev/null; wait "$SAMPLER_PID" 2>/dev/null; fi

  if [ "${#CREATED_PROJECTS[@]}" -eq 0 ]; then
    log "cleanup: no shard stacks were created"
    # The seed stack may still be up (e.g. the run died before phase 1 finished).
    seed_stack_down
    return
  fi

  log "cleanup: removing ${#CREATED_PROJECTS[@]} shard project(s): ${CREATED_PROJECTS[*]}"
  local project rc=0 left
  for project in "${CREATED_PROJECTS[@]}"; do
    # --volumes: this stack's ephemeral volumes (there are none by design, but
    # the anonymous frontend node_modules volume IS one).
    # --remove-orphans: one-shot `run` containers (`migrate`/seed runs that
    # were killed mid-flight) belong to this project too.
    # --timeout 5: a stuck container must not hold the teardown hostage — the
    # whole point of the trap is that it finishes.
    if ! compose_for "$project" down --volumes --remove-orphans --timeout 5 >"$LOG_ROOT/cleanup-$project.log" 2>&1; then
      warn "cleanup: 'down' returned non-zero for $project (see $LOG_ROOT/cleanup-$project.log)"
      rc=1
    fi
    # Belt and braces: a `down` that was interrupted (SIGKILL, daemon hiccup)
    # can leave half-created containers that compose no longer knows about —
    # measured once as two `frontend-e2e` containers stuck in "Created" and
    # surfacing only on the NEXT run's leftover check. Remove whatever still
    # carries this project's label, whatever its state.
    left=$(force_remove_project "$project")
    # Prove it is gone instead of trusting `down`'s exit code.
    if [ -n "$left" ]; then
      warn "cleanup: containers still present for $project: $(docker ps -a --filter "label=com.docker.compose.project=$project" --format '{{.Names}}' | tr '\n' ' ')"
      rc=1
    fi
  done

  # Drop this run's shard databases. They live in the shared seed cluster, so
  # their removal is NOT implied by `down --volumes` of the shard project: the
  # data sits in the seed volume, not in a per-shard one.
  local i
  for i in $(seq 1 "$SHARDS"); do drop_shard_db "$i"; done
  ok "cleanup: shard databases dropped (template '$SEED_TEMPLATE_DB' kept)"

  # A build that was interrupted (Ctrl-C, SIGTERM) leaves its scratch database
  # behind. It is not part of the cache — drop it, keep the template.
  if [ "$SEED_STACK_UP" = 1 ]; then
    seed_terminate "$SEED_BUILD_DB" || true
    seed_psql postgres "DROP DATABASE IF EXISTS $SEED_BUILD_DB;" >/dev/null 2>&1 || true
  fi

  # Shards are gone, so the seed cluster can go too — WITHOUT --volumes: the
  # named volume holds the seeded template, which is a cache meant for the next
  # run, not part of this one's footprint.
  seed_stack_down

  if [ "$rc" = 0 ]; then ok "cleanup: all shard stacks and volumes removed"; fi
  return 0
}

# Stop the seed cluster but keep its volume (the template cache). `down` without
# `--volumes` removes the container and the network and leaves the named volume
# untouched; the next run recreates them in a few seconds.
seed_stack_down() {
  [ "$SEED_STACK_UP" = 1 ] || return 0
  if seed_compose down --remove-orphans --timeout 5 >>"$LOG_ROOT/seed-stack.log" 2>&1; then
    log "cleanup: seed cluster stopped; template '$SEED_TEMPLATE_DB' preserved in volume reqogniloom-e2e-seed-data"
  else
    warn "cleanup: 'down' of the seed cluster returned non-zero (see $LOG_ROOT/seed-stack.log)"
  fi
  return 0
}
trap 'cleanup' EXIT
trap 'fail "interrupted (SIGINT) — tearing down shard stacks"; exit 130' INT
trap 'fail "terminated (SIGTERM) — tearing down shard stacks"; exit 143' TERM

# --- preflight ------------------------------------------------------------
port_in_use() {
  ss -ltnH 2>/dev/null | awk '{print $4}' | grep -qE "[:.]$1$"
}

detect_leftovers() {
  docker ps -a --format '{{.Label "com.docker.compose.project"}}' 2>/dev/null \
    | grep -E '^reqogniloom-shard-' | sort -u
}

preflight() {
  command -v docker >/dev/null 2>&1 || die "docker is not installed"
  docker info >/dev/null 2>&1 || die "the Docker daemon is not reachable"
  docker compose version >/dev/null 2>&1 || die "docker compose (v2) is not available"
  [ -f "$COMPOSE_FILE" ] || die "missing $COMPOSE_FILE"
  [ -f "$SEED_COMPOSE_FILE" ] || die "missing $SEED_COMPOSE_FILE"
  [ -f .env ] || die "missing .env at the repo root (the shard backend inherits it)"
  [ -f e2e/node_modules/@playwright/test/cli.js ] || die "e2e dependencies are missing — run 'cd e2e && npm install'"
  local backend_image=${E2E_SHARD_BACKEND_IMAGE:-reqogniloom-backend:dev}
  local frontend_image=${E2E_SHARD_FRONTEND_IMAGE:-reqogniloom-frontend:dev}
  docker image inspect "$backend_image" >/dev/null 2>&1 \
    || die "image '$backend_image' is missing — build the dev images once with 'make up' (or 'make build')"
  docker image inspect "$frontend_image" >/dev/null 2>&1 \
    || die "image '$frontend_image' is missing — build the dev images once with 'make up' (or 'make build')"

  case "$SHARDS" in
    ''|*[!0-9]*) die "E2E_SHARDS must be an integer, got '$SHARDS'" ;;
  esac
  [ "$SHARDS" -ge 1 ] || die "E2E_SHARDS must be >= 1"
  case "$SEED_TEMPLATE_MODE" in
    0|1) ;;
    *) die "E2E_SEED_TEMPLATE must be 0 or 1, got '$SEED_TEMPLATE_MODE'" ;;
  esac
  if [ "$SHARDS" -gt "$MAX_SHARDS" ]; then
    die "E2E_SHARDS=$SHARDS exceeds the hard cap of $MAX_SHARDS (each stack costs ~2.5 GiB; use CI for more)"
  fi
  if [ "$SHARDS" -eq 1 ]; then
    warn "E2E_SHARDS=1 makes this a slower, isolated copy of 'make test-e2e' — that reference run is the certification mode"
  fi

  # A leftover project from a previous run would fight over host ports and RAM,
  # and (worse) a half-dead stack would answer the preconditions with stale
  # data. Refuse, and name the exact command that cleans it.
  local leftovers
  leftovers=$(detect_leftovers)
  if [ -n "$leftovers" ]; then
    if [ "${E2E_SHARD_CLEAN:-0}" = "1" ]; then
      warn "removing leftover shard project(s): $(echo "$leftovers" | tr '\n' ' ')"
      local p
      while IFS= read -r p; do
        [ -z "$p" ] && continue
        # No env file exists for an older run, so `down` cannot interpolate the
        # compose file's ${E2E_SHARD_*} — remove by compose project label.
        force_remove_project "$p" >/dev/null
      done <<< "$leftovers"
      leftovers=$(detect_leftovers)
      [ -z "$leftovers" ] || die "leftover shard project(s) still present after cleanup: $leftovers"
    else
      die "leftover shard stack(s) still up: $(echo "$leftovers" | tr '\n' ' ')
     A shard run needs its ports and RAM to itself. Clean them explicitly with:
       docker compose -p <project> -f $COMPOSE_FILE --project-directory . down -v --remove-orphans
     or re-run with E2E_SHARD_CLEAN=1 to have this script remove exactly those projects."
    fi
  fi

  # Host ports, one per shard for backend and frontend.
  local i port
  for i in $(seq 1 "$SHARDS"); do
    for port in "$(shard_bport "$i")" "$(shard_fport "$i")"; do
      if port_in_use "$port"; then
        die "host port $port (shard $i) is already in use — pick another base with E2E_BACKEND_PORT_BASE/E2E_FRONTEND_PORT_BASE"
      fi
    done
  done

  # RAM: measured, not assumed. A shard stack measured ~2.2-2.8 GiB at peak
  # (backend ~0.6 GiB, Vite ~1.3 GiB, postgres ~0.15 GiB, plus one Chromium
  # ~0.5 GiB). Refuse to start a run that cannot fit instead of letting the
  # kernel pick a victim (swap is usually already full on a dev box).
  local per_shard_mb=2600 avail_mb load1
  avail_mb=$(awk '/^MemAvailable:/ {printf "%d", $2/1024}' /proc/meminfo)
  load1=$(awk '{printf "%d", $1*100}' /proc/loadavg)
  log "host: ${avail_mb} MiB available, load1=$(( load1 / 100 )).$(( load1 % 100 )), ${SHARDS} shard(s) x ~${per_shard_mb} MiB"
  if [ $(( SHARDS * per_shard_mb )) -gt "$avail_mb" ]; then
    if [ "${E2E_ALLOW_TIGHT_RAM:-0}" = "1" ]; then
      warn "RAM estimate exceeded (${SHARDS} x ${per_shard_mb} MiB > ${avail_mb} MiB) — proceeding because E2E_ALLOW_TIGHT_RAM=1"
    else
      die "not enough RAM: ${SHARDS} shards need ~$(( SHARDS * per_shard_mb )) MiB, ${avail_mb} MiB available.
     Reduce E2E_SHARDS, free memory (stop other stacks), or override with E2E_ALLOW_TIGHT_RAM=1."
    fi
  fi
}

# --- stack lifecycle ------------------------------------------------------
stack_up() {
  local i=$1 project db bport fport dir
  project=$(shard_project "$i"); db=$(shard_db "$i")
  bport=$(shard_bport "$i"); fport=$(shard_fport "$i")
  dir=$(shard_dir "$i")

  log "shard $i: project=$project db=$db backend=127.0.0.1:$bport frontend=127.0.0.1:$fport"

  # Nothing to export here: compose_for() sources $LOG_ROOT/env-$project, which
  # the parent shell wrote before launching this (sub)shell.

  # Redis first (the only in-project dependency left — postgres is the shared
  # seed cluster), then the database, then the two HTTP services.
  #
  # `--wait-timeout` bounds every wait: without it a hung start blocks until the
  # operator gives up, which is exactly how one bad run looks like "the script
  # is slow" instead of "this shard's stack does not come up".
  compose_for "$project" up -d --wait --wait-timeout 180 redis-e2e >>"$dir/stack.log" 2>&1 || return 1

  # Database: a ~1s template clone when the cache is usable, otherwise the full
  # ~13min seed (first run, or E2E_SEED_TEMPLATE=0). Either way this shard ends
  # up with its OWN database — nothing is shared but the server process.
  if [ "$TEMPLATE_READY" = 1 ]; then
    clone_shard_db "$i" >>"$dir/stack.log" 2>&1 || return 1
  else
    seed_shard_db_full "$i" >>"$dir/stack.log" 2>&1 || return 1
  fi

  compose_for "$project" up -d --wait --wait-timeout 300 backend-e2e frontend-e2e >>"$dir/stack.log" 2>&1 || return 1

  # Stack-level precondition probe from the HOST, i.e. through the published
  # ports exactly like the browser will. Playwright's globalSetup repeats this
  # per shard; doing it here turns "one shard hangs for 20 minutes" into an
  # immediate, correctly-attributed failure.
  local attempt
  for attempt in $(seq 1 60); do
    if curl -fsS -m 5 "http://127.0.0.1:$bport/health/" >/dev/null 2>&1 \
       && curl -fsS -m 5 "http://127.0.0.1:$fport/" >/dev/null 2>&1; then
      break
    fi
    sleep 2
    if [ "$attempt" = 60 ]; then
      fail "shard $i: stack did not answer /health/ + / on the published ports (see $dir/stack.log)"
      return 1
    fi
  done

  # Warm Vite's dependency optimizer BEFORE any test runs.
  #
  # Every shard gets a fresh cache directory (see the compose file), so the
  # first page load pays the esbuild pre-bundle of ~230 dep chunks (41 MB,
  # measured 20-40s on a loaded host) while the app's module graph is not yet
  # runnable. Inside a test that surfaces as "no #username-input on /login" or a
  # page stuck on "Restoring session…" — a flaky, misattributed red that has
  # nothing to do with the code under test. Here it is one bounded wait instead.
  curl -fsS -m 120 "http://127.0.0.1:$fport/src/main.tsx" >/dev/null 2>&1 || true
  local waited=0
  while [ ! -f "$dir/vite-cache/deps/_metadata.json" ] && [ "$waited" -lt 180 ]; do
    sleep 2
    waited=$(( waited + 2 ))
  done
  if [ -f "$dir/vite-cache/deps/_metadata.json" ]; then
    log "shard $i: Vite dependency cache warm (${waited}s)"
  else
    warn "shard $i: Vite dependency cache did not settle within 180s — the first tests may be slow"
  fi
  return 0
}

# --- playwright -----------------------------------------------------------
run_shard_tests() {
  local i=$1 total=$2 project dir bport fport rc extra=()
  project=$(shard_project "$i"); dir=$(shard_dir "$i")
  bport=$(shard_bport "$i"); fport=$(shard_fport "$i")

  if [ -n "${E2E_ONLY:-}" ]; then read -r -a extra <<< "$E2E_ONLY"; fi
  if [ -n "${E2E_GREP:-}" ]; then extra+=("--grep" "$E2E_GREP"); fi
  if [ -n "${E2E_EXTRA_ARGS:-}" ]; then local more=(); read -r -a more <<< "$E2E_EXTRA_ARGS"; extra+=("${more[@]}"); fi

  (
    cd "$REPO_ROOT/e2e" || exit 99
    FRONTEND_URL="http://127.0.0.1:$fport" \
    BACKEND_URL="http://127.0.0.1:$bport" \
    E2E_ADMIN_PASSWORD="$ADMIN_PW" \
    E2E_MFA_PASSWORD="$MFA_PW" \
    E2E_AUTH_STORAGE_STATE="$dir/auth/admin.json" \
    PLAYWRIGHT_JSON_OUTPUT_NAME="$dir/results.json" \
    node node_modules/@playwright/test/cli.js test \
      --shard="$i/$total" \
      --output="$dir/test-results" \
      --reporter=list \
      --reporter=json \
      "${extra[@]}" \
      >"$dir/playwright.log" 2>&1
  )
  local rc=$?
  printf '%s' "$rc" > "$dir/test.rc"
  # Post-mortem snapshot BEFORE cleanup destroys the evidence: the runner's
  # output says WHICH test failed, the service logs say why (a 500 traceback, a
  # redis hiccup, a slow query). Cheap, and the alternative is re-running 16
  # minutes of bring-up to see a log line.
  compose_for "$project" logs --no-color --tail=400 >"$dir/services.log" 2>&1 || true
  if [ "$rc" = 0 ]; then ok "shard $i/$total: playwright exited 0"; else fail "shard $i/$total: playwright exited $rc (see $dir/playwright.log)"; fi
  return 0
}

# --- memory sampling ------------------------------------------------------
start_sampler() {
  (
    while :; do
      printf '%s\n' "--- $(date -u +%H:%M:%S)"
      # `docker stats` does NOT support `.Label` (unlike `docker ps`): the format
      # context has no Label field. Sample the container NAME and map it back to
      # shard/service in the summary — names are `<project>-<service>-1`.
      docker stats --no-stream --format '{{.Name}}|{{.MemUsage}} {{.CPUPerc}}' 2>/dev/null \
        | grep -E '^reqogniloom-shard-' || true
      sleep 10
    done
  ) >>"$LOG_ROOT/mem.log" 2>&1 &
  SAMPLER_PID=$!
}

# --- summary --------------------------------------------------------------
print_summary() {
  local rc_total=$1
  python3 - "$LOG_ROOT" "$SHARDS" "$SECONDS" "$rc_total" "$RUN_ID" <<'PY'
import json, os, re, sys

log_root, shards, wall, rc_total, run_id = sys.argv[1], int(sys.argv[2]), int(sys.argv[3]), int(sys.argv[4]), sys.argv[5]
rows, problems, totals = [], [], {"passed": 0, "failed": 0, "skipped": 0, "flaky": 0, "tests": 0}


def read_env_file(path):
    """Tiny KEY=VALUE reader (no eval, no shell sourcing)."""
    out = {}
    try:
        with open(path, encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, v = line.split("=", 1)
                out[k.strip()] = v.strip()
    except FileNotFoundError:
        pass
    return out


for i in range(1, shards + 1):
    d = os.path.join(log_root, f"shard-{i}")
    stats, err = None, None
    try:
        with open(os.path.join(d, "results.json"), encoding="utf-8") as fh:
            stats = json.load(fh).get("stats", {})
    except FileNotFoundError:
        err = "no JSON report (run crashed before reporting)"
    except json.JSONDecodeError as exc:
        err = f"unreadable JSON report: {exc}"

    try:
        rc = int(open(os.path.join(d, "test.rc"), encoding="utf-8").read().strip())
    except (FileNotFoundError, ValueError):
        rc = None

    if stats is None:
        rows.append((i, rc, err, 0, 0, 0, 0))
        problems.append(f"shard {i}: {err}")
        continue

    passed = int(stats.get("expected", 0))
    failed = int(stats.get("unexpected", 0))
    skipped = int(stats.get("skipped", 0))
    flaky = int(stats.get("flaky", 0))
    total = passed + failed + skipped + flaky
    totals["passed"] += passed; totals["failed"] += failed
    totals["skipped"] += skipped; totals["flaky"] += flaky; totals["tests"] += total

    note = ""
    # Empty-shard guard: a shard that ran nothing is not a pass. It silently
    # halves coverage, and `--shard` can produce it whenever N > number of
    # test files (or when a filter narrows the suite too far).
    if total == 0:
        note = "EMPTY SHARD — no test was assigned (N > number of test files?)"
        problems.append(f"shard {i}: {note}")
    elif failed:
        problems.append(f"shard {i}: {failed} failing test(s)")
    if rc not in (0, None) and failed == 0 and total > 0:
        problems.append(f"shard {i}: non-zero exit ({rc}) without a failing test — check the log")

    rows.append((i, rc, note or "ok", passed, failed, skipped, flaky))

print()
print("=" * 78)
print(f" E2E sharded summary — run {run_id}")
print("=" * 78)
print(f"{'shard':>5} {'rc':>4} {'pass':>6} {'fail':>6} {'skip':>6} {'flaky':>6}  note")
print("-" * 78)
for i, rc, note, p, f, s, fl in rows:
    print(f"{i:>5} {('-' if rc is None else rc):>4} {p:>6} {f:>6} {s:>6} {fl:>6}  {note}")
print("-" * 78)
print(f"{'ALL':>5} {'':>4} {totals['passed']:>6} {totals['failed']:>6} "
      f"{totals['skipped']:>6} {totals['flaky']:>6}  {totals['tests']} test(s)")
print(f"wall clock: {wall // 60}m{wall % 60:02d}s across {shards} shard(s)")

# Seed cache: what the template did for this run, and what each shard paid for
# its database. This is THE number the template exists for.
tpl = read_env_file(os.path.join(log_root, "template.env"))
if tpl:
    result = tpl.get("TEMPLATE_RESULT", "?")
    fp = tpl.get("TEMPLATE_FINGERPRINT", "")[:16]
    build_s = tpl.get("TEMPLATE_BUILD_SECONDS", "0")
    mig = tpl.get("MIGRATION_COUNT", "?")
    label = {
        "hit": "HIT — reused, no seed paid",
        "rebuilt": "MISS — rebuilt once",
        "bypassed": "BYPASSED (E2E_SEED_TEMPLATE=0)",
    }.get(result, result)
    print(f"\nseed cache: {label}")
    if fp:
        print(f"  fingerprint {fp}… over {mig} migration files")
    if result == "rebuilt":
        print(f"  template build: {build_s}s (one-off)")
    clones = []
    for i in range(1, shards + 1):
        t = read_env_file(os.path.join(log_root, f"shard-{i}", "timing.env"))
        if t:
            clones.append(f"shard {i}: {t.get('SEED_KIND', '?')} {t.get('SEED_SECONDS', '?')}s")
    if clones:
        print("  per-shard database: " + "; ".join(clones))

# Peak memory per shard stack, from the 10s samples taken while the run was up.
# Container names are `<project>-<service>-1`; `docker stats` exposes no labels.
mem_path = os.path.join(log_root, "mem.log")
if os.path.exists(mem_path):
    mult = {"B": 1 / 1048576, "KiB": 1 / 1024, "MiB": 1, "GiB": 1024,
            "KB": 1 / 1000, "MB": 1, "GB": 1000}
    peak = {}
    for line in open(mem_path, encoding="utf-8", errors="replace"):
        m = re.match(
            r"^reqogniloom-shard-(\d+)-.*?-(backend|frontend|postgres|redis)-e2e-1"
            r"\|(\d+\.?\d*)([KMGT]i?B) /",
            line.strip(),
        )
        if not m:
            continue
        shard, service = int(m.group(1)), m.group(2)
        val, unit = float(m.group(3)), m.group(4)
        stack = peak.setdefault(shard, {})
        stack[service] = max(stack.get(service, 0.0), val * mult.get(unit, 1))
    if peak:
        print("\npeak memory per shard stack (sampled every 10s while the stack was up):")
        for shard in sorted(peak):
            stack = peak[shard]
            detail = ", ".join(f"{n}={v:.0f}MiB" for n, v in sorted(stack.items()))
            print(f"  shard {shard}: {sum(stack.values()):.0f} MiB total  ({detail})")

print()
if problems:
    print("PROBLEMS:")
    for p in problems:
        print(f"  - {p}")
    print("\nRESULT: FAILED")
else:
    print("RESULT: all shards green, no empty shard")
print(f"logs: {log_root}")
sys.exit(0 if (not problems and rc_total == 0) else 1)
PY
}

# --- leftovers-only mode --------------------------------------------------
# `bash scripts/e2e-sharded.sh --clean-leftovers` / `make test-e2e-sharded-clean`.
# Removes every `reqogniloom-shard-*` compose project that is still around from
# an interrupted run, and exits. It never starts anything, so it is safe to run
# at any time — and it is the only code path allowed to touch another run's
# projects (still by exact project label).
clean_leftovers_only() {
  mkdir -p "$LOG_ROOT" 2>/dev/null || true
  local leftovers p found=0
  leftovers=$(detect_leftovers)
  if [ -z "$leftovers" ]; then
    log "no reqogniloom-shard-* projects found — nothing to clean"
    return 0
  fi
  while IFS= read -r p; do
    [ -z "$p" ] && continue
    found=1
    log "removing $p"
    if [ -n "$(force_remove_project "$p")" ]; then
      warn "containers of $p survived removal"
      return 1
    fi
  done <<< "$leftovers"
  leftovers=$(detect_leftovers)
  [ -z "$leftovers" ] && { ok "all leftover shard projects removed"; return 0; }
  warn "still present: $leftovers"
  return 1
}

# `bash scripts/e2e-sharded.sh --drop-template`
# Deletes the cached seed template and its cluster (volume included). This is the
# ONLY code path that removes the seed volume; a normal run's teardown never
# touches it, because the template is the cache that makes the next run fast.
drop_template_only() {
  mkdir -p "$LOG_ROOT" 2>/dev/null || true
  if ! docker volume ls --format '{{.Name}}' | grep -qx 'reqogniloom-e2e-seed-data'; then
    log "no seed cache found (volume reqogniloom-e2e-seed-data does not exist)"
  else
    # `down -v` removes the container, the network AND the named volume.
    seed_compose down --volumes --remove-orphans --timeout 5 >>"$LOG_ROOT/seed-stack.log" 2>&1 || true
    if docker volume ls --format '{{.Name}}' | grep -qx 'reqogniloom-e2e-seed-data'; then
      warn "volume reqogniloom-e2e-seed-data survived 'down -v'"
      return 1
    fi
    ok "seed cache dropped — the next run rebuilds the template (~13min, once)"
  fi
  return 0
}

# --- main -----------------------------------------------------------------
main() {
  resolve_demo_passwords
  mkdir -p "$LOG_ROOT" || die "cannot create $LOG_ROOT"
  preflight
  log "run $RUN_ID: ${SHARDS} shard(s), logs in $LOG_ROOT"

  # The seed step is what makes each stack testable; measure it, because it is
  # the one part of a sharded run that does not shrink with sharding.
  local i
  for i in $(seq 1 "$SHARDS"); do
    local project
    project=$(shard_project "$i")
    [ -d "$(shard_dir "$i")" ] || mkdir -p "$(shard_dir "$i")"
    # Register in the PARENT shell, before any compose call: the parallel
    # bring-up runs in subshells, so an append there would never reach the
    # cleanup trap. Registering here means a half-started stack is still torn
    # down.
    CREATED_PROJECTS+=("$project")
    # One env file per project: these are exactly the variables the compose
    # file interpolates with `:?`, so `up`, the seed run, the test run and the
    # trap's `down` all address the same ports and the same database. Values
    # are plain (no spaces), so this file is safe to `source`.
    printf 'E2E_SHARD_PROJECT=%s\nE2E_SHARD_DB=%s\nE2E_SHARD_BACKEND_PORT=%s\nE2E_SHARD_FRONTEND_PORT=%s\nE2E_SHARD_CSRF_ORIGINS=http://127.0.0.1:%s,http://localhost:%s\nE2E_SHARD_VITE_CACHE=%s\n' \
      "$project" "$(shard_db "$i")" "$(shard_bport "$i")" "$(shard_fport "$i")" \
      "$(shard_fport "$i")" "$(shard_fport "$i")" "$(shard_dir "$i")/vite-cache" > "$LOG_ROOT/env-$project"
    # Per-shard Vite dep-optimizer cache (see the compose file): a fresh empty
    # directory per run, inside .tmp/ so the run's logs and its scratch state
    # live together.
    mkdir -p "$(shard_dir "$i")/vite-cache"
    # Human-readable copy for the summary / manual debugging.
    cp "$LOG_ROOT/env-$project" "$(shard_dir "$i")/stack.env"
  done

  start_sampler

  # The seed cluster must exist BEFORE any shard starts: the shard's compose
  # file joins its network as an `external` network, and compose refuses to
  # start a service on a network that does not exist yet.
  log "phase 0/3: seed cache (template database)"
  if [ "$SEED_TEMPLATE_MODE" = "0" ]; then
    log "seed cache: E2E_SEED_TEMPLATE=0 — every shard gets a full seed (no cache)"
    printf 'TEMPLATE_RESULT=bypassed\nTEMPLATE_BUILD_SECONDS=0\n' > "$LOG_ROOT/template.env"
    # The cluster is still required (it hosts the shard databases).
    start_seed_stack || { fail "seed cluster did not start (see $LOG_ROOT/seed-stack.log)"; print_summary 1 || true; return 1; }
  else
    start_seed_stack || { fail "seed cluster did not start (see $LOG_ROOT/seed-stack.log)"; print_summary 1 || true; return 1; }
    ensure_seed_template || { fail "seed template is not usable"; print_summary 1 || true; return 1; }
  fi

  log "phase 1/3: bringing up ${SHARDS} stack(s) and seeding"
  local up_rc_total=0 i rc pid
  local up_pids=()
  if [ "$PARALLEL_UP" = "1" ]; then
    for i in $(seq 1 "$SHARDS"); do
      ( stack_up "$i"; printf '%s' "$?" > "$(shard_dir "$i")/up.rc" ) &
      # Collect PIDs instead of a bare `wait`: the memory sampler started
      # above is a child of this shell too, and it runs until cleanup —
      # a bare `wait` would block here forever (measured: it looked exactly
      # like "the seed is still running" long after every stack was healthy).
      up_pids+=("$!")
    done
    for pid in "${up_pids[@]}"; do wait "$pid"; done
  else
    for i in $(seq 1 "$SHARDS"); do
      stack_up "$i"; printf '%s' "$?" > "$(shard_dir "$i")/up.rc"
    done
  fi
  for i in $(seq 1 "$SHARDS"); do
    rc=$(cat "$(shard_dir "$i")/up.rc" 2>/dev/null || echo 1)
    if [ "$rc" != 0 ]; then fail "shard $i: stack bring-up/seed failed"; up_rc_total=1; fi
  done
  if [ "$up_rc_total" != 0 ]; then
    print_summary 1 || true
    return 1
  fi
  ok "phase 1/3: ${SHARDS} stack(s) up and seeded"

  log "phase 2/3: running one --shard per stack in parallel"
  local test_pids=() i rc pid
  for i in $(seq 1 "$SHARDS"); do
    run_shard_tests "$i" "$SHARDS" &
    test_pids+=("$!")
  done
  for pid in "${test_pids[@]}"; do wait "$pid"; done

  log "phase 3/3: summary"
  local test_rc_total=0
  for i in $(seq 1 "$SHARDS"); do
    rc=$(cat "$(shard_dir "$i")/test.rc" 2>/dev/null || echo 1)
    [ "$rc" = 0 ] || test_rc_total=1
  done
  print_summary "$test_rc_total"
  return $?
}

case "${1:-}" in
  --clean-leftovers) clean_leftovers_only ;;
  --drop-template) drop_template_only ;;
  *) main "$@" ;;
esac
rc=$?
exit $rc
