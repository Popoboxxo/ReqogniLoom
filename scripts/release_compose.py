#!/usr/bin/env python3
"""Derive and verify the release tag of every first-party image (#2208).

WHY THIS EXISTS
---------------
The shipped Compose files reference the first-party images as

    ghcr.io/popoboxxo/reqogniloom-<name>:${REQOGNILOOM_VERSION:-<default>}@sha256:<digest>

Docker resolves such a reference **by digest**, but the ``<default>`` tag is
what ``docker compose config`` and ``docker ps`` show and what an operator reads
as "the release this manifest deploys". Before this module the release cut
rewrote only some carriers, so ``v1.9.0-beta.10`` shipped a Compose file whose
default tag still said ``1.9.0-beta.8`` (#2208): the tag announced one release
while the bytes came from another.

This module is the single place that

* **derives** the tag of every first-party image from a release version
  (:func:`render_release_compose`) — the generator the release process uses to
  turn a version (``VERSION`` / git tag) into a manifest; and
* **verifies** that the checked-in default already equals that version
  (:func:`verify`) — the guard that fails when a tag would ship a stale literal.

The two live together so a generator run and a guard run can never disagree
about what "the release tag" means. Digests are deliberately *not* part of this
module's contract: they are resolved from the registry by
``scripts/release_digests.py`` and checked by ``scripts/image_pin_registry.py``.
This module only owns the human-readable tag.

Usage::

    # Guard (CI): every first-party default tag must equal VERSION.
    python3 scripts/release_compose.py check

    # Generate the release manifest for a (fake) tag on stdout.
    python3 scripts/release_compose.py render --version 9.9.9-fake

    # Check one file, or a specific version (the git tag).
    python3 scripts/release_compose.py check --file deploy/docker-compose.yml
    python3 scripts/release_compose.py check --version "$(cat VERSION)"

Exit codes: 0 = consistent, 1 = stale tag / no reference / unreadable input,
2 = bad arguments.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
VERSION_FILE = REPO_ROOT / "VERSION"
DEPLOY_DIR = REPO_ROOT / "deploy"
#: Checked-in record of the release the pins name (#2135). Its
#: ``unpublished_version`` declares the sanctioned cut window in which ``VERSION``
#: is already bumped but the images (and therefore the pins) are still on the
#: last published release.
RECORD = DEPLOY_DIR / "first-party-release.json"

#: One first-party reference: repo, the tag (literal or the
#: ``${REQOGNILOOM_VERSION:-…}`` default) and the optional digest. Mirrors the
#: forms accepted by ``scripts/image_pin_registry.py`` and
#: ``scripts/release_digests.py``.
_REF = re.compile(
    r"(?P<repo>ghcr\.io/popoboxxo/(?P<name>reqogniloom-(?:backend|frontend)))"
    r":(?:\$\{REQOGNILOOM_VERSION:-(?P<default>[^}]+)\}|(?P<literal>[^@\s]+))"
    r"(?P<digest>@sha256:[0-9a-f]{64})?"
)

#: A release version as written in VERSION or a ``vX.Y.Z`` git tag.
_VERSION_RE = re.compile(
    r"^\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?(?:\+[0-9A-Za-z.-]+)?$"
)


def normalize_version(value: str) -> str:
    """Return the bare release version behind *value* (``v1.2.3`` -> ``1.2.3``).

    The git tag is ``v<VERSION>`` while ``VERSION`` itself carries no ``v``.
    Normalising here means callers can pass either the tag (``github.ref_name``)
    or the file value without a second strip at every call site.
    """
    version = value.strip()
    if version[:1] in {"v", "V"}:
        version = version[1:]
    if not _VERSION_RE.match(version):
        raise ValueError(f"{value!r} is not a release version (e.g. 1.9.0-beta.10)")
    return version


def iter_references(text: str) -> list[re.Match[str]]:
    """Return every first-party image reference match in *text*."""
    return list(_REF.finditer(text))


def references(text: str) -> list[tuple[str, str, str | None]]:
    """Return ``(name, tag, digest)`` for every first-party reference in *text*."""
    return [
        (
            match.group("name"),
            match.group("default") or match.group("literal"),
            match.group("digest"),
        )
        for match in iter_references(text)
    ]


def _digest_suffix(digest: str | None) -> str:
    """Return ``@sha256:…`` for a bare digest or a digest that already has ``@``."""
    if not digest:
        return ""
    return digest if digest.startswith("@") else f"@{digest}"


def render_release_compose(
    text: str,
    version: str,
    *,
    digest_for=None,
) -> str:
    """Rewrite every first-party image tag to *version*.

    The generator the release process uses: given the checked-in manifest and a
    release version, it returns the manifest whose first-party tags all name
    that release. The ``${REQOGNILOOM_VERSION:-…}`` form is preserved so the
    documented deploy-time override keeps working (#2137).

    Args:
        text: Compose file content.
        version: Release version or ``v``-prefixed git tag.
        digest_for: Optional ``repo:tag -> sha256:…`` resolver. When given the
            digest is re-pinned too (release cut); when omitted it is preserved
            (tag-only derivation, e.g. the guard's fake-tag test).

    Returns:
        The rewritten content. References without a first-party repo are left
        untouched, as is everything outside a reference.
    """
    release = normalize_version(version)

    def _replace(match: re.Match[str]) -> str:
        repo = match.group("repo")
        digest = match.group("digest")
        if digest_for is not None:
            digest = _digest_suffix(digest_for(f"{repo}:{release}"))
        tag = (
            f"${{REQOGNILOOM_VERSION:-{release}}}"
            if match.group("default") is not None
            else release
        )
        return f"{repo}:{tag}{digest or ''}"

    return _REF.sub(_replace, text)


def verify(text: str, version: str) -> list[str]:
    """Return the tag problems of *text*; an empty list means consistent.

    A file with no first-party reference is a problem, not a vacuous pass: the
    guard must fail when the shape it reads disappears.
    """
    release = normalize_version(version)
    matches = iter_references(text)
    if not matches:
        return ["no first-party image reference found"]
    problems: list[str] = []
    for match in matches:
        tag = match.group("default") or match.group("literal")
        if tag != release:
            problems.append(
                f"{match.group('repo')} is tagged {tag!r}, expected {release!r}"
            )
    return problems


def expected_version(
    version_file: Path = VERSION_FILE, record_file: Path = RECORD
) -> str:
    """Return the release the checked-in pins must name.

    Outside a release cut that is ``VERSION``. During the sanctioned cut window
    (``deploy/first-party-release.json`` sets ``unpublished_version`` to the new
    ``VERSION``) the images do not exist yet, so the pins legitimately still
    name the last published release. A *tag* is always checked against the tag
    version directly (``--version``), which is what makes a stale release tag
    fail (#2208).
    """
    version = normalize_version(version_file.read_text(encoding="utf-8"))
    if not record_file.is_file():
        return version
    try:
        record = json.loads(record_file.read_text(encoding="utf-8") or "{}")
    except ValueError:
        return version
    if isinstance(record, dict) and record.get("unpublished_version") == version:
        published = record.get("version")
        if isinstance(published, str) and published:
            return normalize_version(published)
    return version


def compose_files(root: Path = DEPLOY_DIR) -> list[Path]:
    """Return the shipped Compose files that carry a first-party reference."""
    return sorted(
        path
        for path in root.glob("docker-compose*.yml")
        if _REF.search(path.read_text(encoding="utf-8"))
    )


def _display(path: Path) -> str:
    try:
        return str(path.relative_to(REPO_ROOT))
    except ValueError:
        return str(path)


def check_files(paths: list[Path], version: str) -> list[str]:
    """Return every problem of *paths* against *version* (``path: …`` prefixed)."""
    problems: list[str] = []
    for path in paths:
        text = path.read_text(encoding="utf-8")
        problems += [
            f"{_display(path)}: {problem}" for problem in verify(text, version)
        ]
    return problems


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("action", choices=("check", "render"))
    parser.add_argument(
        "--version",
        default=None,
        help=(
            "release version or git tag to check against (default: VERSION, or "
            "the published release during a declared cut window)"
        ),
    )
    parser.add_argument(
        "--file",
        type=Path,
        default=None,
        help="only this file (default: every deploy/docker-compose*.yml with pins)",
    )
    args = parser.parse_args(argv)

    try:
        version = (
            normalize_version(args.version)
            if args.version is not None
            else expected_version()
        )
    except (OSError, ValueError) as exc:
        print(f"ERROR {exc}", file=sys.stderr)
        return 2

    targets = [args.file] if args.file else compose_files()
    if not targets:
        print("ERROR no first-party image pins found", file=sys.stderr)
        return 1

    if args.action == "render":
        for path in targets:
            if args.file is None and len(targets) > 1:
                print(f"# {_display(path)}")
            print(render_release_compose(path.read_text(encoding="utf-8"), version))
        return 0

    problems = check_files(targets, version)
    for problem in problems:
        print(f"ERROR {problem}")
    if problems:
        print(
            f"{len(problems)} first-party image tag(s) do not name {version!r}. A "
            "tag must not ship a Compose manifest for an older release (#2208): "
            "reconcile the pins with deploy/first-party-release.json, then run "
            "`scripts/release_digests.py resolve --version <tag>` and commit "
            "before creating the tag.",
            file=sys.stderr,
        )
        return 1
    print(f"OK: every first-party image tag names {version}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
