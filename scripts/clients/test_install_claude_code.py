"""Tests for the Claude Code installer path in ``scripts/clients/install.sh``.

#2338: ``plugin install`` alone leaves the plugin's ``userConfig`` unset, so
``.mcp.json`` keeps an unresolved ``${user_config.*}`` and the plugin's own MCP
entry is unusable - even when a separate user-scope entry in ``~/.claude.json``
reports "Connected". The installer therefore has to write ``mcp_url`` and
``api_key`` itself, through ``--values-stdin`` (never argv, so the key cannot
leak into ``ps`` or the shell history).

A fake ``claude`` on ``PATH`` keeps the test independent of a real Claude Code
installation and records both the argv and the stdin payload.
"""
from __future__ import annotations

import json
import os
import stat
import subprocess
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
INSTALL_SH = REPO_ROOT / "scripts" / "clients" / "install.sh"

KEY_VALUE = "reqlo_test_key"

FAKE_CLAUDE = """#!/usr/bin/env bash
printf '%s\\n' "$*" >> "$FAKE_CLAUDE_LOG"
case "${1:-}" in
  plugin)
    case "${2:-}" in
      marketplace|install) exit 0 ;;
      configure)
        for arg in "$@"; do
          if [ "$arg" = "--values-stdin" ]; then
            cat > "$FAKE_CLAUDE_STDIN_LOG"
            exit 0
          fi
        done
        printf '%s\\n' '{"configured": ["mcp_url", "api_key"], "unconfigured": []}'
        exit 0
        ;;
    esac
    ;;
  mcp)
    if [ "${2:-}" = "list" ]; then
      printf 'reqogniloom  connected\\n'
      exit 0
    fi
    ;;
esac
exit 0
"""


def _run(
    tmp_path: Path, *extra: str, env: dict[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    fake = bin_dir / "claude"
    fake.write_text(FAKE_CLAUDE, encoding="utf-8")
    fake.chmod(fake.stat().st_mode | stat.S_IXUSR)

    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    run_env = dict(os.environ)
    run_env.update(
        {
            "HOME": str(home),
            "PATH": f"{bin_dir}:/usr/local/bin:/usr/bin:/bin",
            "FAKE_CLAUDE_LOG": str(tmp_path / "claude.log"),
            "FAKE_CLAUDE_STDIN_LOG": str(tmp_path / "claude-stdin.log"),
            "MY_KEY": KEY_VALUE,
        }
    )
    run_env.update(env or {})
    return subprocess.run(
        [
            "bash",
            str(INSTALL_SH),
            "--client",
            "claude-code",
            "--url",
            "http://h:8001",
            "--key-env",
            "MY_KEY",
            "--yes",
            *extra,
        ],
        cwd=str(REPO_ROOT),
        env=run_env,
        text=True,
        capture_output=True,
    )


def test_install_sets_user_config_through_stdin(tmp_path: Path) -> None:
    result = _run(tmp_path)

    assert result.returncode == 0, result.stderr
    calls = (tmp_path / "claude.log").read_text(encoding="utf-8")
    assert "plugin marketplace add" in calls
    assert "plugin install reqogniloom@reqogniloom-marketplace --scope user -y" in calls
    assert "plugin configure reqogniloom@reqogniloom-marketplace --values-stdin" in calls
    # The key travels over stdin only - never argv.
    assert KEY_VALUE not in calls

    values = json.loads((tmp_path / "claude-stdin.log").read_text(encoding="utf-8"))
    assert values == {"mcp_url": "http://h:8001", "api_key": KEY_VALUE}


def test_missing_key_is_rejected_before_installing(tmp_path: Path) -> None:
    result = _run(tmp_path, env={"MY_KEY": ""})

    assert result.returncode != 0
    assert "MY_KEY is not set" in result.stderr
    assert not (tmp_path / "claude.log").exists()


def test_dry_run_previews_without_configuring(tmp_path: Path) -> None:
    result = _run(tmp_path, "--dry-run")

    assert result.returncode == 0, result.stderr
    assert (
        "[dry-run] claude plugin configure reqogniloom@reqogniloom-marketplace --values-stdin"
        in result.stdout
    )
    assert "[dry-run] stdin:" in result.stdout
    assert KEY_VALUE not in result.stdout
    assert not (tmp_path / "claude.log").exists()
