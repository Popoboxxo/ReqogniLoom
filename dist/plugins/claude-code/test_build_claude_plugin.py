import json
import re
import subprocess
import sys
from pathlib import Path

from build_claude_plugin import discover_skill_names

BUILD_DIR = Path(__file__).resolve().parent
REPO_ROOT = BUILD_DIR.parent.parent.parent


def test_build_claude_plugin_produces_valid_manifests(tmp_path):
    result = subprocess.run(
        [sys.executable, str(BUILD_DIR / "build_claude_plugin.py"),
         "--out", str(tmp_path)],
        capture_output=True, text=True, cwd=REPO_ROOT,
    )
    assert result.returncode == 0, result.stderr

    plugin_json = json.loads(
        (tmp_path / "reqogniloom" / ".claude-plugin" / "plugin.json").read_text()
    )
    assert plugin_json["name"] == "reqogniloom"
    assert plugin_json["version"] == (REPO_ROOT / "VERSION").read_text().strip()

    mcp_json = json.loads(
        (tmp_path / "reqogniloom" / ".mcp.json").read_text()
    )
    server = mcp_json["mcpServers"]["reqogniloom"]
    assert server["type"] == "http"
    assert server["url"] == "${user_config.mcp_url}/mcp/"
    assert server["headers"]["X-API-Key"] == "${user_config.api_key}"
    assert "reqlo_" not in json.dumps(mcp_json)  # no real key leaked into template

    architect_md = (
        tmp_path / "reqogniloom" / "agents" / "requirements-architecture-manager.md"
    ).read_text()
    assert "mcp__plugin_reqogniloom_reqogniloom__requirement_create" in architect_md
    # Task 3 addition survives packaging.
    assert "mcp__plugin_reqogniloom_reqogniloom__goal_read" in architect_md

    change_manager_md = (
        tmp_path / "reqogniloom" / "agents" / "change-manager.md"
    ).read_text()
    assert "mcp__plugin_reqogniloom_reqogniloom__change_request_create" in change_manager_md
    assert "mcp__plugin_reqogniloom_reqogniloom__review_approve" in change_manager_md

    # marketplace.json must live under .claude-plugin/ at the marketplace
    # root so `claude plugin marketplace add <out_dir>` finds it.
    assert not (tmp_path / "marketplace.json").exists(), (
        "marketplace.json must not be written directly into out_dir root"
    )
    marketplace = json.loads(
        (tmp_path / ".claude-plugin" / "marketplace.json").read_text()
    )
    assert marketplace["plugins"][0]["name"] == "reqogniloom"
    assert marketplace["plugins"][0]["source"] == "./reqogniloom"

    skill = (
        tmp_path / "reqogniloom" / "skills" / "ccb-approval-and-baseline" / "SKILL.md"
    ).read_text()
    assert skill == (
        REPO_ROOT / "dist" / "agent-skills" / "ccb-approval-and-baseline" / "SKILL.md"
    ).read_text(), "process skill must be byte-identical to Task 4's staged copy"
    assert "tools:" not in skill.split("---", 2)[1]  # skills stay unrestricted

    # DOMAIN_MODEL.md must ship at the plugin root, byte-identical to source,
    # so the 10 relative links from agents/<role>.md (../DOMAIN_MODEL.md) and
    # skills/<name>/SKILL.md (../../DOMAIN_MODEL.md) both resolve.
    domain_model = tmp_path / "reqogniloom" / "DOMAIN_MODEL.md"
    assert domain_model.read_text() == (
        REPO_ROOT / "docs" / "agent-templates" / "DOMAIN_MODEL.md"
    ).read_text()
    assert "](../DOMAIN_MODEL.md)" in architect_md
    assert "](../../DOMAIN_MODEL.md)" in skill
    assert "](../skills/vmodell-decomposition/SKILL.md)" in architect_md


def test_plugin_declares_user_config_and_mcp_uses_it(tmp_path):
    """`.mcp.json` must not depend on ambient environment variables.

    Claude Code expands `${user_config.<key>}` in a plugin's `.mcp.json` from
    the `userConfig` block in `.claude-plugin/plugin.json`, so the two files
    are one contract: every reference needs a declared key, and both required
    keys need to be prompt-visible (`title`/`description`) — an unset key
    silently yields an unusable MCP url or an empty API key.
    """
    result = subprocess.run(
        [sys.executable, str(BUILD_DIR / "build_claude_plugin.py"),
         "--out", str(tmp_path)],
        capture_output=True, text=True, cwd=REPO_ROOT,
    )
    assert result.returncode == 0, result.stderr

    plugin = json.loads(
        (tmp_path / "reqogniloom" / ".claude-plugin" / "plugin.json").read_text()
    )
    user_config = plugin["userConfig"]
    assert set(user_config) == {"mcp_url", "api_key", "workspace_id"}
    assert user_config["mcp_url"] == {
        "type": "string",
        "title": "ReqogniLoom URL",
        "description": (
            "Base URL, no path; do not end in /mcp "
            "(e.g. https://reqlo.example.com)"
        ),
        "required": True,
    }
    assert user_config["api_key"]["type"] == "string"
    assert user_config["api_key"]["title"] == "API key"
    assert user_config["api_key"]["sensitive"] is True
    assert user_config["api_key"]["required"] is True

    server = json.loads(
        (tmp_path / "reqogniloom" / ".mcp.json").read_text()
    )["mcpServers"]["reqogniloom"]
    assert server["url"] == "${user_config.mcp_url}/mcp/"
    assert "mcp_url" in server["url"]
    assert server["headers"]["X-API-Key"] == "${user_config.api_key}"

    # No ambient-env fallback and no literal credential in either manifest.
    rendered = json.dumps(plugin) + json.dumps(server)
    assert "REQOGNILOOM_" not in rendered
    assert "reqlo_" not in rendered


def test_generated_mcp_config_uses_streamable_http_not_sse(tmp_path):
    """#1960: the Claude plugin must target the canonical Streamable HTTP
    endpoint, not the legacy SSE endpoint.

    A POST to `/mcp/sse/` is rejected with 405 (see
    `backend/mcp_server/tests/test_e2e_sse_transport.py`), so an `sse` server
    config hands Claude Code a transport that can never carry JSON-RPC.
    """
    subprocess.run(
        [sys.executable, str(BUILD_DIR / "build_claude_plugin.py"),
         "--out", str(tmp_path)],
        cwd=REPO_ROOT, check=True,
    )
    raw = (tmp_path / "reqogniloom" / ".mcp.json").read_text(encoding="utf-8")
    server = json.loads(raw)["mcpServers"]["reqogniloom"]
    assert server["type"] == "http"
    assert server["type"] != "sse"
    assert server["url"] == "${user_config.mcp_url}/mcp/"
    assert "/mcp/sse/" not in server["url"]
    assert "/mcp/sse/" not in raw
    assert server["headers"]["X-API-Key"] == "${user_config.api_key}"


def test_build_claude_plugin_all_json_files_parse(tmp_path):
    subprocess.run(
        [sys.executable, str(BUILD_DIR / "build_claude_plugin.py"),
         "--out", str(tmp_path)],
        cwd=REPO_ROOT, check=True,
    )
    for json_file in tmp_path.rglob("*.json"):
        json.loads(json_file.read_text(encoding="utf-8"))  # raises on invalid JSON


def test_generated_agent_tool_refs_match_the_manifest(tmp_path):
    """Issue #1974: every mcp__ tool ref in an agent must resolve to a real tool.

    The old generator emitted ``mcp__reqogniloom__<dotted-name>``; Claude Code
    actually exposes plugin MCP tools as
    ``mcp__plugin_<plugin>_<server>__<tool-with-underscores>``, so all 155 refs
    matched nothing. Deriving the expected identifiers from the committed
    manifest (rather than hardcoding them here) makes a renamed or added tool
    fail this check too.

    The pinned total (158) counts every ``tools:`` entry across the seven role
    files; the four ``change_request.impact_*`` refs added by the change-impact
    audit took it from 155 to 159, and ``change_request.adopt_finding`` (the
    Editor+ MCP adopt path for one finding) took it to 160. AUD-043 retired the
    duplicate ``delete`` tools (``adr.delete``, ``issue.delete``, ``risk.delete``)
    and put ``risk.outdate`` in their place, taking it to 158. The number is the
    source templates' own count — bump it here only together with a role file,
    never to make a build pass.
    """
    result = subprocess.run(
        [sys.executable, str(BUILD_DIR / "build_claude_plugin.py"),
         "--out", str(tmp_path)],
        capture_output=True, text=True, cwd=REPO_ROOT,
    )
    assert result.returncode == 0, result.stderr

    manifest = json.loads(
        (REPO_ROOT / "docs" / "agent-templates" / "tool-manifest.json").read_text(
            encoding="utf-8"
        )
    )
    expected = {
        f"mcp__plugin_reqogniloom_reqogniloom__{tool['name'].replace('.', '_')}"
        for tool in manifest["tools"]
    }

    agents = sorted((tmp_path / "reqogniloom" / "agents").glob("*.md"))
    assert len(agents) == 7
    ref_re = re.compile(r"mcp__[a-zA-Z0-9_]+")
    seen = 0
    for agent in agents:
        for ref in ref_re.findall(agent.read_text(encoding="utf-8")):
            seen += 1
            assert ref in expected, f"{agent.name}: unknown tool ref {ref}"
    assert seen == 158, f"expected 158 tool refs across 7 agents, got {seen}"


def test_build_copies_hooks_scripts_and_commands(tmp_path):
    """Listen-mode sources reach the plugin root, and workspace_id is declared.

    The hook JSON, the relay and the command are plain copies of
    docs/agent-templates/claude-plugin/ — a source edit that never reached
    dist/ would ship a plugin whose /reqogniloom:listen command does not exist.
    """
    result = subprocess.run(
        [sys.executable, str(BUILD_DIR / "build_claude_plugin.py"),
         "--out", str(tmp_path)],
        capture_output=True, text=True, cwd=REPO_ROOT,
    )
    assert result.returncode == 0, result.stderr

    plugin_root = tmp_path / "reqogniloom"
    source_dir = REPO_ROOT / "docs" / "agent-templates" / "claude-plugin"
    for relative in (
        "hooks/hooks.json",
        "scripts/capture-hook.mjs",
        "scripts/listen.mjs",
        "commands/listen.md",
    ):
        generated = plugin_root / relative
        assert generated.is_file(), f"missing {relative}"
        assert generated.read_text(encoding="utf-8") == (
            source_dir / relative
        ).read_text(encoding="utf-8"), f"{relative} is not a byte-identical copy"

    hooks = json.loads((plugin_root / "hooks" / "hooks.json").read_text())
    hook = hooks["hooks"]["UserPromptSubmit"][0]["hooks"][0]
    assert hook["type"] == "command"
    assert "capture-hook.mjs" in hook["command"]
    assert hook["async"] is True
    assert hook["timeout"] == 60

    plugin = json.loads((plugin_root / ".claude-plugin" / "plugin.json").read_text())
    workspace = plugin["userConfig"]["workspace_id"]
    assert workspace["type"] == "string"
    assert workspace["required"] is False


def test_discover_skill_names_matches_the_canonical_skill_set():
    """The skill set is derived from dist/agent-skills/ rather than written
    out as a literal, so a new skill added by
    docs/agent-templates/package_skills.py cannot land in this package while
    the other three silently ship without it. Pinning the derived set keeps
    that derivation honest."""
    assert discover_skill_names(REPO_ROOT / "dist" / "agent-skills") == [
        "artefakt-ableitung", "ccb-approval-and-baseline", "document-projection",
        "interview-management",
        "reqogniloom-support", "risk-derivation", "test-lifecycle",
        "traceability-audit", "vmodell-decomposition",
    ]

