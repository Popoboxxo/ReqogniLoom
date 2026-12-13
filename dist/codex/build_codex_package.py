"""Codex CLI gets config + skills only, no bespoke plugin code — same reasoning
as the OpenCode package (see build_opencode_package.py): Codex CLI has no rich
plugin-bundle concept the way Claude Code does, it just reads MCP servers out of
~/.codex/config.toml (or a trusted project's .codex/config.toml) and reads
SKILL.md files in the same Agent Skills format Claude Code, Antigravity and
OpenCode use, so this reuses dist/agent-skills/ verbatim.

Two deliberate deviations from the JSON-based packages:

1. TOML, not JSON. Codex's config is TOML and the stdlib's tomllib is read-only,
   so the snippet is hand-formatted. Values still go through json.dumps() —
   a TOML basic string and a JSON string share their escaping rules, so this
   gets quoting right without adding a tomli-w dependency for four lines.

2. Authorization: Bearer, not X-API-Key. Codex's url-based (Streamable HTTP)
   transport offers ``bearer_token_env_var`` (an env var name whose value Codex
   sends as "Authorization: Bearer <value>") and, since 0.151, custom headers
   via ``env_http_headers``/``http_headers``. This package deliberately uses
   the Bearer form: one key, one transport, and no header value to keep in sync.
   backend/mcp_server/views.py accepts either header for a reqlo_ key, so the
   same API key works — only the transport differs. Endpoint is /mcp/ (the
   single-request/response JSON-RPC endpoint) rather than /mcp/sse/, matching
   Codex's Streamable HTTP model instead of a long-lived event stream.

3. Version marker in a comment, not a manifest field. The payload is
``skills/`` plus this one snippet -- there is no manifest slot the way the npm
package has ``package.json``. Codex's ``config.toml`` is a third-party schema,
so an unknown top-level key risks a hard config load failure that would take
the whole client down; a comment is inert, is the first line a human sees when
diffing two tarballs, and is derived from the repo ``VERSION`` exactly like the
OpenCode, Claude Code and Antigravity builders.

The URL is a literal placeholder, not an ${ENV} template: Codex does not expand
env vars inside `url`, only the token indirection above is supported. The
snippet is meant to be pasted and edited.

Note on DOMAIN_MODEL.md: as in the OpenCode package, the copied SKILL.md files
keep their "../../DOMAIN_MODEL.md" relative link. This package is not
self-contained — its skills/ directory is meant to be relocated by the user into
their own project, where "../../" resolves against that project's structure, so
copying DOMAIN_MODEL.md here would not fix the link post-move.
"""
import argparse
import json
import shutil
from pathlib import Path

BUILD_DIR = Path(__file__).resolve().parent
REPO_ROOT = BUILD_DIR.parent.parent
SKILLS_SRC = REPO_ROOT / "dist" / "agent-skills"
#: The repo ``VERSION`` file is the single source of truth for every generated
#: client package (ADR-017); the same file the OpenCode, Claude Code and
#: Antigravity builders read.
VERSION_FILE = REPO_ROOT / "VERSION"
SERVER_NAME = "reqogniloom"
MCP_URL = "https://your-reqogniloom-host/mcp/"
API_KEY_ENV_VAR = "REQOGNILOOM_API_KEY"


def discover_skill_names(skills_src: Path) -> list[str]:
    """Every immediate subdirectory of skills_src that holds a SKILL.md.

    Derived rather than hardcoded: docs/agent-templates/package_skills.py owns
    the skill set, and a literal list in one builder could be updated while the
    other three silently shipped without the new skill. Sorted so repeated
    generation stays byte-for-byte deterministic.
    """
    return sorted(
        entry.name
        for entry in skills_src.iterdir()
        if entry.is_dir() and (entry / "SKILL.md").is_file()
    )


def build(out_dir: Path, skills_src: Path = SKILLS_SRC) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    # ADR-017: the repo VERSION file is the only version source; read at build
    # time so a bumped VERSION changes this package instead of only its filename.
    version = VERSION_FILE.read_text(encoding="utf-8").strip()

    (out_dir / "config.toml.snippet").write_text(
        f"# ReqogniLoom client package {version} (from the repo VERSION file).\n"
        "# Paste into ~/.codex/config.toml (global) or .codex/config.toml\n"
        "# (project-scoped, trusted projects only).\n"
        "# Replace the url host with your ReqogniLoom deployment and export\n"
        f"# {API_KEY_ENV_VAR}=reqlo_... before starting Codex CLI.\n"
        f"[mcp_servers.{SERVER_NAME}]\n"
        f"url = {json.dumps(MCP_URL)}\n"
        f"bearer_token_env_var = {json.dumps(API_KEY_ENV_VAR)}\n",
        encoding="utf-8",
    )

    skills_out = out_dir / "skills"
    if skills_out.exists():
        shutil.rmtree(skills_out)
    for skill_name in discover_skill_names(skills_src):
        dst = skills_out / skill_name
        dst.mkdir(parents=True, exist_ok=True)
        shutil.copy2(skills_src / skill_name / "SKILL.md", dst / "SKILL.md")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", type=Path, default=BUILD_DIR)
    parser.add_argument("--skills-src", type=Path, default=SKILLS_SRC)
    args = parser.parse_args()
    build(args.out, skills_src=args.skills_src)
