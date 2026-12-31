"""Guard against dark script tests (issue #2670, F6).

A ``scripts/test_*.py`` or ``scripts/{tests,clients}/test_*.py`` file that no
GitHub Actions workflow executes is invisible to CI: it can rot for months
while every check stays green. Instead of maintaining a hand-written list in
this guard, the tracked files are derived from ``git ls-files`` and diffed
against the workflow definitions, so a new test file fails here until it is
wired into a job.
"""
from __future__ import annotations

import subprocess
from pathlib import Path

# scripts/tests/<file>.py -> parents[2] is the repository root.
REPO_ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS_DIR = REPO_ROOT / ".github" / "workflows"
# Patterns track what the F6 audit used: scripts/test_*.py is matched by the
# recursive scripts pattern in git's pathspec semantics, scripts/tests is
# listed explicitly for clarity.
TEST_PATTERNS = ("scripts/**/test_*.py", "scripts/tests/test_*.py")


def _tracked_test_files() -> list[str]:
    result = subprocess.run(
        ["git", "ls-files", *TEST_PATTERNS],
        cwd=REPO_ROOT,
        check=True,
        capture_output=True,
        text=True,
    )
    return sorted({line.strip() for line in result.stdout.splitlines() if line.strip()})


def _workflow_text() -> str:
    workflows = sorted(WORKFLOWS_DIR.glob("*.yml")) + sorted(WORKFLOWS_DIR.glob("*.yaml"))
    assert workflows, f"no workflow files found in {WORKFLOWS_DIR}"
    return "\n".join(path.read_text(encoding="utf-8") for path in workflows)


def test_every_tracked_script_test_is_referenced_by_a_workflow() -> None:
    files = _tracked_test_files()
    assert files, "git ls-files returned no script test files"
    text = _workflow_text()
    dark = [path for path in files if path not in text]
    assert not dark, (
        "script test files are not wired into any GitHub Actions workflow: "
        f"{dark}. Add them to a job or remove the dead test."
    )
