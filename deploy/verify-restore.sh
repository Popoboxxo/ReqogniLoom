#!/usr/bin/env bash
# ReqogniLoom — atomic restore smoke gate (ADR-012, DATA-01).
#
# WHAT THIS PROVES
#   A backup is only proven by restoring it (ADR-012). This gate:
#     1. extracts the REAL inlined `postgres-backup` command block out of
#        deploy/docker-compose.yml (it cannot pass against a block that is not
#        the one that actually runs),
#     2. runs it against a throwaway SOURCE Postgres that holds 15 tables with
#        known row counts plus a pgvector (vector(3)) column,
#     3. restores the produced `.sql.gz` ATOMICALLY (`psql --single-transaction`,
#        `ON_ERROR_STOP=1`) into a separate throwaway TARGET Postgres,
#     4. asserts 15/15 tables have identical row counts, the vector column
#        survived, and the restore log contains 0 errors,
#     4a. applies the idempotent post-restore role/grant/definer-ownership ensure
#        step (deploy/postgres/ensure-roles-grants.sql, #2701) and asserts the
#        companion `.roles.sql` artifact exists without password verifiers,
#     4b. asserts roles/attributes, app table/sequence grants + default
#        privileges, SECURITY DEFINER function ownership, and the extension,
#     5. injects a deliberate error into a third restore and asserts the single
#        transaction rolled back — no half-restored database is left behind.
#
#   The live database is never contacted. Every Postgres here is a throwaway
#   container on a private network, removed on exit. The dump travels through a
#   disposable named volume, so no host path is ever bind-mounted.
#
# USAGE
#   deploy/verify-restore.sh
#   Requires: bash, docker, python3 or python (stdlib only). Run from anywhere.
#
# EXIT STATUS
#   0 = restore gate passed. 1 = at least one assertion failed.

set -euo pipefail

# Git for Windows' MSYS layer rewrites container paths in argv (e.g. the
# `/backups` in `--mount target=...`) into host paths like `C:/Program Files/...`,
# which Docker rejects. Disable that rewrite; this is a no-op on Linux/CI.
export MSYS_NO_PATHCONV=1
export MSYS2_ARG_CONV_EXCL='*'

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
COMPOSE_FILE="${REPO_ROOT}/deploy/docker-compose.yml"

# `--project-directory`/`-f` need a host path the Windows Docker CLI can read;
# with conversion disabled above, translate them explicitly when running under
# Git for Windows. On Linux cygpath does not exist and the path is used as-is.
if command -v cygpath >/dev/null 2>&1; then
  COMPOSE_ARG="$(cygpath -w "${COMPOSE_FILE}")"
  REPO_ARG="$(cygpath -w "${REPO_ROOT}")"
else
  COMPOSE_ARG="${COMPOSE_FILE}"
  REPO_ARG="${REPO_ROOT}"
fi
PG_IMAGE="${RESTORE_SMOKE_PG_IMAGE:-pgvector/pgvector:pg16@sha256:484e838076e04939d27d3e176e91c86eea96236126023be8d3059761122e579f}"
NET="reqlo-restore-smoke-$$"
SRC="reqlo-restore-smoke-src-$$"
TGT="reqlo-restore-smoke-tgt-$$"
VOL="reqlo-restore-smoke-dump-$$"
WORK="$(mktemp -d)"
EXPECTED_TABLES=15
DB_APP_ROLE="reqogniloom_app"
DB_DEFINER_ROLE="reqogniloom_definer"
DB_ARCHIVER_ROLE="reqogniloom_archiver"
APP_TEST_VALUE="smoke-app-value"
ENSURE_SQL="${REPO_ROOT}/deploy/postgres/ensure-roles-grants.sql"

failures=0
pass() { printf '  \033[32mPASS\033[0m  %s\n' "$1"; }
fail() { printf '  \033[31mFAIL\033[0m  %s\n' "$1"; failures=$((failures + 1)); }

cleanup() {
  docker rm -fv "${SRC}" "${TGT}" >/dev/null 2>&1 || true
  docker volume rm -f "${VOL}" >/dev/null 2>&1 || true
  docker network rm "${NET}" >/dev/null 2>&1 || true
  rm -rf "${WORK}"
}
trap cleanup EXIT

command -v docker >/dev/null 2>&1 || {
  echo "ERROR: docker is required but not on PATH" >&2
  exit 1
}
# Prefer a Python that actually runs: on Windows, `command -v python3` finds
# the Microsoft Store alias stub, which only prints an install hint. Probe each
# candidate functionally instead of trusting PATH order.
PYBIN=""
for candidate in python python3 py; do
  if command -v "${candidate}" >/dev/null 2>&1 \
    && "${candidate}" -c 'import json' >/dev/null 2>&1; then
    PYBIN="${candidate}"
    break
  fi
done
if [ -z "${PYBIN}" ]; then
  echo "ERROR: a working python3 or python is required but was not found on PATH" >&2
  exit 1
fi
if [ ! -f "${ENSURE_SQL}" ]; then
  echo "ERROR: post-restore ensure artifact missing: ${ENSURE_SQL}" >&2
  exit 1
fi

wait_ready() {
  local container="$1" i
  for i in $(seq 1 60); do
    # pg_isready alone is not enough: during initdb Postgres can accept a
    # readiness probe briefly before the final restart. Require a real query to
    # succeed so schema creation does not hit the initdb shutdown window.
    if docker exec "${container}" pg_isready -U smoke -d smoke >/dev/null 2>&1 \
      && docker exec "${container}" psql -U smoke -d smoke -tAc 'SELECT 1' >/dev/null 2>&1; then
      return 0
    fi
    sleep 2
  done
  echo "ERROR: ${container} did not become query-ready within 120s" >&2
  return 1
}

# Per-table row count, one `table=count` line per user table, sorted.
COUNT_SQL="SELECT relname || '=' || (xpath('/row/count/text()', query_to_xml('SELECT count(*) AS count FROM ' || quote_ident(relname), false, true, '')))[1]::text FROM pg_stat_user_tables ORDER BY relname;"

echo "ReqogniLoom atomic restore smoke (ADR-012)"
echo "compose file: ${COMPOSE_FILE}"
echo

# ── 1. extract the REAL sidecar command block from the compose file ──────────
# Same idea as deploy/verify-backup-command.sh: read the resolved Compose model
# (so `$$` escaping is handled the way Compose handles it), take the actual
# command the `postgres-backup` service runs, and execute THAT.
# stdout is redirected by the caller (MSYS-style path), so the script never has
# to open a Git-for-Windows path from native Python.
"${PYBIN}" - "${COMPOSE_ARG}" "${REPO_ARG}" >"${WORK}/backup_run.sh" <<'PY'
import json
import subprocess
import sys

compose_file, repo_root = sys.argv[1], sys.argv[2]
raw = subprocess.check_output(
    [
        "docker", "compose", "-f", compose_file,
        "--project-directory", repo_root,
        "config", "--format", "json",
    ],
    text=True,
)
compose = json.loads(raw)
command = compose["services"]["postgres-backup"]["command"]
if isinstance(command, list):
    command = "\n".join(command)
assert "$$" in command, "no Compose-escaped dollars found — did the block change shape?"
# Bytes, not text: Windows Python's text stdout would turn every \n into \r\n
# and the POSIX script would die on `$'\r'`.
sys.stdout.buffer.write(command.replace("$$", "$").replace("\r\n", "\n").encode("utf-8"))
PY

# ── 2. isolated SOURCE and TARGET Postgres ───────────────────────────────────
echo "[setup] private network ${NET}, throwaway source + target Postgres"
docker network create "${NET}" >/dev/null
docker volume create "${VOL}" >/dev/null
docker run -d --name "${SRC}" --network "${NET}" --network-alias source \
  -e POSTGRES_DB=smoke -e POSTGRES_USER=smoke -e POSTGRES_PASSWORD=smoke \
  "${PG_IMAGE}" >/dev/null
docker run -d --name "${TGT}" --network "${NET}" --network-alias target \
  -e POSTGRES_DB=smoke -e POSTGRES_USER=smoke -e POSTGRES_PASSWORD=smoke \
  "${PG_IMAGE}" >/dev/null
wait_ready "${SRC}"
wait_ready "${TGT}"

# 15 tables with distinct, deterministic row counts; smoke_t15 is empty on
# purpose (pg_dump emits a COPY block for empty tables too, and the restore must
# reproduce the empty table as well). All tables carry a pgvector column.
docker exec -i "${SRC}" psql -U smoke -d smoke -v ON_ERROR_STOP=1 -q <<'SQL'
CREATE EXTENSION IF NOT EXISTS vector;
DO $$
DECLARE i int;
BEGIN
  FOR i IN 1..15 LOOP
    EXECUTE format(
      'CREATE TABLE smoke_t%s (id serial PRIMARY KEY, name text, embedding vector(3))',
      lpad(i::text, 2, '0'));
    EXECUTE format(
      'INSERT INTO smoke_t%s (name, embedding) SELECT %L || g, ''[1,2,3]''::vector FROM generate_series(1, %s) g',
      lpad(i::text, 2, '0'), 'row', CASE WHEN i = 15 THEN 0 ELSE i * 100 END);
  END LOOP;
END $$;

-- Production-shaped least-privilege role/grant/ownership fixture (#2701).
CREATE ROLE reqogniloom_app WITH LOGIN NOSUPERUSER NOBYPASSRLS
  NOCREATEDB NOCREATEROLE NOREPLICATION PASSWORD 'smoke-app-value';
CREATE ROLE reqogniloom_definer WITH NOLOGIN NOSUPERUSER BYPASSRLS
  NOCREATEDB NOCREATEROLE NOREPLICATION;
CREATE ROLE reqogniloom_archiver WITH NOLOGIN NOSUPERUSER NOBYPASSRLS
  NOCREATEDB NOCREATEROLE NOREPLICATION;

GRANT CONNECT ON DATABASE smoke TO reqogniloom_app;
GRANT USAGE ON SCHEMA public TO reqogniloom_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO reqogniloom_app;
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO reqogniloom_app;
ALTER DEFAULT PRIVILEGES IN SCHEMA public
  GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO reqogniloom_app;
ALTER DEFAULT PRIVILEGES IN SCHEMA public
  GRANT USAGE, SELECT ON SEQUENCES TO reqogniloom_app;

GRANT USAGE ON SCHEMA public TO reqogniloom_definer;
GRANT SELECT ON TABLE smoke_t01 TO reqogniloom_definer;

CREATE SCHEMA audit_ops;
GRANT USAGE ON SCHEMA audit_ops TO reqogniloom_archiver, reqogniloom_app;

CREATE FUNCTION public.rls_hard_enforced(p_scope text) RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $fn$ SELECT false $fn$;
ALTER FUNCTION public.rls_hard_enforced(text) OWNER TO reqogniloom_definer;
REVOKE ALL ON FUNCTION public.rls_hard_enforced(text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION public.rls_hard_enforced(text) TO reqogniloom_app;

CREATE FUNCTION audit_ops.purge_entries_before(p_cutoff timestamptz) RETURNS integer
LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $fn$ BEGIN RETURN 0; END; $fn$;
REVOKE ALL ON FUNCTION audit_ops.purge_entries_before(timestamptz) FROM PUBLIC;
REVOKE ALL ON FUNCTION audit_ops.purge_entries_before(timestamptz) FROM reqogniloom_app;
GRANT EXECUTE ON FUNCTION audit_ops.purge_entries_before(timestamptz) TO reqogniloom_archiver;
GRANT reqogniloom_archiver TO reqogniloom_app;
SQL

# ── 3. run the real sidecar block against the source ─────────────────────────
echo "[backup] running the extracted postgres-backup command block (BACKUP_ONCE)"
set +e
docker run --rm -i --network "${NET}" \
  --mount "type=volume,source=${VOL},target=/backups" \
  -e POSTGRES_HOST=source -e POSTGRES_DB=smoke \
  -e POSTGRES_USER=smoke -e POSTGRES_PASSWORD=smoke \
  -e BACKUP_DIR=/backups -e BACKUP_ONCE=true -e BACKUP_INITIAL_DELAY=0 \
  -e BACKUP_RETENTION=7 -e BACKUP_INTERVAL=21600 \
  -e BACKUP_MIN_COPY_BLOCKS=1 -e BACKUP_MAX_CONSECUTIVE_FAILURES=3 \
  "${PG_IMAGE}" bash -s <"${WORK}/backup_run.sh" >"${WORK}/backup.log" 2>&1
backup_rc=$?
set -e
cat "${WORK}/backup.log"
if [ "${backup_rc}" -eq 0 ]; then
  pass "sidecar command block exited 0"
else
  fail "sidecar command block exited ${backup_rc}"
fi

dump_name="$(docker run --rm --mount "type=volume,source=${VOL},target=/backups" \
  "${PG_IMAGE}" bash -c 'ls -1t /backups/reqogniloom_*.sql.gz 2>/dev/null | head -1')"
if [ -n "${dump_name}" ]; then
  pass "published dump: $(basename "${dump_name}")"
else
  fail "no .sql.gz dump was published"
fi

# Companion roles/globals artifact (#2701): reqogniloom_<ts>.roles.sql next to
# the dump, role definitions present, no password verifier leaked.
if [ -n "${dump_name}" ]; then
  roles_name="${dump_name%.sql.gz}.roles.sql"
  roles_check="$(docker run --rm \
    --mount "type=volume,source=${VOL},target=/backups,readonly" \
    "${PG_IMAGE}" bash -c '
      test -s "$1" || { echo "missing-or-empty"; exit 0; }
      grep -q "reqogniloom_app" "$1" || { echo "app-role-missing"; exit 0; }
      grep -q "reqogniloom_definer" "$1" || { echo "definer-role-missing"; exit 0; }
      if grep -Eq "PASSWORD '"'"'|ENCRYPTED PASSWORD" "$1"; then
        echo "password-leak"; exit 0
      fi
      echo "ok"
    ' _ "${roles_name}" 2>/dev/null || true)"
  if [ "${roles_check}" = "ok" ]; then
    pass "companion roles artifact: $(basename "${roles_name}") (roles present, no passwords)"
  else
    fail "companion roles artifact $(basename "${roles_name}"): ${roles_check:-unreadable}"
  fi
else
  fail "companion roles artifact not checked — no dump was published"
fi

copy_blocks="$(docker run --rm --mount "type=volume,source=${VOL},target=/backups,readonly" \
  "${PG_IMAGE}" bash -c \
  'gunzip -c "$(ls -1t /backups/reqogniloom_*.sql.gz | head -1)" | grep -c "^COPY " || true' \
  | tr -d ' \r')"
if [ "${copy_blocks:-0}" -ge "${EXPECTED_TABLES}" ]; then
  pass "dump contains ${copy_blocks} COPY block(s) (>= ${EXPECTED_TABLES})"
else
  fail "dump contains ${copy_blocks} COPY block(s), need >= ${EXPECTED_TABLES}"
fi

# ── 4. atomic restore into the isolated target (one transaction) ─────────────
cat > "${WORK}/restore.sh" <<'RS'
set -euo pipefail
f=$(ls -1t /backups/reqogniloom_*.sql.gz | head -1)
echo "[restore] dump=${f}"
gzip -t "${f}"
gunzip -c "${f}" | psql -h target -U smoke -d smoke --single-transaction -v ON_ERROR_STOP=1 -q -o /dev/null
echo "[restore] committed"
RS

echo "[restore] atomic restore into isolated target (single transaction)"
set +e
docker run --rm -i --network "${NET}" \
  --mount "type=volume,source=${VOL},target=/backups,readonly" \
  -e PGPASSWORD=smoke "${PG_IMAGE}" bash -s <"${WORK}/restore.sh" \
  >"${WORK}/restore.log" 2>&1
restore_rc=$?
set -e
cat "${WORK}/restore.log"
if [ "${restore_rc}" -eq 0 ]; then
  pass "restore exited 0"
else
  fail "restore exited ${restore_rc}"
fi

# Match PostgreSQL's own error lines ('psql:...: ERROR:' / 'ERROR:'), not a
# table name that happens to contain "error".
error_lines="$(grep -cE '(^| )(ERROR|FATAL|PANIC):' "${WORK}/restore.log" || true)"
if [ "${error_lines}" -eq 0 ]; then
  pass "restore log: 0 error line(s)"
else
  fail "restore log: ${error_lines} error line(s)"
fi

# ── 4b. post-restore ensure step: roles, grants, SECURITY DEFINER ownership ──
# The dump is portable (--no-owner --no-privileges), so a fresh target has no
# roles/grants/definer ownership until this idempotent step runs (#2701).
echo "[ensure] reasserting roles, grants and SECURITY DEFINER ownership"
run_ensure() {
  docker exec -i \
    -e DB_APP_USER="${DB_APP_ROLE}" \
    -e DB_DEFINER_USER="${DB_DEFINER_ROLE}" \
    -e DB_ARCHIVER_USER="${DB_ARCHIVER_ROLE}" \
    -e DB_APP_PASSWORD="${APP_TEST_VALUE}" \
    "${TGT}" psql -U smoke -d smoke -v ON_ERROR_STOP=1 -q \
    < "${ENSURE_SQL}"
}
set +e
run_ensure >"${WORK}/ensure.log" 2>&1
ensure_rc=$?
set -e
cat "${WORK}/ensure.log"
if [ "${ensure_rc}" -eq 0 ]; then
  pass "post-restore ensure step exited 0"
  set +e
  run_ensure >"${WORK}/ensure2.log" 2>&1
  ensure2_rc=$?
  set -e
  if [ "${ensure2_rc}" -eq 0 ]; then
    pass "post-restore ensure step is idempotent (second run exited 0)"
  else
    cat "${WORK}/ensure2.log"
    fail "post-restore ensure step failed on second (idempotency) run: exit ${ensure2_rc}"
  fi
else
  fail "post-restore ensure step exited ${ensure_rc}"
fi

# ── 5. row-count comparison: source vs. restored target ──────────────────────
src_counts="$(docker exec "${SRC}" psql -U smoke -d smoke -tA -c "${COUNT_SQL}")"
tgt_counts="$(docker exec "${TGT}" psql -U smoke -d smoke -tA -c "${COUNT_SQL}")"
src_tables="$(printf '%s\n' "${src_counts}" | grep -c . || true)"
tgt_tables="$(printf '%s\n' "${tgt_counts}" | grep -c . || true)"

if [ "${src_tables}" -eq "${EXPECTED_TABLES}" ]; then
  pass "source holds ${src_tables}/${EXPECTED_TABLES} tables"
else
  fail "source holds ${src_tables} tables, expected ${EXPECTED_TABLES}"
fi

if [ "${tgt_tables}" -eq "${EXPECTED_TABLES}" ]; then
  pass "restored target holds ${tgt_tables}/${EXPECTED_TABLES} tables"
else
  fail "restored target holds ${tgt_tables} tables, expected ${EXPECTED_TABLES}"
fi

if [ "${src_counts}" = "${tgt_counts}" ]; then
  pass "all ${EXPECTED_TABLES}/${EXPECTED_TABLES} table row counts are identical"
else
  fail "row counts differ — source vs. restored target:"
  diff <(printf '%s\n' "${src_counts}") <(printf '%s\n' "${tgt_counts}") || true
fi

vector_type="$(docker exec "${TGT}" psql -U smoke -d smoke -tA -c \
  "SELECT format_type(a.atttypid, a.atttypmod) FROM pg_attribute a JOIN pg_class c ON c.oid = a.attrelid WHERE c.relname = 'smoke_t01' AND a.attname = 'embedding';" \
  | tr -d ' \r')"
if [ "${vector_type}" = "vector(3)" ]; then
  pass "pgvector column restored as vector(3)"
else
  fail "pgvector column restored as '${vector_type}', expected vector(3)"
fi

# ── 5b. role / grant / SECURITY DEFINER ownership assertions (#2701) ─────────
app_attrs="$(docker exec "${TGT}" psql -U smoke -d smoke -tA -F '|' -c \
  "SELECT rolcanlogin, rolsuper, rolcreatedb, rolcreaterole, rolreplication, rolbypassrls FROM pg_roles WHERE rolname='${DB_APP_ROLE}';" \
  | tr -d ' \r')"
if [ "${app_attrs}" = "t|f|f|f|f|f" ]; then
  pass "role ${DB_APP_ROLE}: LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS"
else
  fail "role ${DB_APP_ROLE} attributes '${app_attrs}', expected 't|f|f|f|f|f'"
fi

definer_attrs="$(docker exec "${TGT}" psql -U smoke -d smoke -tA -F '|' -c \
  "SELECT rolcanlogin, rolsuper, rolcreatedb, rolcreaterole, rolreplication, rolbypassrls FROM pg_roles WHERE rolname='${DB_DEFINER_ROLE}';" \
  | tr -d ' \r')"
if [ "${definer_attrs}" = "f|f|f|f|f|t" ]; then
  pass "role ${DB_DEFINER_ROLE}: NOLOGIN NOSUPERUSER BYPASSRLS"
else
  fail "role ${DB_DEFINER_ROLE} attributes '${definer_attrs}', expected 'f|f|f|f|f|t'"
fi

archiver_attrs="$(docker exec "${TGT}" psql -U smoke -d smoke -tA -F '|' -c \
  "SELECT rolcanlogin, rolsuper, rolcreatedb, rolcreaterole, rolreplication, rolbypassrls FROM pg_roles WHERE rolname='${DB_ARCHIVER_ROLE}';" \
  | tr -d ' \r')"
if [ "${archiver_attrs}" = "f|f|f|f|f|f" ]; then
  pass "role ${DB_ARCHIVER_ROLE}: NOLOGIN NOSUPERUSER NOBYPASSRLS"
else
  fail "role ${DB_ARCHIVER_ROLE} attributes '${archiver_attrs}', expected 'f|f|f|f|f|f'"
fi

app_table_privs="$(docker exec "${TGT}" psql -U smoke -d smoke -tA -c \
  "SELECT bool_and(has_table_privilege('${DB_APP_ROLE}', c.oid, 'SELECT') AND has_table_privilege('${DB_APP_ROLE}', c.oid, 'INSERT') AND has_table_privilege('${DB_APP_ROLE}', c.oid, 'UPDATE') AND has_table_privilege('${DB_APP_ROLE}', c.oid, 'DELETE')) FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname='public' AND c.relkind IN ('r','p');" \
  | tr -d ' \r')"
if [ "${app_table_privs}" = "t" ]; then
  pass "app role has SELECT/INSERT/UPDATE/DELETE on all public tables"
else
  fail "app role table grants missing (bool_and='${app_table_privs}')"
fi

app_seq_privs="$(docker exec "${TGT}" psql -U smoke -d smoke -tA -c \
  "SELECT bool_and(has_sequence_privilege('${DB_APP_ROLE}', c.oid, 'USAGE') AND has_sequence_privilege('${DB_APP_ROLE}', c.oid, 'SELECT')) FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname='public' AND c.relkind='S';" \
  | tr -d ' \r')"
if [ "${app_seq_privs}" = "t" ]; then
  pass "app role has USAGE/SELECT on all public sequences"
else
  fail "app role sequence grants missing (bool_and='${app_seq_privs}')"
fi

# ALTER DEFAULT PRIVILEGES is verified behaviourally: create a fresh table as
# the owner (smoke), check the app role inherits the grant, then drop it.
if docker exec "${TGT}" psql -U smoke -d smoke -v ON_ERROR_STOP=1 -q \
    -c 'CREATE TABLE smoke_acl_probe (id serial PRIMARY KEY);' >/dev/null 2>&1; then
  default_privs_ok="$(docker exec "${TGT}" psql -U smoke -d smoke -tA -c \
    "SELECT has_table_privilege('${DB_APP_ROLE}','smoke_acl_probe','SELECT') AND has_table_privilege('${DB_APP_ROLE}','smoke_acl_probe','INSERT') AND has_table_privilege('${DB_APP_ROLE}','smoke_acl_probe','UPDATE') AND has_table_privilege('${DB_APP_ROLE}','smoke_acl_probe','DELETE') AND has_sequence_privilege('${DB_APP_ROLE}','smoke_acl_probe_id_seq','USAGE') AND has_sequence_privilege('${DB_APP_ROLE}','smoke_acl_probe_id_seq','SELECT');" \
    | tr -d ' \r')"
  docker exec "${TGT}" psql -U smoke -d smoke -v ON_ERROR_STOP=1 -q \
    -c 'DROP TABLE smoke_acl_probe;' >/dev/null 2>&1 || true
  if [ "${default_privs_ok}" = "t" ]; then
    pass "ALTER DEFAULT PRIVILEGES grants app role table+sequence privileges"
  else
    fail "default privileges missing for app role (probe='${default_privs_ok}')"
  fi
else
  fail "could not create default-privilege probe table"
fi

if docker exec -e PGPASSWORD="${APP_TEST_VALUE}" "${TGT}" \
    psql -h 127.0.0.1 -U "${DB_APP_ROLE}" -d smoke -tA \
    -c 'SELECT count(*) FROM smoke_t01;' >/dev/null 2>&1; then
  pass "app role authenticates (LOGIN/password) and can read smoke_t01"
else
  fail "app role cannot authenticate or read smoke_t01"
fi

definer_fn="$(docker exec "${TGT}" psql -U smoke -d smoke -tA -F '|' -c \
  "SELECT pg_get_userbyid(p.proowner), r.rolsuper, p.prosecdef FROM pg_proc p JOIN pg_roles r ON r.oid=p.proowner WHERE p.oid='public.rls_hard_enforced(text)'::regprocedure;" \
  | tr -d ' \r')"
if [ "${definer_fn}" = "${DB_DEFINER_ROLE}|f|t" ]; then
  pass "SECURITY DEFINER function owned by ${DB_DEFINER_ROLE} (non-superuser)"
else
  fail "SECURITY DEFINER ownership '${definer_fn}', expected '${DB_DEFINER_ROLE}|f|t'"
fi

definer_fn_privs="$(docker exec "${TGT}" psql -U smoke -d smoke -tA -F '|' -c \
  "SELECT has_function_privilege('${DB_APP_ROLE}', p.oid, 'EXECUTE'), (SELECT count(*) FROM pg_proc p, LATERAL aclexplode(coalesce(p.proacl, acldefault('f', p.proowner))) a WHERE p.oid='public.rls_hard_enforced(text)'::regprocedure AND a.grantee=0 AND a.privilege_type='EXECUTE') FROM pg_proc p WHERE p.oid='public.rls_hard_enforced(text)'::regprocedure;" \
  | tr -d ' \r')"
if [ "${definer_fn_privs}" = "t|0" ]; then
  pass "definer function: app role EXECUTE granted, PUBLIC EXECUTE revoked"
else
  fail "definer function EXECUTE surface '${definer_fn_privs}', expected 't|0'"
fi

membership="$(docker exec "${TGT}" psql -U smoke -d smoke -tA -c \
  "SELECT pg_has_role('${DB_APP_ROLE}','${DB_DEFINER_ROLE}','MEMBER');" \
  | tr -d ' \r')"
if [ "${membership}" = "f" ]; then
  pass "app role is not a member of ${DB_DEFINER_ROLE}"
else
  fail "app role must not be a member of ${DB_DEFINER_ROLE} (got '${membership}')"
fi

audit_state="$(docker exec "${TGT}" psql -U smoke -d smoke -tA -F '|' -c \
  "SELECT p.prosecdef, has_function_privilege('${DB_ARCHIVER_ROLE}', p.oid, 'EXECUTE'), pg_has_role('${DB_APP_ROLE}','${DB_ARCHIVER_ROLE}','MEMBER') FROM pg_proc p WHERE p.oid='audit_ops.purge_entries_before(timestamptz)'::regprocedure;" \
  | tr -d ' \r')"
if [ "${audit_state}" = "t|t|t" ]; then
  pass "audit retention definer: archiver EXECUTE + app membership restored"
else
  fail "audit retention definer state '${audit_state}', expected 't|t|t'"
fi

vector_ext="$(docker exec "${TGT}" psql -U smoke -d smoke -tA -c \
  "SELECT count(*) FROM pg_extension WHERE extname='vector';" | tr -d ' \r')"
if [ "${vector_ext}" = "1" ]; then
  pass "extension vector present after restore"
else
  fail "extension vector missing (count='${vector_ext}')"
fi

# ── 6. atomicity: an injected error must leave NO half-restored database ─────
echo "[atomicity] deliberate error inside the single transaction -> expect rollback"
docker exec "${TGT}" psql -U smoke -d postgres -q -c 'CREATE DATABASE smoke_fail;' >/dev/null
cat > "${WORK}/restore_fail.sh" <<'RS'
set -euo pipefail
f=$(ls -1t /backups/reqogniloom_*.sql.gz | head -1)
{ gunzip -c "${f}"; printf '\nSELECT 1 / 0;\n'; } \
  | psql -h target -U smoke -d smoke_fail --single-transaction -v ON_ERROR_STOP=1 -q -o /dev/null
RS
set +e
docker run --rm -i --network "${NET}" \
  --mount "type=volume,source=${VOL},target=/backups,readonly" \
  -e PGPASSWORD=smoke "${PG_IMAGE}" bash -s <"${WORK}/restore_fail.sh" \
  >"${WORK}/restore_fail.log" 2>&1
fail_rc=$?
set -e
if [ "${fail_rc}" -ne 0 ]; then
  pass "injected error aborted the restore (exit ${fail_rc})"
else
  fail "injected error did NOT abort the restore"
fi

fail_tables="$(docker exec "${TGT}" psql -U smoke -d smoke_fail -tA -c \
  "SELECT count(*) FROM pg_stat_user_tables;" | tr -d ' \r')"
if [ "${fail_tables}" = "0" ]; then
  pass "failed restore left 0 tables — transaction rolled back, no half-restored DB"
else
  fail "failed restore left ${fail_tables} table(s) — the database is half-restored"
fi

echo
if [ "${failures}" -eq 0 ]; then
  echo "atomic restore smoke: ALL CASES PASSED (${EXPECTED_TABLES}/${EXPECTED_TABLES} tables, 0 errors, rollback verified)"
  exit 0
fi
echo "atomic restore smoke: ${failures} assertion(s) FAILED — see above" >&2
exit 1
