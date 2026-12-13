"""Offline guard for the workflow naming convention.

Every workflow under ``.github/workflows/`` carries a category-prefixed
display name: ``<Category> - <What>``. The category is a promise about what the
workflow does, so it has to be checkable:

* ``Check``   -- validates and blocks; ships nothing.
* ``Release`` -- tag-driven; ships artifacts automatically.
* ``Publish`` -- manual ``workflow_dispatch``; ships to external stores.
* ``Ops``     -- deploy, promote or monitor a running environment.
* ``Docs``    -- publishes documentation.

Pins five properties:

1. ``INVENTORY`` lists every workflow file with its exact name, and the name
   matches ``^(Check|Release|Publish|Ops|Docs) - \\S``. A new file (or a rename)
   is a reviewable diff here, never a wildcard pass.
2. No name repeats a word (the ``Release - Android Release APK`` mistake: the
   prefix plus the title said "release" twice).
3. A ``Release``-workflow really is tag-driven: it declares a ``tags:`` filter
   under ``on:``. A ``Release - ...`` name on a workflow no tag can ever start
   is a lie about the delivery model. The one dispatch-only file is listed in
   ``RELEASE_TAG_EXCEPTIONS`` with a written reason, and that entry is
   re-validated so it cannot rot into a permanent free pass.
4. A ``Publish``-workflow is ``workflow_dispatch``-only -- an automatic
   ``push`` / ``tags`` / ``schedule`` trigger on a name that promises "manual"
   would ship to an external store without anyone asking for it.
5. The five branch-protection checks still exist verbatim: ``lint``,
   ``frontend-test``, ``Secret Scan (gitleaks 8.30.1)``,
   ``Prompt Regression (promptfoo, echo)``, ``Dependency Audit (npm +
   pip-audit)``. Two are job ids, three are job ``name:`` values. Renaming a
   workflow's top-level ``name:`` is safe; renaming one of these jobs is not,
   so this module is the safety net for that difference.

Mirrors ``scripts/tests/test_android_release_gate.py``: stdlib only, reads the
repo as text, and is wired explicitly into ``agent-templates-test`` in
``.github/workflows/ci.yml``.
"""

from __future__ import annotations

import re
from pathlib import Path

# scripts/tests/<file>.py -> parents[2] is the repository root.
REPO_ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = REPO_ROOT / ".github" / "workflows"

CATEGORIES = ("Check", "Release", "Publish", "Ops", "Docs")

#: Category -> the one-line promise the category makes.
CATEGORY_MEANING = {
    "Check": "validates and blocks; ships nothing",
    "Release": "tag-driven; ships artifacts automatically",
    "Publish": "manual workflow_dispatch; ships to external stores",
    "Ops": "deploy, promote or monitor a running environment",
    "Docs": "publishes documentation",
}

#: The convention's shape: a category, a separator, then the subject.
NAME_PATTERN = re.compile(r"^(Check|Release|Publish|Ops|Docs) - \S")

#: Every workflow file and its exact top-level ``name:``. Adding or renaming a
#: workflow is meant to show up as a diff in this mapping -- that is the whole
#: point of listing it instead of scanning for a pattern only.
INVENTORY = {
    "android-release.yml": "Release - Android APK",
    "android.yml": "Check - Android (non-required)",
    "ci.yml": "Check - CI Pipeline",
    "client-artifacts-check.yml": "Check - Client Artifacts",
    "client-smoke.yml": "Check - Client Smoke (DRAFT)",
    "dependency-audit-extended.yml": "Check - Dependency Audit (Extended)",
    "deploy-staging.yml": "Ops - Deploy & Promote",
    "docker-publish.yml": "Release - Docker Images (GHCR)",
    "pages.yml": "Docs - GitHub Pages",
    "playwright.yml": "Check - Playwright E2E",
    "publish-marketplace.yml": "Publish - Claude Marketplace (DRAFT)",
    "publish-mcp-registry.yml": "Publish - MCP Registry (DRAFT)",
    "publish-npm.yml": "Publish - npm (DRAFT)",
    "release-client-artifacts.yml": "Release - Client Artifacts (DRAFT)",
    "version-drift-check.yml": "Ops - Version Drift Monitor",
}

#: ``Release - ...`` workflows that carry no ``tags:`` trigger, each with the
#: reason. Kept separate from ``INVENTORY`` on purpose: the exception is about
#: the *trigger*, not about skipping the name check. The entry is re-validated
#: below (the file must still be ``Release``-prefixed and trigger-free) so it
#: cannot become a permanent exemption for a workflow that became tag-driven.
RELEASE_TAG_EXCEPTIONS = {
    "release-client-artifacts.yml": (
        "DRAFT, dispatch-only by design: the release tag is a workflow_dispatch "
        "input, the write step is additionally behind the explicit "
        "`enable_publish` input and the `release` environment's "
        "required_reviewers rule. Nothing here may publish on a tag push "
        "before the W-wave activation (docs/clients/STAGE2.md)."
    ),
}

#: The branch-protection checks. The first two are job ids (GitHub uses the id
#: as the check name when a job declares no ``name:``), the other three are job
#: ``name:`` values. All five live in ci.yml.
REQUIRED_CHECKS = {
    "ci.yml": (
        "lint",
        "frontend-test",
        "Secret Scan (gitleaks 8.30.1)",
        "Prompt Regression (promptfoo, echo)",
        "Dependency Audit (npm + pip-audit)",
    ),
}

#: Words that carry no subject and may therefore repeat without saying the same
#: thing twice. Deliberately tiny: every entry weakens rule 2 a little.
_NAME_STOPWORDS = frozenset({"and", "or", "the", "a", "an", "of", "for", "to"})


def _text(filename: str) -> str:
    return (WORKFLOWS / filename).read_text(encoding="utf-8")


def _block(text: str, key: str) -> str | None:
    """Return the body of a top-level ``<key>:`` block, or ``None``.

    The body is every following line until the next column-0 key, so a nested
    ``push:`` inside ``on:`` and a nested ``permissions:`` inside a job are kept
    with their parent instead of being mistaken for top-level keys.
    """
    lines = text.splitlines()
    for index, line in enumerate(lines):
        if line.rstrip() == f"{key}:":
            body: list[str] = []
            for following in lines[index + 1 :]:
                if following and not following[0].isspace() and not following.startswith("#"):
                    break
                body.append(following)
            return "\n".join(body)
    return None


def _top_level_name(text: str) -> str | None:
    """Return the workflow's top-level ``name:`` value (``None`` if absent)."""
    lines = text.splitlines()
    for index, line in enumerate(lines):
        if line.startswith("#") or not line.strip():
            continue
        # The first meaningful line decides: a top-level key starts at column 0.
        match = re.match(r"^name:\s*(?P<value>.*)$", line)
        if not match:
            return None
        value = match.group("value").strip()
        if value.startswith(("'", '"')):
            quote = value[0]
            return value[1:].split(quote, 1)[0]
        return value
    return None


def _on_keys(on_block: str) -> set[str]:
    """Return the trigger names declared directly under ``on:``."""
    keys: set[str] = set()
    for line in on_block.splitlines():
        match = re.match(r"^  ([A-Za-z_][\w-]*):", line)
        if match:
            keys.add(match.group(1))
    return keys


def _jobs(text: str) -> dict[str, str]:
    """Return ``{job id: job block}`` for every job under ``jobs:``."""
    jobs_block = _block(text, "jobs")
    assert jobs_block is not None, "workflow has no top-level `jobs:`"
    starts: list[tuple[int, str]] = []
    lines = jobs_block.splitlines()
    for index, line in enumerate(lines):
        match = re.match(r"^  ([A-Za-z0-9_-]+):\s*$", line)
        if match:
            starts.append((index, match.group(1)))
    jobs: dict[str, str] = {}
    for position, (start, name) in enumerate(starts):
        end = starts[position + 1][0] if position + 1 < len(starts) else len(lines)
        jobs[name] = "\n".join(lines[start:end])
    return jobs


def _job_display_names(text: str) -> set[str]:
    """Return every job ``name:`` value (quoted or bare) of a workflow."""
    names: set[str] = set()
    for job_block in _jobs(text).values():
        match = re.search(r"(?m)^    name:\s*(?P<value>.+)$", job_block)
        if not match:
            continue
        value = match.group("value").strip()
        if value.startswith(("'", '"')):
            quote = value[0]
            value = value[1:].split(quote, 1)[0]
        names.add(value)
    return names


def _duplicated_words(name: str) -> list[str]:
    """Return words that appear more than once in ``name`` (case-insensitive).

    The category counts as a word: ``Release - Android Release APK`` repeats
    "release", which is exactly the mistake this rule exists to catch.
    """
    words = [
        re.sub(r"[^0-9a-z]+", "", token.lower())
        for token in name.split()
    ]
    words = [word for word in words if word and word not in _NAME_STOPWORDS]
    seen: set[str] = set()
    duplicates: list[str] = []
    for word in words:
        if word in seen and word not in duplicates:
            duplicates.append(word)
        seen.add(word)
    return duplicates


# --------------------------------------------------------------------------- #
# Rule 1 -- inventory + shape
# --------------------------------------------------------------------------- #


def test_every_workflow_is_inventoried() -> None:
    """A new workflow file must be added to INVENTORY (no wildcard pass)."""
    on_disk = {path.name for path in WORKFLOWS.glob("*.yml")}
    missing = sorted(on_disk - set(INVENTORY))
    stale = sorted(set(INVENTORY) - on_disk)
    assert not missing, f"workflow files missing from INVENTORY: {missing}"
    assert not stale, f"INVENTORY lists files that no longer exist: {stale}"


def test_names_match_the_category_pattern() -> None:
    """Every workflow name is ``<Category> - <What>`` (ASCII hyphen, one space)."""
    problems: list[str] = []
    for filename, expected in INVENTORY.items():
        actual = _top_level_name(_text(filename))
        if actual != expected:
            problems.append(f"{filename}: name is {actual!r}, INVENTORY says {expected!r}")
            continue
        if not NAME_PATTERN.match(actual):
            problems.append(
                f"{filename}: {actual!r} does not match '{NAME_PATTERN.pattern}'"
            )
    assert not problems, "\n".join(problems)


def test_no_en_dash_in_names() -> None:
    """The separator is an ASCII hyphen; an en/em dash reads as a different name."""
    offenders = [
        f"{filename}: {name!r}"
        for filename, name in INVENTORY.items()
        if any(ord(char) > 127 for char in name)
    ]
    assert not offenders, "non-ASCII characters in workflow names:\n" + "\n".join(offenders)


# --------------------------------------------------------------------------- #
# Rule 2 -- no duplicated word
# --------------------------------------------------------------------------- #


def test_no_name_repeats_a_word() -> None:
    """``Release - Android Release APK`` says "release" twice; that is the bug."""
    offenders = {
        filename: _duplicated_words(name)
        for filename, name in INVENTORY.items()
        if _duplicated_words(name)
    }
    assert not offenders, f"workflow names repeat a word: {offenders}"


# --------------------------------------------------------------------------- #
# Rule 3 -- Release means tag-driven
# --------------------------------------------------------------------------- #


def test_release_workflows_are_tag_driven() -> None:
    """A ``Release``-prefixed workflow must declare a ``tags:`` filter under ``on:``."""
    problems: list[str] = []
    for filename, name in INVENTORY.items():
        if not name.startswith("Release - "):
            continue
        text = _text(filename)
        on_block = _block(text, "on")
        assert on_block is not None, f"{filename} has no top-level `on:`"
        tag_driven = re.search(r"(?m)^\s+tags:", on_block) is not None
        if not tag_driven and filename not in RELEASE_TAG_EXCEPTIONS:
            problems.append(
                f"{filename} ({name!r}) is Release-prefixed but has no `tags:` "
                "trigger under `on:` -- either make it tag-driven or move it to "
                "Check/Publish"
            )
    assert not problems, "\n".join(problems)


def test_release_tag_exceptions_still_apply() -> None:
    """Each documented exception must still describe a Release, dispatch-only file."""
    problems: list[str] = []
    for filename, reason in RELEASE_TAG_EXCEPTIONS.items():
        assert reason.strip(), f"{filename}: exception needs a written reason"
        if filename not in INVENTORY:
            problems.append(f"{filename}: exception for a file outside INVENTORY")
            continue
        if not INVENTORY[filename].startswith("Release - "):
            problems.append(f"{filename}: exception is now a non-Release workflow")
        on_block = _block(_text(filename), "on")
        assert on_block is not None, f"{filename} has no top-level `on:`"
        if re.search(r"(?m)^\s+tags:", on_block):
            problems.append(
                f"{filename}: exception is stale -- the workflow is tag-driven now, "
                "drop it from RELEASE_TAG_EXCEPTIONS"
            )
    assert not problems, "\n".join(problems)


# --------------------------------------------------------------------------- #
# Rule 4 -- Publish means manual
# --------------------------------------------------------------------------- #


def test_publish_workflows_are_dispatch_only() -> None:
    """A ``Publish``-prefixed workflow may only be started by hand."""
    problems: list[str] = []
    for filename, name in INVENTORY.items():
        if not name.startswith("Publish - "):
            continue
        on_block = _block(_text(filename), "on")
        assert on_block is not None, f"{filename} has no top-level `on:`"
        triggers = _on_keys(on_block)
        if triggers != {"workflow_dispatch"}:
            problems.append(
                f"{filename} ({name!r}) promises a manual publish but is "
                f"triggered by {sorted(triggers)}"
            )
    assert not problems, "\n".join(problems)


# --------------------------------------------------------------------------- #
# Rule 5 -- branch-protection safety net
# --------------------------------------------------------------------------- #


def test_required_check_names_are_unchanged() -> None:
    """The five branch-protection checks must still exist verbatim."""
    problems: list[str] = []
    for filename, checks in REQUIRED_CHECKS.items():
        text = _text(filename)
        job_ids = set(_jobs(text))
        declared = _job_display_names(text)
        for check in checks:
            if check in job_ids or check in declared:
                continue
            problems.append(f"{filename}: required check {check!r} is gone")
    assert not problems, (
        "a branch-protection check name changed -- renaming a job breaks the "
        "merge gate:\n" + "\n".join(problems)
    )


def test_every_name_uses_a_known_category() -> None:
    """Guard rail for the taxonomy itself: no category outside ``CATEGORIES``."""
    assert set(CATEGORY_MEANING) == set(CATEGORIES)
    unknown = [
        name for name in INVENTORY.values() if name.split(" - ", 1)[0] not in CATEGORIES
    ]
    assert not unknown, f"workflow names use an unknown category: {unknown}"
