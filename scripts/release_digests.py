#!/usr/bin/env python3
"""Resolve/verify the GHCR manifest digests pinned in deploy/docker-compose.yml.

Run this **after** the release images are published and **before** the release
tag is created (see docs/DEPLOY_RUNBOOK.md):

    python3 scripts/release_digests.py resolve --version 1.9.0-beta.9
    python3 scripts/release_digests.py check   --version 1.9.0-beta.9

``resolve`` rewrites every first-party backend/frontend reference in **every**
``deploy/docker-compose*.yml`` that carries one — preserving the
``${REQOGNILOOM_VERSION:-<default>}`` form (#2137) — updates the active
``REQOGNILOOM_VERSION`` in ``.env.example`` and records the resolved digests in
``deploy/first-party-release.json``. ``check`` verifies that the tag equals
VERSION and (when a registry lookup is possible) that the digest matches the
published manifest. This closes the #2076 regression where a tag announced
beta.8 while the pinned digest still pointed at beta.2, and (#2135) it keeps
the checked-in record in step with the pins so the CI gate
``scripts/image_pin_registry.py`` can see which release the pins claim to be.

The matching cut half lives in ``scripts/bump_version.py``: before the images
exist, it keeps every pin on the recorded published release and sets
``unpublished_version``; this script clears that exemption after the push.
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
COMPOSE = REPO_ROOT / "deploy" / "docker-compose.yml"
VERSION_FILE = REPO_ROOT / "VERSION"
ENV_EXAMPLE = REPO_ROOT / ".env.example"
#: Checked-in record of the release the pins name (#2135), read by
#: ``scripts/image_pin_registry.py`` and the deploy/README tag+digest rule.
RECORD = REPO_ROOT / "deploy" / "first-party-release.json"
FIRST_PARTY = ("backend", "frontend")
#: A first-party reference in either supported form: a literal tag or the
#: deploy-time override ``${REQOGNILOOM_VERSION:-<default>}`` (#2137). The
#: default form must survive ``resolve`` — collapsing it to a literal would
#: silently disable the documented tag override.
_REF = re.compile(
    r"(ghcr\.io/popoboxxo/reqogniloom-(?:backend|frontend))"
    r":(?:\$\{REQOGNILOOM_VERSION:-(?P<default>[^}]+)\}|(?P<literal>[^@\s]+))"
    r"(?P<digest>@sha256:[0-9a-f]{64})?"
)
_ENV_VERSION_RE = re.compile(r"^REQOGNILOOM_VERSION=.*$", re.MULTILINE)


def _tag(match: re.Match[str]) -> str:
    """The effective tag of a reference, from either supported form."""
    return match.group("default") or match.group("literal")


def _digest_of(payload: object) -> str | None:
    """Extract the manifest digest from ``docker manifest inspect --verbose``.

    Shapes ``--verbose`` can return:
    * a single OCI manifest → ``{"Descriptor": {"digest": …}, "Raw": …}``;
    * a manifest list → ``[{"Descriptor": {"digest": …}, …}, …]``.

    A plain (non-verbose) single manifest carries no digest at all, which is
    why the caller always passes ``--verbose``.
    """
    if isinstance(payload, list):
        first = payload[0] if payload else None
        if not isinstance(first, dict):
            return None
        descriptor = first.get("Descriptor")
        if isinstance(descriptor, dict):
            return descriptor.get("digest") if isinstance(descriptor.get("digest"), str) else None
        return first.get("digest") if isinstance(first.get("digest"), str) else None
    if isinstance(payload, dict):
        descriptor = payload.get("Descriptor")
        if isinstance(descriptor, dict):
            return descriptor.get("digest") if isinstance(descriptor.get("digest"), str) else None
        return payload.get("digest") if isinstance(payload.get("digest"), str) else None
    return None


def manifest_digest(image: str) -> str:
    """Return the registry manifest digest for *image* (``sha256:...``).

    Uses ``docker manifest inspect --verbose`` (available anywhere Docker is);
    a release machine is expected to be logged in to GHCR. The verbose form is
    required: a single-arch OCI image has no top-level ``digest`` field, and
    only ``--verbose`` wraps it in a descriptor that names the manifest digest.
    """
    result = subprocess.run(
        ["docker", "manifest", "inspect", "--verbose", image],
        capture_output=True,
        text=True,
        timeout=120,
    )
    if result.returncode != 0:
        raise RuntimeError(
            f"cannot inspect {image}: {result.stderr.strip() or 'docker failed'}"
        )
    try:
        payload = json.loads(result.stdout or "{}")
    except ValueError as exc:
        raise RuntimeError(f"cannot parse `docker manifest inspect {image}`: {exc}") from exc
    digest = _digest_of(payload)
    if not isinstance(digest, str) or not digest.startswith("sha256:"):
        raise RuntimeError(
            f"no manifest digest in `docker manifest inspect --verbose {image}`"
        )
    return digest


def resolve(text: str, version: str, digest_for=manifest_digest) -> str:
    """Rewrite every first-party reference to *version* + its digest.

    A reference written as ``${REQOGNILOOM_VERSION:-<default>}`` keeps that
    form with the new default; a literal tag becomes the new literal tag. Both
    are accepted by ``scripts/image_pin_registry.py`` and the deploy-time
    override is not silently dropped.
    """

    def _replace(match: re.Match[str]) -> str:
        repo = match.group(1)
        digest = digest_for(f"{repo}:{version}")
        if match.group("default") is not None:
            return f"{repo}:${{REQOGNILOOM_VERSION:-{version}}}@{digest}"
        return f"{repo}:{version}@{digest}"

    return _REF.sub(_replace, text)


def update_env_example(text: str, version: str) -> str:
    """Point the active ``REQOGNILOOM_VERSION`` at *version*.

    The variable is part of the pin state (``image_pin_registry.verify_record``
    compares it to the recorded published release), so ``resolve`` must move it
    together with the compose defaults.
    """
    return _ENV_VERSION_RE.sub(f"REQOGNILOOM_VERSION={version}", text)


def compose_targets(root: Path = REPO_ROOT) -> list[Path]:
    """Every shipped Compose file that carries a first-party image pin."""
    return sorted(
        path
        for path in (root / "deploy").glob("docker-compose*.yml")
        if _REF.search(path.read_text(encoding="utf-8"))
    )


def write_record(version: str, digest_for=manifest_digest, path: Path = RECORD) -> None:
    """Record *version* and its manifest digests as the published pin state (#2135).

    Rewrites ``deploy/first-party-release.json``: ``version``/``images`` become
    the release just resolved and ``unpublished_version`` is cleared (the release
    is published by definition — this runs after the push). An existing
    ``_comment`` block is preserved so the file keeps its own explanation.

    Args:
        version: The release the images were just published under.
        digest_for: Registry resolver, injectable for tests.
        path: Record path (tests use a temporary file).
    """
    preserved: dict = {}
    if path.is_file():
        existing = json.loads(path.read_text(encoding="utf-8") or "{}")
        if isinstance(existing, dict) and "_comment" in existing:
            preserved["_comment"] = existing["_comment"]
    payload = {
        **preserved,
        "version": version,
        "unpublished_version": None,
        "images": {
            f"reqogniloom-{name}": digest_for(
                f"ghcr.io/popoboxxo/reqogniloom-{name}:{version}"
            )
            for name in FIRST_PARTY
        },
    }
    path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")


def check(text: str, version: str, digest_for=manifest_digest, *, registry: bool = True) -> list[str]:
    """Return a list of problems; an empty list means the pins are consistent."""
    problems: list[str] = []
    for match in _REF.finditer(text):
        repo, tag, digest = match.group(1), _tag(match), match.group("digest")
        if tag != version:
            problems.append(f"{repo} is tagged {tag!r}, expected {version!r}")
        if digest is None:
            problems.append(f"{repo}:{tag} has no @sha256 digest")
        elif registry:
            try:
                expected = digest_for(f"{repo}:{version}")
            except Exception as exc:  # noqa: BLE001 — reported, not raised
                problems.append(f"{repo}:{version}: cannot verify digest ({exc})")
            else:
                if digest != f"@{expected}":
                    problems.append(
                        f"{repo}:{version} pins {digest}, registry manifest is {expected}"
                    )
    return problems


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("action", choices=("resolve", "check"))
    parser.add_argument("--version", default=VERSION_FILE.read_text().strip())
    parser.add_argument(
        "--file",
        type=Path,
        default=None,
        help="only this file (default: every deploy/docker-compose*.yml with pins)",
    )
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)

    targets = [args.file] if args.file else compose_targets()
    if not targets:
        print("ERROR no first-party image pins found", file=sys.stderr)
        return 1

    def _display(path: Path) -> str:
        try:
            return str(path.relative_to(REPO_ROOT))
        except ValueError:
            return str(path)

    if args.action == "resolve":
        for path in targets:
            text = path.read_text(encoding="utf-8")
            updated = resolve(text, args.version)
            if args.dry_run:
                print(updated)
                continue
            if updated != text:
                path.write_text(updated, encoding="utf-8")
            print(f"updated {_display(path)} for {args.version}")

        if not args.dry_run and ENV_EXAMPLE.is_file():
            env_text = ENV_EXAMPLE.read_text(encoding="utf-8")
            updated_env = update_env_example(env_text, args.version)
            if updated_env != env_text:
                ENV_EXAMPLE.write_text(updated_env, encoding="utf-8")
            print(f"updated {_display(ENV_EXAMPLE)} for {args.version}")
        # #2135: the pins are only half the state — the record of WHICH release
        # they name is what the CI gate reads, so keep the two in one step.
        if not args.dry_run:
            write_record(args.version)
            print(f"updated {_display(RECORD)} for {args.version}")
        return 0

    problems: list[str] = []
    for path in targets:
        problems += [
            f"{_display(path)}: {problem}"
            for problem in check(path.read_text(encoding="utf-8"), args.version)
        ]
    if not args.file and ENV_EXAMPLE.is_file():
        env_match = _ENV_VERSION_RE.search(ENV_EXAMPLE.read_text(encoding="utf-8"))
        if env_match is not None and env_match.group(0) != (
            f"REQOGNILOOM_VERSION={args.version}"
        ):
            problems.append(
                f".env.example: {env_match.group(0)} — expected "
                f"REQOGNILOOM_VERSION={args.version}"
            )
    for problem in problems:
        print(f"ERROR {problem}")
    if problems:
        return 1
    print(f"OK: first-party digests match {args.version}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
