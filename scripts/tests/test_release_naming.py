"""Offline guard for the release naming convention (issue #2571).

The convention is declared in ``.meta-config/project.yaml`` under
``conventions.release.github_release`` and documented in ``AGENTS.md``:

* the GitHub release title equals the tag exactly (``{tag}``),
* ``alpha`` / ``beta`` / ``rc`` tags are published as pre-releases.

The agent-meta hook path already honours it. The workflows historically did
not: ``android-release.yml`` created a release titled ``ReqogniLoom ${TAG}``
without ``--prerelease``, and ``release-client-artifacts.yml`` used
``Client artifacts ${TAG}`` and only uploaded into an existing release without
reconciling its metadata. A beta therefore stayed marked "Latest" on GitHub
because it was never flagged as a pre-release.

Pins four properties so the gap cannot silently return:

1. Every ``gh release create`` derives its title from the tag (``"$TAG"``) --
   never a decorated literal.
2. Every ``gh release create`` sets the pre-release flag from the same suffix
   switch, in both directions (``--prerelease`` for alpha/beta/rc,
   ``--prerelease=false`` otherwise), so a re-run also corrects a wrong flag.
3. Every workflow that uploads into an existing release reconciles the
   metadata first (``gh release edit ... --title ...``), instead of uploading
   next to a wrong title/flag.
4. No workflow outside this module's inventory may call ``gh release create``:
   a new release path is a reviewable diff here, never a wildcard pass.

Mirrors ``scripts/tests/test_android_release_gate.py``: stdlib only, reads the
repository as text, and is wired explicitly into ``agent-templates-test`` in
``.github/workflows/ci.yml``.
"""

from __future__ import annotations

import re
from pathlib import Path

# scripts/tests/<file>.py -> parents[2] is the repository root.
REPO_ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = REPO_ROOT / ".github" / "workflows"

#: The workflows allowed to create a GitHub release, plus the suffix switch
#: each one has to carry. A workflow that starts creating releases has to be
#: added here (reviewable diff) instead of being silently uncovered.
RELEASE_CREATING_WORKFLOWS = ("android-release.yml", "release-client-artifacts.yml")

#: The convention's pre-release suffixes (conventions.release.github_release).
PRE_RELEASE_SUFFIXES = ("alpha", "beta", "rc")


def _logical_lines(text: str) -> list[str]:
    """Join backslash continuations so one shell command is one string."""
    logical: list[str] = []
    current: list[str] = []
    for line in text.splitlines():
        current.append(line)
        if line.rstrip().endswith("\\"):
            continue
        logical.append("\n".join(current))
        current = []
    if current:
        logical.append("\n".join(current))
    return logical


def _release_create_commands(text: str) -> list[str]:
    return [line for line in _logical_lines(text) if "gh release create" in line]


def _title_value(command: str) -> str:
    match = re.search(r"--title\s+(?P<value>\"[^\"]*\"|'[^']*'|\S+)", command)
    assert match, f"`gh release create` without --title:\n{command}"
    return match.group("value")


def _workflows_creating_releases() -> list[str]:
    return sorted(
        path.name
        for path in WORKFLOWS.glob("*.yml")
        if _release_create_commands(path.read_text(encoding="utf-8"))
    )


def test_every_release_creating_workflow_is_in_the_inventory() -> None:
    discovered = _workflows_creating_releases()
    unknown = [name for name in discovered if name not in RELEASE_CREATING_WORKFLOWS]
    assert not unknown, (
        f"{unknown} create a GitHub release but are not in RELEASE_CREATING_WORKFLOWS; "
        "add them here so the naming convention stays enforced"
    )


def test_release_titles_equal_the_tag() -> None:
    for name in RELEASE_CREATING_WORKFLOWS:
        text = (WORKFLOWS / name).read_text(encoding="utf-8")
        commands = _release_create_commands(text)
        assert commands, f"{name} has no `gh release create` command"
        for command in commands:
            title = _title_value(command)
            assert title in ('"$TAG"', '"${TAG}"'), (
                f"{name} decorates the release title ({title}); the convention "
                "requires title == tag"
            )


def test_release_create_marks_pre_releases_from_the_tag() -> None:
    for name in RELEASE_CREATING_WORKFLOWS:
        text = (WORKFLOWS / name).read_text(encoding="utf-8")
        for suffix in PRE_RELEASE_SUFFIXES:
            assert re.search(rf"\*-{suffix}\*", text), (
                f"{name} does not derive the pre-release flag from a {suffix!r} "
                "tag suffix"
            )
        assert "--prerelease" in text, f"{name} never sets --prerelease"
        assert "--prerelease=false" in text, (
            f"{name} cannot correct a wrongly flagged pre-release: the non-pre "
            "branch has to pass --prerelease=false explicitly"
        )
        for command in _release_create_commands(text):
            assert '"${PRE_RELEASE[@]}"' in command, (
                f"{name} creates a release without the derived pre-release flag:\n{command}"
            )


def test_existing_releases_are_reconciled_not_left_with_wrong_metadata() -> None:
    for name in RELEASE_CREATING_WORKFLOWS:
        text = (WORKFLOWS / name).read_text(encoding="utf-8")
        assert re.search(
            r"gh release edit\s+\"\$TAG\"\s+--title\s+\"\$TAG\"", text
        ), (
            f"{name} uploads into an existing release without reconciling its "
            "title/pre-release flag first"
        )
