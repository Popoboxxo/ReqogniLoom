"""Tests for the Hermes installer path in ``scripts/clients/install.sh`` (#2337).

Two regressions are pinned here:

* the MCP entry uses ``X-API-Key`` - the header the server turns into an
  ``mcp-session-id`` - instead of ``Authorization: Bearer``;
* the desktop plugin is built (``npm ci && npm run build``) and copied to
  ``$HERMES_HOME/desktop-plugins/reqogniloom`` instead of being silently
  skipped (its ``dist/`` is gitignored, so a fresh clone has nothing to load).

A fake ``hermes`` and ``npm`` on ``PATH`` keep the test independent of a real
host, a network and the developer's own ``~/.hermes``. ``HERMES_HOME`` and
``HERMES_DESKTOP_PLUGIN_SRC`` point the installer at the scratch tree, so the
build never runs inside the checkout.
"""
from __future__ import annotations

import os
import stat
import subprocess
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
INSTALL_SH = REPO_ROOT / "scripts" / "clients" / "install.sh"

FAKE_HERMES = """#!/usr/bin/env bash
printf '%s\\n' "$*" >> "$FAKE_HERMES_LOG"
case "${1:-}" in
  config)
    case "${2:-}" in
      path) printf '%s\\n' "$HOME/.hermes/config.yaml" ;;
    esac
    ;;
  mcp)
    printf '✓ reqogniloom  Connected\\n'
    ;;
esac
exit 0
"""

FAKE_NPM = """#!/usr/bin/env bash
printf '%s\\n' "$*" >> "$FAKE_NPM_LOG"
case "${1:-}" in
  ci) mkdir -p node_modules ;;
  run)
    if [ "${2:-}" = "build" ]; then
      mkdir -p dist
      printf 'export default {}\\n' > dist/plugin.js
    fi
    ;;
esac
exit 0
"""


def _fake_bin(tmp_path: Path) -> Path:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    for name, body in (("hermes", FAKE_HERMES), ("npm", FAKE_NPM)):
        script = bin_dir / name
        script.write_text(body, encoding="utf-8")
        script.chmod(script.stat().st_mode | stat.S_IXUSR)
    return bin_dir


def _plugin_source(tmp_path: Path) -> Path:
    """A minimal stand-in for ``integrations/hermes-plugin/reqogniloom``."""
    src = tmp_path / "hermes-desktop-src"
    src.mkdir(exist_ok=True)
    (src / "package.json").write_text('{"name": "fake", "version": "0.0.0"}', encoding="utf-8")
    (src / "hermes-plugin.json").write_text(
        '{"id": "reqogniloom.reqogniloom", "main": "dist/plugin.js"}', encoding="utf-8"
    )
    (src / "README.md").write_text("# fake\n", encoding="utf-8")
    return src


def _run(tmp_path: Path, *extra: str) -> subprocess.CompletedProcess[str]:
    bin_dir = _fake_bin(tmp_path)
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    run_env = dict(os.environ)
    run_env.update(
        {
            "HOME": str(home),
            "PATH": f"{bin_dir}:/usr/local/bin:/usr/bin:/bin",
            "HERMES_HOME": str(tmp_path / "hermes-home"),
            "HERMES_DESKTOP_PLUGIN_SRC": str(_plugin_source(tmp_path)),
            "FAKE_HERMES_LOG": str(tmp_path / "hermes.log"),
            "FAKE_NPM_LOG": str(tmp_path / "npm.log"),
            "MY_KEY": "reqlo_test_key",
        }
    )
    return subprocess.run(
        [
            "bash",
            str(INSTALL_SH),
            "--client",
            "hermes",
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


def test_install_uses_x_api_key_and_installs_the_desktop_plugin(tmp_path: Path) -> None:
    result = _run(tmp_path)

    assert result.returncode == 0, result.stderr
    log = (tmp_path / "hermes.log").read_text(encoding="utf-8")
    assert "mcp_servers.reqogniloom.headers.X-API-Key" in log
    assert "Authorization" not in log

    installed = tmp_path / "hermes-home" / "desktop-plugins" / "reqogniloom"
    assert (installed / "hermes-plugin.json").is_file()
    assert (installed / "dist" / "plugin.js").is_file()

    npm_log = (tmp_path / "npm.log").read_text(encoding="utf-8")
    assert "ci" in npm_log
    assert "run build" in npm_log


def test_second_run_skips_an_existing_desktop_plugin(tmp_path: Path) -> None:
    assert _run(tmp_path).returncode == 0
    (tmp_path / "npm.log").unlink()

    assert _run(tmp_path).returncode == 0

    assert not (tmp_path / "npm.log").exists(), "an installed plugin must not be rebuilt"


def test_dry_run_previews_without_building(tmp_path: Path) -> None:
    result = _run(tmp_path, "--dry-run")

    assert result.returncode == 0, result.stderr
    assert "[dry-run] npm ci" in result.stdout
    assert "[dry-run] npm run build" in result.stdout
    assert not (tmp_path / "hermes-home" / "desktop-plugins" / "reqogniloom").exists()
    assert not (tmp_path / "npm.log").exists(), "a dry run must not execute npm"
