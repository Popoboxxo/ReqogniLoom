#!/usr/bin/env bash
# restore-from-dump.sh — restore a PostgreSQL dump into a running ReqogniLoom
# database container, detached from the caller's SSH session.
#
# Safety: fail-closed (set -euo pipefail), explicit target required, no
# destructive defaults, and the restore runs inside a single SQL transaction
# (--single-transaction -v ON_ERROR_STOP=1) so a mid-way failure rolls back.
#
# Usage (see docs/runbooks/host-migration-restore.md for the full checklist):
#   scripts/restore-from-dump.sh \
#     --dump /path/reqogniloom_YYYYMMDD_HHMMSS.sql.gz \
#     --db reqogniloom --db-user reqogniloom \
#     --container reqogniloom-postgres-1 --detach
#
# Detached mode writes:
#   /tmp/<name>_restore.status   (state=running|done|failed + metadata)
#   /tmp/<name>_restore.log      (full psql output + final counts)

set -euo pipefail

usage() {
  cat >&2 <<'USAGE'
Usage: restore-from-dump.sh --dump FILE --db NAME --db-user USER (--container NAME | --compose-service NAME) [options]

Required:
  --dump FILE              .sql.gz or .sql dump to restore (must exist, readable)
  --db NAME                target database name
  --db-user USER           target database user
  --container NAME         docker container to exec psql in
  --compose-service NAME   docker compose service to exec psql in (alternative)

Options:
  --project-dir DIR        compose project directory (default: .)
  --compose-file FILE      compose file (default: deploy/docker-compose.yml)
  --name LABEL             status/log name prefix (default: db name)
  --status-file PATH       status marker path (default: /tmp/<name>_restore.status)
  --log-file PATH          log path (default: /tmp/<name>_restore.log)
  --detach                 run restore detached (systemd-run, else nohup)
  --help                   show this help

The restore is atomic: psql runs with --single-transaction -v ON_ERROR_STOP=1.
USAGE
  exit 2
}

die() { echo "restore-from-dump: ERROR: $*" >&2; exit 1; }
info() { echo "restore-from-dump: $*" >&2; }

DUMP=""
DB_NAME=""
DB_USER=""
CONTAINER=""
COMPOSE_SERVICE=""
PROJECT_DIR="."
COMPOSE_FILE="deploy/docker-compose.yml"
NAME=""
STATUS_FILE=""
LOG_FILE=""
DETACH=false

while [ "$#" -gt 0 ]; do
  case "$1" in
    --dump) DUMP="${2:?--dump requires a value}"; shift 2 ;;
    --db) DB_NAME="${2:?--db requires a value}"; shift 2 ;;
    --db-user) DB_USER="${2:?--db-user requires a value}"; shift 2 ;;
    --container) CONTAINER="${2:?--container requires a value}"; shift 2 ;;
    --compose-service) COMPOSE_SERVICE="${2:?--compose-service requires a value}"; shift 2 ;;
    --project-dir) PROJECT_DIR="${2:?--project-dir requires a value}"; shift 2 ;;
    --compose-file) COMPOSE_FILE="${2:?--compose-file requires a value}"; shift 2 ;;
    --name) NAME="${2:?--name requires a value}"; shift 2 ;;
    --status-file) STATUS_FILE="${2:?--status-file requires a value}"; shift 2 ;;
    --log-file) LOG_FILE="${2:?--log-file requires a value}"; shift 2 ;;
    --detach) DETACH=true; shift ;;
    --help|-h) usage ;;
    *) die "unknown argument: $1 (use --help)" ;;
  esac
done

[ -n "$DUMP" ] || die "--dump is required"
[ -n "$DB_NAME" ] || die "--db is required"
[ -n "$DB_USER" ] || die "--db-user is required"
if [ -n "$CONTAINER" ] && [ -n "$COMPOSE_SERVICE" ]; then
  die "use either --container or --compose-service, not both"
fi
if [ -z "$CONTAINER" ] && [ -z "$COMPOSE_SERVICE" ]; then
  die "one target is required: --container or --compose-service"
fi
[ -f "$DUMP" ] || die "dump file not found: $DUMP"
[ -r "$DUMP" ] || die "dump file not readable: $DUMP"

# Safe name for file paths / systemd unit: letters, digits, . _ - only.
raw_name="${NAME:-$DB_NAME}"
safe_name=$(printf '%s' "$raw_name" | tr -c 'A-Za-z0-9._-' '_')
[ -n "$safe_name" ] || safe_name="restore"

STATUS_FILE="${STATUS_FILE:-/tmp/${safe_name}_restore.status}"
LOG_FILE="${LOG_FILE:-/tmp/${safe_name}_restore.log}"

# Build the psql command (array, no eval). The restore MUST be atomic.
if [ -n "$CONTAINER" ]; then
  PSQL=(docker exec -i "$CONTAINER" psql -U "$DB_USER" -d "$DB_NAME" --single-transaction -v ON_ERROR_STOP=1)
  COUNT_PSQL=(docker exec "$CONTAINER" psql -U "$DB_USER" -d "$DB_NAME" -tA)
else
  PSQL=(docker compose -f "$COMPOSE_FILE" --project-directory "$PROJECT_DIR" exec -T "$COMPOSE_SERVICE" psql -U "$DB_USER" -d "$DB_NAME" --single-transaction -v ON_ERROR_STOP=1)
  COUNT_PSQL=(docker compose -f "$COMPOSE_FILE" --project-directory "$PROJECT_DIR" exec -T "$COMPOSE_SERVICE" psql -U "$DB_USER" -d "$DB_NAME" -tA)
fi

# Decompressor selection (streaming; never writes an uncompressed copy).
case "$DUMP" in
  *.sql.gz|*.gz) READER=(gunzip -c -- "$DUMP") ;;
  *.sql) READER=(cat -- "$DUMP") ;;
  *) die "unsupported dump extension (expected .sql.gz or .sql): $DUMP" ;;
esac

timestamp_utc() { date -u +%Y-%m-%dT%H:%M:%SZ; }

write_status() {
  # $1=state $2=exit_code $3=extra_lines
  local state="$1" exit_code="$2" extra="${3:-}"
  local tmp="${STATUS_FILE}.tmp.$$"
  {
    printf 'state=%s\n' "$state"
    printf 'name=%s\n' "$safe_name"
    printf 'dump=%s\n' "$DUMP"
    printf 'db=%s\n' "$DB_NAME"
    printf 'db_user=%s\n' "$DB_USER"
    printf 'log=%s\n' "$LOG_FILE"
    printf 'started_at=%s\n' "${STARTED_AT:-}"
    printf 'finished_at=%s\n' "$(timestamp_utc)"
    printf 'exit_code=%s\n' "$exit_code"
    if [ -n "$extra" ]; then
      printf '%s\n' "$extra"
    fi
  } > "$tmp"
  mv -f -- "$tmp" "$STATUS_FILE"
}

run_restore() {
  STARTED_AT="$(timestamp_utc)"
  write_status "running" "" "pid=$$"
  info "starting restore: db=$DB_NAME user=$DB_USER dump=$DUMP"
  info "log=$LOG_FILE"
  info "status=$STATUS_FILE"

  # The real work. psql reads the dump on stdin; stdout/stderr go to log.
  # --single-transaction + ON_ERROR_STOP=1 => fail-closed atomic restore.
  set +e
  "${READER[@]}" | "${PSQL[@]}" >>"$LOG_FILE" 2>&1
  restore_rc=${PIPESTATUS[1]:-${PIPESTATUS[0]}}
  reader_rc=${PIPESTATUS[0]:-0}
  set -e

  if [ "$reader_rc" -ne 0 ] && [ "$restore_rc" -eq 0 ]; then
    restore_rc="$reader_rc"
  fi

  # Collect a small, operator-useful count summary (best effort; never masks
  # a restore failure). Exact counts are authoritative for smoke checks.
  tables=""
  copy_blocks=""
  if [ "$restore_rc" -eq 0 ]; then
    set +e
    tables=$("${COUNT_PSQL[@]}" -c "SELECT count(*) FROM pg_stat_user_tables;" 2>>"$LOG_FILE" | tr -d '[:space:]')
    copy_blocks=$("${READER[@]}" | grep -c '^COPY ' 2>/dev/null || true)
    # Per-table counts to log (bounded; helps post-restore smoke).
    "${COUNT_PSQL[@]}" -c "SELECT relname || '=' || (xpath('/row/count/text()', query_to_xml('SELECT count(*) AS count FROM ' || quote_ident(relname), false, true, '')))[1]::text FROM pg_stat_user_tables ORDER BY relname;" >>"$LOG_FILE" 2>&1
    set -e
  fi

  if [ "$restore_rc" -eq 0 ]; then
    write_status "done" "0" "$(printf 'tables=%s\ncopy_blocks=%s' "${tables:-unknown}" "${copy_blocks:-unknown}")"
    info "DONE: restore committed (tables=${tables:-unknown}, copy_blocks=${copy_blocks:-unknown})"
    info "status=$STATUS_FILE"
    return 0
  fi

  write_status "failed" "$restore_rc" "$(printf 'tables=%s\ncopy_blocks=%s' "${tables:-unknown}" "${copy_blocks:-unknown}")"
  info "FAILED: restore aborted/rolled back (exit_code=$restore_rc). See $LOG_FILE"
  info "status=$STATUS_FILE"
  return "$restore_rc"
}

if [ "$DETACH" = true ]; then
  mkdir -p -- "$(dirname -- "$LOG_FILE")" "$(dirname -- "$STATUS_FILE")"
  : > "$LOG_FILE"
  STARTED_AT="$(timestamp_utc)"
  write_status "running" "" "launcher_pid=$$"

  script_path="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)/$(basename -- "${BASH_SOURCE[0]}")"
  worker_cmd=(/usr/bin/env bash "$script_path"
    --dump "$DUMP" --db "$DB_NAME" --db-user "$DB_USER"
    --project-dir "$PROJECT_DIR" --compose-file "$COMPOSE_FILE"
    --name "$safe_name" --status-file "$STATUS_FILE" --log-file "$LOG_FILE")
  if [ -n "$CONTAINER" ]; then
    worker_cmd+=(--container "$CONTAINER")
  else
    worker_cmd+=(--compose-service "$COMPOSE_SERVICE")
  fi

  launcher=""
  if command -v systemd-run >/dev/null 2>&1; then
    # systemd-run keeps the job alive after SSH disconnect. --collect prevents
    # a dead-unit pileup; --same-dir preserves relative --project-dir.
    unit="${safe_name}-restore-$(date -u +%Y%m%d%H%M%S)"
    if [ -d /run/systemd/system ] && systemd-run --quiet --unit="$unit" --collect --same-dir \
        --description="ReqogniLoom DB restore ($safe_name)" \
        "${worker_cmd[@]}" >>"$LOG_FILE" 2>&1; then
      launcher="systemd-run(unit=$unit)"
    elif systemd-run --user --quiet --unit="$unit" --collect --same-dir \
        --description="ReqogniLoom DB restore ($safe_name)" \
        "${worker_cmd[@]}" >>"$LOG_FILE" 2>&1; then
      launcher="systemd-run(user,unit=$unit)"
    fi
  fi

  if [ -z "$launcher" ]; then
    # nohup fallback: survives SIGHUP when the SSH session drops.
    nohup "${worker_cmd[@]}" >>"$LOG_FILE" 2>&1 &
    launcher="nohup(pid=$!)"
  fi

  info "detached via $launcher"
  info "status: $STATUS_FILE"
  info "log:    $LOG_FILE"
  info "monitor: tail -f $(printf '%q' "$LOG_FILE")"
  info "state:   grep '^state=' $(printf '%q' "$STATUS_FILE")"
  exit 0
fi

mkdir -p -- "$(dirname -- "$LOG_FILE")" "$(dirname -- "$STATUS_FILE")"
# Detached worker reuses the log the launcher already created (and may have
# written launcher diagnostics to). Only truncate when starting fresh.
if [ ! -e "$LOG_FILE" ]; then
  : > "$LOG_FILE"
fi
run_restore
