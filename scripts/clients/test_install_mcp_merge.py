"""H-150: the installer merges its MCP entry instead of overwriting the config.

``install_kimi_code`` and ``install_antigravity`` used to write their whole
payload with ``>`` over ``mcp.json``/``mcp_config.json``, silently dropping
every other MCP server and unrelated setting a user kept in that file. These
tests pin the merge (other keys and servers survive, the managed entry is
replaced) and the fail-closed behaviour on an unreadable config.
"""
from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
INSTALL_SH = REPO_ROOT / "scripts" / "clients" / "install.sh"

KEY_VALUE = "reqlo_test_key"
CLIENTS = ["kimi-code", "antigravity"]


def _run(tmp_path: Path, client: str) -> subprocess.CompletedProcess[str]:
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    env = dict(os.environ)
    env.update({"HOME": str(home), "MY_KEY": KEY_VALUE})
    return subprocess.run(
        [
            "bash",
            str(INSTALL_SH),
            "--client",
            client,
            "--url",
            "http://h:8001",
            "--key-env",
            "MY_KEY",
            "--skills-dir",
            str(tmp_path / "skills"),
            "--yes",
        ],
        cwd=str(REPO_ROOT),
        env=env,
        text=True,
        capture_output=True,
    )


def _config(tmp_path: Path, client: str) -> Path:
    if client == "kimi-code":
        return tmp_path / "home" / ".kimi-code" / "mcp.json"
    return tmp_path / "home" / ".gemini" / "config" / "mcp_config.json"


@pytest.mark.parametrize("client", CLIENTS)
def test_existing_config_is_merged_not_overwritten(tmp_path: Path, client: str) -> None:
    config = _config(tmp_path, client)
    config.parent.mkdir(parents=True, exist_ok=True)
    config.write_text(
        json.dumps(
            {
                "mcpServers": {"other": {"url": "http://other/mcp/"}},
                "theme": "dark",
            }
        ),
        encoding="utf-8",
    )

    result = _run(tmp_path, client)

    assert result.returncode == 0, result.stderr
    data = json.loads(config.read_text(encoding="utf-8"))
    assert data["theme"] == "dark"
    assert data["mcpServers"]["other"] == {"url": "http://other/mcp/"}
    assert "reqogniloom" in data["mcpServers"]

    # A re-run replaces only the managed entry; nothing else is lost.
    result = _run(tmp_path, client)

    assert result.returncode == 0, result.stderr
    data = json.loads(config.read_text(encoding="utf-8"))
    assert data["theme"] == "dark"
    assert data["mcpServers"]["other"] == {"url": "http://other/mcp/"}


@pytest.mark.parametrize("client", CLIENTS)
def test_invalid_existing_config_is_left_untouched(tmp_path: Path, client: str) -> None:
    config = _config(tmp_path, client)
    config.parent.mkdir(parents=True, exist_ok=True)
    config.write_text("{not json", encoding="utf-8")

    result = _run(tmp_path, client)

    assert result.returncode != 0
    assert "refusing to overwrite" in result.stderr
    assert config.read_text(encoding="utf-8") == "{not json"
