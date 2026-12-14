import subprocess
import sys
import tomllib
from pathlib import Path

import build_codex_package
from build_codex_package import discover_skill_names

BUILD_DIR = Path(__file__).resolve().parent
REPO_ROOT = BUILD_DIR.parent.parent
REPO_VERSION = (REPO_ROOT / "VERSION").read_text(encoding="utf-8").strip()


def test_build_codex_package(tmp_path):
    result = subprocess.run(
        [sys.executable, str(BUILD_DIR / "build_codex_package.py"),
         "--out", str(tmp_path)],
        capture_output=True, text=True, cwd=REPO_ROOT,
    )
    assert result.returncode == 0, result.stderr

    raw = (tmp_path / "config.toml.snippet").read_text(encoding="utf-8")
    # Hand-formatted TOML (stdlib tomllib is read-only), so parse it back.
    snippet = tomllib.loads(raw)
    server = snippet["mcp_servers"]["reqogniloom"]
    assert server["url"] == "https://your-reqogniloom-host/mcp/"
    # Codex's url transport has no custom-header mechanism — auth goes through
    # bearer_token_env_var, which must name an env var, never carry the key.
    assert server["bearer_token_env_var"] == "REQOGNILOOM_API_KEY"
    assert "headers" not in server
    assert "reqlo_" not in server["bearer_token_env_var"]

    # ADR-017: the package carries the repo version. The tarball's FILENAME
    # already names it (release-client-artifacts.yml), but the content did not,
    # so an extracted package could not be told apart from another release.
    assert raw.splitlines()[0] == (
        f"# ReqogniLoom client package {REPO_VERSION} (from the repo VERSION file)."
    ), "the config snippet must carry the repo VERSION as its first line"

    for skill_name in ["vmodell-decomposition", "test-lifecycle", "risk-derivation",
                        "ccb-approval-and-baseline", "traceability-audit",
                        "interview-management"]:
        assert (tmp_path / "skills" / skill_name / "SKILL.md").exists()


def test_version_is_read_from_the_version_file_not_hardcoded(tmp_path, monkeypatch):
    """Point the builder at a different VERSION file; the output must follow.

    This is the proof that the marker is derived rather than baked in: a
    hardcoded string (or a stale copy of the real version) leaves the sentinel
    absent and this test red.
    """
    sentinel = "9.9.9-codex-sentinel"
    version_file = tmp_path / "VERSION"
    version_file.write_text(sentinel + "\n", encoding="utf-8")
    monkeypatch.setattr(build_codex_package, "VERSION_FILE", version_file)

    out = tmp_path / "out"
    build_codex_package.build(out, skills_src=REPO_ROOT / "dist" / "agent-skills")

    first_line = (out / "config.toml.snippet").read_text(encoding="utf-8").splitlines()[0]
    assert sentinel in first_line, (
        "the builder ignored its VERSION file; the version marker is not derived"
    )
    assert REPO_VERSION not in first_line, (
        "the builder still emitted the real repo version next to the overridden "
        "VERSION file"
    )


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

