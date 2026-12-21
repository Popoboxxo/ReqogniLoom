"""Tests for the Antigravity installer path in ``scripts/clients/install.sh``.

#2340: the client-side expansion of ``${VAR}`` placeholders in
``mcp_config.json`` is unverified for Antigravity (no live installation in CI),
so the installer writes the URL and the API key resolved at install time. The
test pins the written config and the fail-closed behaviour of an unset
``--key-env`` variable.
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


def _run(
    tmp_path: Path, *extra: str, env: dict[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    run_env = dict(os.environ)
    run_env.update({"HOME": str(home), "MY_KEY": KEY_VALUE})
    run_env.update(env or {})
    return subprocess.run(
        [
            "bash",
            str(INSTALL_SH),
            "--client",
            "antigravity",
            "--url",
            "http://h:8001",
            "--key-env",
            "MY_KEY",
            "--skills-dir",
            str(tmp_path / "skills"),
            "--yes",
            *extra,
        ],
        cwd=str(REPO_ROOT),
        env=run_env,
        text=True,
        capture_output=True,
    )


def config_path(tmp_path: Path) -> Path:
    return tmp_path / "home" / ".gemini" / "config" / "mcp_config.json"


def test_config_is_written_with_resolved_values(tmp_path: Path) -> None:
    result = _run(tmp_path)

    assert result.returncode == 0, result.stderr
    raw = config_path(tmp_path).read_text(encoding="utf-8")
    entry = json.loads(raw)["mcpServers"]["reqogniloom"]
    assert entry["url"] == "http://h:8001/mcp/sse/"
    assert entry["headers"] == {"X-API-Key": KEY_VALUE}
    # No placeholder survives: the installer resolved it (#2340).
    assert "${" not in raw


def test_dry_run_does_not_print_the_key(tmp_path: Path) -> None:
    result = _run(tmp_path, "--dry-run")

    assert result.returncode == 0, result.stderr
    assert KEY_VALUE not in result.stdout
    assert "<hidden>" in result.stdout
    assert not config_path(tmp_path).exists()


def test_missing_key_is_rejected_without_writing(tmp_path: Path) -> None:
    result = _run(tmp_path, env={"MY_KEY": ""})

    assert result.returncode != 0
    assert "MY_KEY is not set" in result.stderr
    assert not config_path(tmp_path).exists()


def test_config_and_backup_are_user_only(tmp_path: Path) -> None:
    """#2577 (audit): the config embeds the API key, so neither it nor its
    backup may be group/world-readable."""
    first = _run(tmp_path)
    assert first.returncode == 0, first.stderr
    assert stat.S_IMODE(config_path(tmp_path).stat().st_mode) == 0o600

    # A second run backs up the existing config before merging.
    second = _run(tmp_path)
    assert second.returncode == 0, second.stderr
    backups = list(config_path(tmp_path).parent.glob("mcp_config.json.bak-*"))
    assert backups, "expected a backup of the existing config"
    for backup in backups:
        assert stat.S_IMODE(backup.stat().st_mode) == 0o600, backup
