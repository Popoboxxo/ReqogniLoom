#!/usr/bin/env bash
# ReqogniLoom client installer (#1171, Bundle B0, AP-1.3).
#
# One command per client: installs the MCP server *and* the ReqogniLoom skills.
# --key-env names the environment variable holding the key; where a client does
# not expand header placeholders (#2336) the installer reads its value at
# install time and writes it into that client's local config. The value is
# never echoed.
#
# Usage:
#   bash scripts/clients/install.sh --client <id> --url <base-URL, no /mcp> \
#       [--key-env REQOGNILOOM_API_KEY] [--skills-dir <dir>] \
#       [--with-dashboard] [--force|--refresh] [--dry-run] [--yes]
#
# --skills-dir overrides the per-client default skills directory.
# --with-dashboard (hermes only) also links the agent + dashboard plugin into
#       ~/.hermes/plugins/reqogniloom (own SemVer, ADR-017 decision 2).
# Hermes also builds the desktop plugin and copies it to $HERMES_HOME/desktop-plugins/reqogniloom.
# --force / --refresh re-copies existing skills, DOMAIN_MODEL.md and a copied
#       Hermes plugin after a timestamped `.bak-<ts>` backup; without it an
#       existing destination is left untouched (safe re-runs, #1351).
# Supported ids: claude-code codex opencode opencode-v2 kimi-code antigravity hermes
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/../.." && pwd)"

CLIENT=""
URL=""
KEY_ENV="REQOGNILOOM_API_KEY"
SKILLS_DIR=""
WITH_DASHBOARD=0
REFRESH=0
DRY_RUN=0
ASSUME_YES=0
# Name of the OpenCode client binary. Overridable so a V2 beta installed under
# another name (e.g. `opencode2`) can still be detected and driven.
OPENCODE_BIN="${OPENCODE_BIN:-opencode}"

usage() {
  sed -n '2,21p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'
  exit "${1:-0}"
}

while [ $# -gt 0 ]; do
  case "$1" in
    --client) CLIENT="${2:-}"; shift 2 ;;
    --url) URL="${2:-}"; shift 2 ;;
    --key-env) KEY_ENV="${2:-}"; shift 2 ;;
    --skills-dir) SKILLS_DIR="${2:-}"; shift 2 ;;
    --with-dashboard) WITH_DASHBOARD=1; shift ;;
    --force|--refresh) REFRESH=1; shift ;;
    --dry-run) DRY_RUN=1; shift ;;
    --yes) ASSUME_YES=1; shift ;;
    -h|--help) usage 0 ;;
    *) echo "unknown argument: $1" >&2; usage 1 ;;
  esac
done

[ -n "$CLIENT" ] || { echo "--client is required" >&2; usage 1; }
[ -n "$URL" ] || { echo "--url is required" >&2; usage 1; }
# --url is a BASE URL (no path; do not end in /mcp). Every client below appends
# /mcp/ itself, so strip a trailing slash and an already-present /mcp segment
# before that suffix is added — otherwise https://host/mcp/ becomes
# https://host/mcp/mcp/ (issues #1961, #2049).
while [[ "$URL" == */ ]]; do URL="${URL%/}"; done
if [[ "$URL" == */mcp ]]; then URL="${URL%/mcp}"; fi
[ -n "$URL" ] || { echo "--url must be a base URL, not a path" >&2; usage 1; }
KEY_ENV="${KEY_ENV:-REQOGNILOOM_API_KEY}"
# --key-env is an env-var *name* ([A-Za-z_][A-Za-z0-9_]*): it is read via bash's
# indirect expansion and, for OpenCode V2, used to be embedded in an
# `{env:NAME}` placeholder. Anything else (space, `$`, `{`, `}`) is a
# config/expansion injection path, so it is rejected before any file is touched.
if ! [[ "$KEY_ENV" =~ ^[A-Za-z_][A-Za-z0-9_]*$ ]]; then
  echo "error: --key-env must be an env-var name ([A-Za-z_][A-Za-z0-9_]*)," \
    "got '$KEY_ENV'" >&2
  exit 2
fi
if [ "$WITH_DASHBOARD" -eq 1 ] && [ "$CLIENT" != "hermes" ]; then
  echo "--with-dashboard is only supported for --client hermes" >&2
  usage 1
fi

run() {
  if [ "$DRY_RUN" -eq 1 ]; then
    printf '[dry-run] %s\n' "$*"
  else
    "$@"
  fi
}

require_bin() {
  # A dry-run only previews: it must not fail when a client binary is absent.
  [ "$DRY_RUN" -eq 1 ] && return 0
  if ! command -v "$1" >/dev/null 2>&1; then
    echo "error: '$1' not found on PATH (client '$CLIENT' requires it)" >&2
    exit 3
  fi
}

# resolve_key_value - read the value of the env var named by --key-env.
#
# Several clients send MCP header values verbatim instead of expanding a
# placeholder: OpenCode does not resolve `{env:...}` in `mcp.*.headers` (#2336),
# so the installer writes the resolved value into the client's local config at
# install time. The value is never echoed; it only reaches the config file.
resolve_key_value() {
  local value="${!KEY_ENV:-}"
  if [ -z "$value" ]; then
    echo "error: \$${KEY_ENV} is not set; export it before installing" >&2
    echo "       (or pass --key-env NAME for a differently named variable)" >&2
    exit 2
  fi
  printf '%s' "$value"
}

# backup_file <path> — timestamped copy (.bak-<ts>) before an in-place edit or a
# --refresh replacement. Accepts a file or a directory.
backup_file() {
  local path="$1"
  [ -e "$path" ] || return 0
  local bak="${path}.bak-$(date +%Y%m%d%H%M%S)"
  run cp -R "$path" "$bak"
  echo "backup: $bak"
}

# merge_mcp_server <file> <payload-json> — merge the mcpServers of a JSON
# payload into an existing JSON config, keeping every other key and server
# (H-150). The whole file used to be overwritten with `>`, which silently
# dropped other MCP servers and unrelated settings a user kept there. The
# reqogniloom entry itself is replaced wholesale (never deep-merged, so stale
# keys cannot survive); a file that is not a JSON object (or whose mcpServers
# is not one) is refused untouched instead of being clobbered; the caller's
# backup_file call is the rollback path. The payload travels through the
# environment, never argv: for clients that embed the resolved API key it is a
# secret.
merge_mcp_server() {
  local file="$1" payload="$2"
  if ! command -v python3 >/dev/null 2>&1; then
    echo "error: python3 is required to merge $file safely" >&2
    exit 3
  fi
  REQLO_MCP_FILE="$file" REQLO_MCP_PAYLOAD="$payload" \
    python3 - <<'PY'
import json
import os
import sys

path = os.environ["REQLO_MCP_FILE"]
patch = json.loads(os.environ["REQLO_MCP_PAYLOAD"])
if not isinstance(patch, dict) or not isinstance(patch.get("mcpServers"), dict):
    sys.exit("error: internal: MCP payload has no mcpServers object")

try:
    with open(path, encoding="utf-8") as handle:
        raw = handle.read()
except FileNotFoundError:
    raw = ""
if not raw.strip():
    data = {}
else:
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        sys.exit(f"error: {path} is not valid JSON ({exc}); refusing to overwrite")
if not isinstance(data, dict):
    sys.exit(f"error: {path} is not a JSON object; refusing to overwrite")
servers = data.setdefault("mcpServers", {})
if not isinstance(servers, dict):
    sys.exit(f"error: {path}: 'mcpServers' is not an object; refusing to overwrite")
servers.update(patch["mcpServers"])
# #2577 (audit): the payload can carry the resolved API key (Antigravity), so
# the file must never be created world/group-readable. Write a 0600 temp file
# and rename it into place; the old `open(path, "w")` inherited the umask
# (typically 0644/0664) and leaked the key.
import tempfile

directory = os.path.dirname(os.path.abspath(path)) or "."
fd, tmp_path = tempfile.mkstemp(prefix=".mcp-", dir=directory)
try:
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        json.dump(data, handle, indent=2)
        handle.write("\n")
    os.chmod(tmp_path, 0o600)
    os.replace(tmp_path, path)
except BaseException:
    try:
        os.unlink(tmp_path)
    except FileNotFoundError:
        pass
    raise
PY
}

confirm() {
  [ "$ASSUME_YES" -eq 1 ] && return 0
  [ "$DRY_RUN" -eq 1 ] && return 0
  printf 'Write config for %s against %s? [y/N] ' "$CLIENT" "$URL"
  read -r reply
  case "$reply" in y|Y|yes|YES) return 0 ;; *) echo "aborted" >&2; exit 1 ;; esac
}

# copy_if_absent <src> <dst> — copy a file or a directory. An existing
# destination is left untouched on a normal run (re-runs stay safe and
# idempotent); --force/--refresh replaces it instead, after copying the old
# target to `.bak-<ts>`. Without that branch the documented "re-run to update"
# path was a no-op (#1351).
copy_if_absent() {
  local src="$1" dst="$2"
  if [ ! -e "$src" ]; then
    echo "warn: source '$src' not found (client '$CLIENT')" >&2
    return 0
  fi
  if [ -e "$dst" ]; then
    if [ "$REFRESH" -eq 0 ]; then
      echo "skip: $dst (already present; pass --refresh to update)"
      return 0
    fi
    backup_file "$dst"
    # `cp -R src existing-dir` would nest src one level deeper; the backup above
    # is the rollback path, so replace the target instead of merging into it.
    run rm -rf "$dst"
    run cp -R "$src" "$dst"
    echo "refreshed: $dst"
    return 0
  fi
  if [ "$DRY_RUN" -eq 0 ]; then mkdir -p "$(dirname "$dst")"; fi
  run cp -R "$src" "$dst"
  echo "installed: $dst"
}

# resolve_listen_relay — echo the first usable listen-relay entry point.
#
# A published (global npm) install is the supported path and wins. The
# repository's own build is the fallback, so /reqogniloom-listen is usable
# before `@popoboxxo/reqogniloom-opencode` exists in the npm registry (#2442).
resolve_listen_relay() {
  local global_root
  if command -v npm >/dev/null 2>&1; then
    global_root="$(npm root -g 2>/dev/null || true)"
    if [ -n "$global_root" ] \
      && [ -f "${global_root}/@popoboxxo/reqogniloom-opencode/listen.mjs" ]; then
      printf '%s' "${global_root}/@popoboxxo/reqogniloom-opencode/listen.mjs"
      return 0
    fi
  fi
  if [ -f "${REPO_ROOT}/dist/npm/reqogniloom-opencode/listen.mjs" ]; then
    printf '%s' "${REPO_ROOT}/dist/npm/reqogniloom-opencode/listen.mjs"
    return 0
  fi
  return 1
}

# install_listen_command <skills_dir> — install /reqogniloom-listen.
#
# The packaged command documents `$(npm root -g)/@popoboxxo/reqogniloom-opencode/
# listen.mjs`, which only resolves once the npm package is published (#2442).
# When only the repository build exists, the installed copy is pointed at that
# file so the command runs instead of failing with a 404 path. Nothing is
# installed when neither path exists — a command that can never run is worse
# than no command.
install_listen_command() {
  local skills_dir="$1" dest src relay documented
  src="${REPO_ROOT}/dist/npm/reqogniloom-opencode/command/reqogniloom-listen.md"
  dest="$(dirname "$skills_dir")/command/reqogniloom-listen.md"
  documented='$(npm root -g)/@popoboxxo/reqogniloom-opencode/listen.mjs'
  if ! relay="$(resolve_listen_relay)"; then
    echo "warn: /reqogniloom-listen not installed: @popoboxxo/reqogniloom-opencode" >&2
    echo "      is not published (#2442) and no repo build was found." >&2
    return 0
  fi
  copy_if_absent "$src" "$dest"
  if [ -f "$dest" ] && grep -qF "$documented" "$dest" 2>/dev/null; then
    # Escape sed's replacement metacharacters in the resolved path.
    local replacement
    replacement="$(printf '%s' "$relay" | sed 's/[&|\\]/\\&/g')"
    run sed -i "s|${documented}|${replacement}|g" "$dest"
  fi
}

# copy_skills <src_dir> <dst_dir> — copy every child (one skill folder) into the
# destination; existing children are skipped unless --force/--refresh was given.
copy_skills() {
  local src="$1" dst="$2" child
  if [ ! -d "$src" ]; then
    echo "warn: skills source '$src' not found (client '$CLIENT')" >&2
    return 0
  fi
  for child in "$src"/*; do
    [ -e "$child" ] || continue
    copy_if_absent "$child" "${dst}/$(basename "$child")"
  done
}

# resolve_skills_dir <default_dir> — echo the skills directory to install into.
#
# An explicit --skills-dir is honoured verbatim. A per-client *default* is
# expanded to an absolute path and refused when it lands inside this checkout:
# a CWD-relative default (`.opencode/skills`, `.agents/skills`) writes into
# whatever directory the installer happens to run from — including this
# ReqogniLoom repo — which the 2026-10-05 client smoke test flagged as an
# installer defect (docs/bugfix-hub/smoke/2026-10-05-client-smoke.md §5).
resolve_skills_dir() {
  local candidate="$1"
  if [ -n "$SKILLS_DIR" ]; then
    printf '%s' "$SKILLS_DIR"
    return 0
  fi
  case "$candidate" in
    /*|[A-Za-z]:[\\/]*) ;;                 # already absolute
    *) candidate="${PWD}/${candidate}" ;;
  esac
  case "$candidate" in
    "${REPO_ROOT}"|"${REPO_ROOT}"/*)
      echo "error: default skills dir '$1' resolves inside this checkout" >&2
      echo "       ($candidate); pass an absolute --skills-dir instead." >&2
      exit 4
      ;;
  esac
  printf '%s' "$candidate"
}

install_claude_code() {
  require_bin claude
  local marketplace="${SCRIPT_DIR}/../../dist/plugins/claude-code"
  # `plugin@marketplace` must name the marketplace declared in its own
  # marketplace.json ("name"), not the source directory (claude-code):
  # otherwise `Plugin "reqogniloom" not found in marketplace "<id>"`.
  local marketplace_name
  marketplace_name="$(sed -n 's/.*"name"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p' \
    "${marketplace}/.claude-plugin/marketplace.json" | head -n 1)"
  if [ -z "$marketplace_name" ]; then
    echo "error: no marketplace name in ${marketplace}/.claude-plugin/marketplace.json" >&2
    exit 3
  fi
  # #2338: the plugin's .mcp.json interpolates ${user_config.mcp_url} and
  # ${user_config.api_key}; `plugin install` alone leaves userConfig unset, so
  # the plugin's own MCP entry stays unusable even when a separate user-scope
  # entry in ~/.claude.json reports "Connected". Both values are known here.
  local key_value
  key_value="$(resolve_key_value)"
  run claude plugin marketplace add "$marketplace"
  # --scope user keeps the plugin out of the project tree; -y accepts the
  # marketplace-declared command without prompting (required off a TTY).
  run claude plugin install "reqogniloom@${marketplace_name}" --scope user -y
  # Values go through stdin (--values-stdin), never argv: the key must not show
  # up in `ps` or the shell history. JSON-escape the two values first.
  local url_json key_json values
  url_json="$(printf '%s' "$URL" | sed 's/\\/\\\\/g; s/"/\\"/g')"
  key_json="$(printf '%s' "$key_value" | sed 's/\\/\\\\/g; s/"/\\"/g')"
  values="$(printf '{"mcp_url": "%s", "api_key": "%s"}' "$url_json" "$key_json")"
  if [ "$DRY_RUN" -eq 1 ]; then
    printf '[dry-run] claude plugin configure %s --values-stdin\n' \
      "reqogniloom@${marketplace_name}"
    printf '[dry-run] stdin: {"mcp_url": "%s", "api_key": "<hidden>"}\n' "$URL"
  elif ! printf '%s\n' "$values" \
    | claude plugin configure "reqogniloom@${marketplace_name}" --values-stdin; then
    # An older Claude Code (< 2.1.285) has no `plugin configure`: keep the
    # install usable but never silent about the leftover manual step.
    echo "warn: could not set the plugin userConfig (claude plugin configure failed)." >&2
    echo "      run: claude plugin configure reqogniloom@${marketplace_name}" >&2
  fi
  # The plugin ships its own skills/ and agents/ — nothing to copy separately.
  echo "export REQOGNILOOM_MCP_URL=\"$URL\""
  echo "export ${KEY_ENV}=\"reqlo_...\"   # set this in your shell"
}

install_codex() {
  require_bin codex
  # `--bearer-token-env-var` names the env var Codex reads and expands into
  # `Authorization: Bearer <key>`; Codex's Streamable-HTTP transport has no
  # custom-header option, so this is its ONLY way to carry the API key. Without
  # it the server is registered unauthenticated and every call 401s. The value
  # is an env-var *name*, never the key itself.
  run codex mcp add reqogniloom --url "$URL/mcp/" \
    --bearer-token-env-var "$KEY_ENV"
  local skills_dir
  skills_dir="$(resolve_skills_dir "$HOME/.codex/skills")"
  copy_skills "${REPO_ROOT}/dist/codex/skills" "$skills_dir"
  # SKILL.md links resolve '../../DOMAIN_MODEL.md' from skills/<name>/:
  copy_if_absent "${REPO_ROOT}/docs/agent-templates/DOMAIN_MODEL.md" \
    "$(dirname "$skills_dir")/DOMAIN_MODEL.md"
}

install_opencode_v1() {
  require_bin "$OPENCODE_BIN"
  # OpenCode does NOT expand `{env:...}` inside MCP header values (#2336): the
  # request would carry the literal placeholder and the server answers 401
  # "API key is required". The key is therefore read from $KEY_ENV at install
  # time and written as the header value. `--header` needs it in argv, so the
  # value is visible in the process list for this one call; the V2 path below
  # resolves it inside merge_config.py instead (environment only, never argv).
  # Without `--header` opencode registers the server with no credential and
  # reports "needs authentication" on connect.
  #
  # OpenCode 1 and 2 both connect to the Streamable HTTP endpoint /mcp/; V1 only
  # falls back to SSE if the server does not answer the POST (see
  # docs/clients/opencode-transport.md). The old /mcp/sse/ URL 404s on V2.
  local key_value header_value
  key_value="$(resolve_key_value)"
  # A dry-run must not echo the secret it just resolved.
  header_value="$key_value"
  if [ "$DRY_RUN" -eq 1 ]; then header_value="<hidden>"; fi
  run "$OPENCODE_BIN" mcp add reqogniloom --url "$URL/mcp/" \
    --header "X-API-Key=${header_value}"
  # Default to OpenCode's USER-level skills dir (never the CWD): a default of
  # `.opencode/skills` writes into whatever directory the installer happens to
  # run from — including this ReqogniLoom checkout — which the client smoke test
  # flagged as an installer defect. Pass --skills-dir for a per-project install.
  local skills_dir
  skills_dir="$(resolve_skills_dir "$HOME/.config/opencode/skills")"
  copy_skills "${REPO_ROOT}/dist/opencode/skills" "$skills_dir"
  # The listen command is a client artifact like the skills: install it into
  # OpenCode's user command dir so /reqogniloom-listen exists out of the box.
  install_listen_command "$skills_dir"
  # SKILL.md links resolve '../../DOMAIN_MODEL.md' from skills/<name>/:
  copy_if_absent "${REPO_ROOT}/docs/agent-templates/DOMAIN_MODEL.md" \
    "$(dirname "$skills_dir")/DOMAIN_MODEL.md"
}

# detect_opencode_major — echo the client binary's major version (1 or 2).
#
# Falls back to 1 whenever `--version` is missing or unparseable, so an absent or
# older binary keeps the long-standing V1 path instead of failing. The version
# output is captured *before* it is parsed on purpose: under `set -euo pipefail`
# a bare `"$OPENCODE_BIN" --version | sed … | head -1` aborts the whole installer
# when the binary is absent (127) or when `head` closes the pipe early
# (SIGPIPE/141) — the trailing `|| true` covers the latter, the capture covers
# the former.
detect_opencode_major() {
  local out major
  out="$("$OPENCODE_BIN" --version 2>/dev/null || true)"
  # V2 prints "opencode v2.2.5", V1 prints "1.18.35": skip any non-digit prefix
  # (program name, honourific "v"), then take the first major before a dot.
  major="$(printf '%s\n' "$out" | tr -d '\r' \
    | sed -nE 's/^[^0-9]*([0-9]+)\.[0-9]+.*/\1/p' | head -1 || true)"
  printf '%s\n' "${major:-1}"
}

# install_opencode_v2 — OpenCode V2 (beta) reads MCP servers from
# `mcp.servers.<name>` and `mcp add` does not write that shape, so the entry is
# merged into the JSON config by dist/opencode/merge_config.py instead. Writing
# the config needs no client binary, hence no require_bin here; merge_config.py
# refuses JSONC/invalid JSON and writes nothing in that case.
install_opencode_v2() {
  # merge_config.py reads the value of $KEY_ENV from the environment and writes
  # it into `mcp.servers.reqogniloom.headers` (OpenCode does not expand
  # `{env:...}` there, #2336) - the key never travels through argv.
  local config="${XDG_CONFIG_HOME:-$HOME/.config}/opencode/opencode.json"
  local merge_args=(--config "$config" --url "$URL" --key-env "$KEY_ENV")
  if [ "$DRY_RUN" -eq 1 ]; then merge_args+=(--dry-run); fi
  run python3 "${REPO_ROOT}/dist/opencode/merge_config.py" "${merge_args[@]}"
  # Skills and DOMAIN_MODEL.md are the same artifacts as on the V1 path.
  local skills_dir
  skills_dir="$(resolve_skills_dir "$HOME/.config/opencode/skills")"
  copy_skills "${REPO_ROOT}/dist/opencode/skills" "$skills_dir"
  install_listen_command "$skills_dir"
  # SKILL.md links resolve '../../DOMAIN_MODEL.md' from skills/<name>/:
  copy_if_absent "${REPO_ROOT}/docs/agent-templates/DOMAIN_MODEL.md" \
    "$(dirname "$skills_dir")/DOMAIN_MODEL.md"
}

# install_opencode — pick the installer path from the client binary's major
# version; an unknown/absent version keeps V1 (see detect_opencode_major).
install_opencode() {
  if [ "$(detect_opencode_major)" = 2 ]; then
    install_opencode_v2
  else
    install_opencode_v1
  fi
}

install_kimi_code() {
  local dir="${HOME}/.kimi-code"
  local file="${dir}/mcp.json"
  if [ "$DRY_RUN" -eq 0 ]; then mkdir -p "$dir"; fi
  backup_file "$file"
  local payload
  # Kimi's mcp.json schema keys off `transport` and resolves the bearer token
  # from `bearerTokenEnvVar`; a literal `headers.Authorization: Bearer ${VAR}`
  # is NOT interpolated and is sent verbatim (→ 401, no tools). The value is
  # an env-var *name*, never a secret.
  payload=$(cat <<JSON
{
  "mcpServers": {
    "reqogniloom": {
      "transport": "http",
      "url": "$URL/mcp/",
      "bearerTokenEnvVar": "${KEY_ENV}"
    }
  }
}
JSON
)
  if [ "$DRY_RUN" -eq 1 ]; then
    printf '[dry-run] merge into %s:\n%s\n' "$file" "$payload"
  else
    merge_mcp_server "$file" "$payload"
    echo "wrote $file"
  fi
  local skills_dir
  skills_dir="$(resolve_skills_dir "$HOME/.kimi-code/skills")"
  copy_skills "${REPO_ROOT}/dist/agent-skills" "$skills_dir"
  # SKILL.md links resolve '../../DOMAIN_MODEL.md' from skills/<name>/:
  copy_if_absent "${REPO_ROOT}/docs/agent-templates/DOMAIN_MODEL.md" \
    "$(dirname "$skills_dir")/DOMAIN_MODEL.md"
}

install_antigravity() {
  local dir="${HOME}/.gemini/config"
  local file="${dir}/mcp_config.json"
  # #2340: whether Antigravity expands ${VAR} placeholders in mcp_config.json is
  # unverified (no live installation in CI). The installer already knows both
  # values, so it writes them resolved and the config needs no client-side
  # expansion at all.
  local key_value
  key_value="$(resolve_key_value)"
  if [ "$DRY_RUN" -eq 0 ]; then mkdir -p "$dir"; fi
  # #2577 (audit): the config embeds the resolved API key, so its backup must
  # not keep a world/group-readable mode. `backup_file` copies the existing
  # mode; chmod the copy it just created.
  local backup
  backup="$(backup_file "$file" | sed -n 's/^backup: //p')"
  if [ -n "$backup" ] && [ -e "$backup" ]; then
    run chmod 600 "$backup"
  fi
  local payload
  payload=$(cat <<JSON
{
  "mcpServers": {
    "reqogniloom": {
      "type": "sse",
      "url": "$URL/mcp/sse/",
      "headers": { "X-API-Key": "${key_value}" }
    }
  }
}
JSON
)
  if [ "$DRY_RUN" -eq 1 ]; then
    # A dry-run must not echo the secret it just resolved.
    printf '[dry-run] merge into %s:\n%s\n' "$file" "${payload//$key_value/<hidden>}"
  else
    merge_mcp_server "$file" "$payload"
    echo "wrote $file"
  fi
  # Copy the packaged skills offline (not `npx skills add`, which needs network).
  # Default to Antigravity's USER-level skills dir, sibling of the
  # `~/.gemini/config/mcp_config.json` written above — a CWD-relative default
  # (`.agents/skills`) would write into whatever directory the installer runs
  # from, including this checkout. Pass --skills-dir for a per-project install.
  local skills_dir
  skills_dir="$(resolve_skills_dir "$HOME/.gemini/skills")"
  copy_skills "${REPO_ROOT}/dist/plugins/antigravity/reqogniloom/skills" "$skills_dir"
  copy_if_absent "${REPO_ROOT}/dist/plugins/antigravity/reqogniloom/DOMAIN_MODEL.md" \
    "$(dirname "$skills_dir")/DOMAIN_MODEL.md"
}

# install_hermes_plugin - agent + dashboard plugin (issue #1352).
#
# The plugin lives in `integrations/hermes-agent-plugin/` and keeps its own
# SemVer + minServerVersion (ADR-017 decision 2), so it is NOT version-coupled
# to VERSION. A symlink is preferred over a copy: `git pull` then updates the
# installed plugin without re-running the installer. Hosts where symlinks are
# unavailable fall back to a copy; re-run with --force/--refresh to replace that
# copy (timestamped backup first) or remove it manually.
install_hermes_plugin() {
  local src="${REPO_ROOT}/integrations/hermes-agent-plugin"
  local dst="${HERMES_PLUGINS_DIR:-$HOME/.hermes/plugins}/reqogniloom"
  if [ ! -d "$src" ]; then
    echo "warn: plugin source '$src' not found (client '$CLIENT')" >&2
    return 0
  fi
  if [ -L "$dst" ]; then
    if [ "$REFRESH" -eq 1 ]; then
      # Remove the link itself (never the target) and re-link; `ln -sfn` is not
      # portable across all hosts the installer supports.
      run rm -f "$dst"
      run ln -s "$src" "$dst"
      echo "refreshed: $dst -> $src"
    else
      echo "skip: $dst (symlink; follows git pull — pass --refresh to re-link)"
    fi
    return 0
  fi
  if [ -e "$dst" ]; then
    if [ "$REFRESH" -eq 0 ]; then
      echo "skip: $dst (already present; pass --refresh to update)"
      return 0
    fi
    backup_file "$dst"
    run rm -rf "$dst"
  fi
  if [ "$DRY_RUN" -eq 1 ]; then
    printf '[dry-run] ln -s %s %s\n' "$src" "$dst"
    return 0
  fi
  mkdir -p "$(dirname "$dst")"
  if ln -s "$src" "$dst" 2>/dev/null; then
    echo "installed: $dst -> $src"
  else
    cp -R "$src" "$dst"
    echo "installed: $dst (copy; pass --refresh to update)"
  fi
}

# install_hermes_desktop_plugin - build and copy the Hermes desktop plugin (#2337).
#
# `integrations/hermes-plugin/reqogniloom` is a second, independent artifact
# next to the agent/dashboard plugin: Vite/TS source, its own
# `hermes-plugin.json` (`main: dist/plugin.js`) and a gitignored `dist/`. A
# fresh clone therefore has no `dist/plugin.js`, so the one-command installer
# has to build it before copying - otherwise it installs a plugin whose `main`
# points at nothing. HERMES_DESKTOP_PLUGIN_SRC is a test override (like
# HERMES_PLUGINS_DIR) so the build never has to run inside the checkout.
install_hermes_desktop_plugin() {
  local src="${HERMES_DESKTOP_PLUGIN_SRC:-${REPO_ROOT}/integrations/hermes-plugin/reqogniloom}"
  local dst="${HERMES_HOME:-$HOME/.hermes}/desktop-plugins/reqogniloom"
  if [ ! -d "$src" ]; then
    echo "warn: desktop plugin source '$src' not found (client '$CLIENT')" >&2
    return 0
  fi
  if [ -e "$dst" ] && [ "$REFRESH" -eq 0 ]; then
    echo "skip: $dst (already present; pass --refresh to update)"
    return 0
  fi
  if [ "$DRY_RUN" -eq 0 ] && ! command -v npm >/dev/null 2>&1; then
    echo "warn: npm not found on PATH - cannot build the Hermes desktop plugin" >&2
    return 0
  fi
  # `dist/` is not checked in: build it in place first.
  if ! ( cd "$src" && run npm ci --no-audit --no-fund && run npm run build ); then
    echo "warn: building the Hermes desktop plugin failed - not installed" >&2
    echo "      (run 'npm ci && npm run build' in $src, then re-run with --refresh)" >&2
    return 0
  fi
  if [ "$DRY_RUN" -eq 0 ] && [ ! -f "$src/dist/plugin.js" ]; then
    echo "warn: '$src/dist/plugin.js' missing after the build - not installed" >&2
    return 0
  fi
  if [ -e "$dst" ]; then
    backup_file "$dst"
    run rm -rf "$dst"
  fi
  local entry
  for entry in hermes-plugin.json package.json README.md dist; do
    copy_if_absent "$src/$entry" "$dst/$entry"
  done
}

install_hermes() {
  require_bin hermes
  # `hermes mcp add` is discovery-first: it prompts for a key on a TTY and
  # probes the server, which does not work as an installer step. Use Hermes'
  # own non-interactive config writer instead (same `mcp_servers` schema, deep
  # merge, idempotent). The API key is referenced by env-var name only;
  # Hermes interpolates ${VAR} from ~/.hermes/.env at spawn time.
  local cfg
  cfg="$(hermes config path 2>/dev/null || true)"
  if [ -n "$cfg" ]; then backup_file "$cfg"; fi
  run hermes config set mcp_servers.reqogniloom.url "$URL/mcp/"
  # #2337: X-API-Key is the one header every client accepts, and the only one
  # for which the server creates an mcp-session-id (Authorization: Bearer is
  # answered statelessly). Codex stays the single Bearer exception. The value
  # stays an env reference - Hermes interpolates ${VAR} from ~/.hermes/.env.
  run hermes config set mcp_servers.reqogniloom.headers.X-API-Key "\${${KEY_ENV}}"
  # Hermes reads SKILL.md skills like the other clients: install the same canonical
  # canonical skills, then the ReqogniLoom wrapper skill.
  local skills_dir="${SKILLS_DIR:-$HOME/.hermes/skills}"
  copy_skills "${REPO_ROOT}/dist/agent-skills" "$skills_dir"
  copy_if_absent "${REPO_ROOT}/integrations/hermes-skill/reqogniloom" \
    "${skills_dir}/reqogniloom"
  if [ "$WITH_DASHBOARD" -eq 1 ]; then
    install_hermes_plugin
  fi
  install_hermes_desktop_plugin
}

case "$CLIENT" in
  claude-code) confirm; install_claude_code ;;
  codex) confirm; install_codex ;;
  opencode) confirm; install_opencode ;;
  opencode-v2) confirm; install_opencode_v2 ;;
  kimi-code) confirm; install_kimi_code ;;
  antigravity) confirm; install_antigravity ;;
  hermes) confirm; install_hermes ;;
  *) echo "unknown client: $CLIENT" >&2; usage 1 ;;
esac

echo "install: $CLIENT configured"
if [ "$CLIENT" != "kimi-code" ] && [ "$CLIENT" != "antigravity" ]; then
  # A dry-run must stay side-effect free: preview the verify step, never exec it.
  if [ "$DRY_RUN" -eq 1 ]; then
    printf '[dry-run] skip: bash %s --client %s\n' "$SCRIPT_DIR/verify.sh" "$CLIENT"
  else
    # Invoke through `bash`: a Windows checkout (core.fileMode=false) does not
    # materialise the index's 100755 bit, so a direct `exec` fails with exit 126
    # even though the repository mode is correct (#1350).
    exec bash "$SCRIPT_DIR/verify.sh" --client "$CLIENT"
  fi
fi
