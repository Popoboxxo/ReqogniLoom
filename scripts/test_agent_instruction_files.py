"""Guard against unreviewed agent-instruction files reaching the index (#2172).

Background: the working tree carried untracked files that agent harnesses
auto-load as instructions — ``.github/copilot-instructions.md`` (written by
Repowise on every run), ``backend/AGENTS.md`` / ``backend/CLAUDE.md`` (empty,
root-owned container artifacts) and a stray ``backend/scripts/clients/`` copy.
They showed up as ``??`` in ``git status`` but ``.gitignore`` did not cover
them, so a single ``git add -A`` would have turned an unreviewed local file into
a reviewed-looking instruction source (the channel itself carries no review
trail).

The fix is the ignore rule plus this pin: the generated/stray paths must stay
ignored *and* untracked. The tracked instruction sources — the root
``AGENTS.md`` and the agent-meta managed blocks — must remain unaffected.

``git check-ignore -q`` exits 0 when ignored and 1 when it is not;
``git ls-files --error-unmatch`` exits 0 only when the path is tracked. Both are
asserted, so a rule that over- or under-matches fails loudly. A bare
``scripts/test_*.py`` runs in no CI job by default (RB-D18), so this file is
wired into ``agent-templates-test`` in the same PR.

Stdlib only; runs from the repo root.
"""
from __future__ import annotations

import subprocess
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]

# Generated or environment artifacts that must never be committed.
UNREVIEWED_INSTRUCTION_PATHS = [
    ".github/copilot-instructions.md",
    "backend/AGENTS.md",
    "backend/CLAUDE.md",
    "backend/scripts/clients/",
    "backend/scripts/clients/install.sh",
]

# The repository's real instruction sources; ignoring these would be a bug.
TRACKED_INSTRUCTION_PATHS = [
    "AGENTS.md",
    "CLAUDE.md",
]


def _git(*args: str) -> int:
    """Return a git command's exit code, run from the repository root."""
    return subprocess.run(
        ["git", *args],
        cwd=REPO_ROOT,
        check=False,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    ).returncode


def _is_ignored(path: str) -> bool:
    return _git("check-ignore", "-q", path) == 0


def _is_tracked(path: str) -> bool:
    return _git("ls-files", "--error-unmatch", "--", path) == 0


def test_unreviewed_instruction_paths_are_ignored() -> None:
    for path in UNREVIEWED_INSTRUCTION_PATHS:
        assert _is_ignored(path), f"{path} must be ignored (Issue #2172)"


def test_unreviewed_instruction_paths_are_not_tracked() -> None:
    for path in UNREVIEWED_INSTRUCTION_PATHS:
        assert not _is_tracked(path), f"{path} must not be tracked (Issue #2172)"


def test_tracked_instruction_sources_are_not_ignored() -> None:
    for path in TRACKED_INSTRUCTION_PATHS:
        if (REPO_ROOT / path).exists():
            assert not _is_ignored(path), (
                f"{path} is a reviewed instruction source and must not be ignored"
            )
