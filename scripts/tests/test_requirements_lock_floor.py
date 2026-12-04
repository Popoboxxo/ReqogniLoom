"""DEPENDENCIES-01: the checked-in lock must not lag ``requirements.txt``.

``backend/requirements.lock`` is not installed by anything; it exists so a CVE
advisory can be checked against the *transitive closure* without a build. That
only works if its pins describe the same set the Dockerfile resolves. The audit
found six stale pins (including the exact ``pyotp`` security pin) and no guard
at all, so the honest options were "guard it" or "delete it" — the guard is
cheaper than rediscovering the drift.

This test is deliberately stdlib + ``packaging`` only and reads the repo as
data. It also pins the lock header's base-image digest to the Dockerfile's
``FROM``, because the old header named a different ``python:3.15-slim`` digest
than the image that is actually built.
"""
from __future__ import annotations

import re
from pathlib import Path

from packaging.specifiers import SpecifierSet
from packaging.version import InvalidVersion, Version

REPO_ROOT = Path(__file__).resolve().parents[2]
REQUIREMENTS = REPO_ROOT / "backend" / "requirements.txt"
LOCK = REPO_ROOT / "backend" / "requirements.lock"
DOCKERFILE = REPO_ROOT / "backend" / "Dockerfile"

_NAME_RE = re.compile(r"^([A-Za-z0-9_.-]+)(?:\[[^\]]*\])?\s*(.*)$")
_LOCK_RE = re.compile(r"^([A-Za-z0-9_.-]+)==([^\s;]+)")
_DIGEST_RE = re.compile(r"python:3\.15-slim@sha256:([0-9a-f]{64})")


def _normalise(name: str) -> str:
    return name.lower().replace("_", "-")


def _lock_versions() -> dict[str, Version]:
    versions: dict[str, Version] = {}
    for line in LOCK.read_text(encoding="utf-8").splitlines():
        match = _LOCK_RE.match(line.strip())
        if not match:
            continue
        versions[_normalise(match.group(1))] = Version(match.group(2))
    assert versions, "requirements.lock is empty or unreadable"
    return versions


def _requirements() -> dict[str, SpecifierSet]:
    specs: dict[str, SpecifierSet] = {}
    for raw in REQUIREMENTS.read_text(encoding="utf-8").splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line or line.startswith("-") or "@" in line:
            # `-r ...`, options, and VCS/URL requirements are not pins.
            continue
        line = line.split(";", 1)[0].strip()
        match = _NAME_RE.match(line)
        if not match:
            continue
        name, constraint = _normalise(match.group(1)), match.group(2).strip()
        if not constraint:
            continue
        specs.setdefault(name, SpecifierSet())
        specs[name] &= SpecifierSet(constraint)
    return specs


def test_every_requirement_is_resolved_in_the_lock() -> None:
    lock = _lock_versions()
    requirements = _requirements()
    missing = sorted(name for name in requirements if name not in lock)
    assert not missing, (
        "requirements.txt lists packages the lock does not resolve: "
        f"{missing} — regenerate the lock (see its header)"
    )


def test_lock_versions_satisfy_every_requirement_constraint() -> None:
    lock = _lock_versions()
    violations: list[str] = []
    for name, specifier in sorted(_requirements().items()):
        version = lock.get(name)
        if version is None:
            continue
        if not specifier.contains(version, prereleases=True):
            violations.append(f"{name}: requirements {specifier}, lock {version}")
    assert not violations, (
        "requirements.lock is stale for: " + "; ".join(violations) +
        " — regenerate it in the pinned python:3.15-slim image (see the lock header)"
    )


def test_lock_header_names_the_dockerfile_base_image() -> None:
    dockerfile_digests = _DIGEST_RE.findall(DOCKERFILE.read_text(encoding="utf-8"))
    header_digests = _DIGEST_RE.findall(
        "\n".join(LOCK.read_text(encoding="utf-8").splitlines()[:20])
    )
    assert dockerfile_digests, "backend/Dockerfile has no pinned python:3.15-slim FROM"
    assert header_digests, "requirements.lock header has no base-image digest"
    assert header_digests[0] == dockerfile_digests[0], (
        "requirements.lock header names a different base image than Dockerfile: "
        f"{header_digests[0]} != {dockerfile_digests[0]}"
    )


def test_lock_contains_no_unparseable_pin_lines() -> None:
    """A pin line must be ``name==version``; anything else is silent drift."""
    bad: list[str] = []
    for line in LOCK.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "@" in stripped:
            # A VCS/URL requirement (e.g. the temporary django-celery-beat git
            # pin) has no `name==version` form; it is resolved by pip directly.
            continue
        if not _LOCK_RE.match(stripped):
            bad.append(stripped)
    assert not bad, f"unparseable lock lines: {bad[:5]}"
