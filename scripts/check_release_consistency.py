#!/usr/bin/env python3
"""Release consistency guard for version/digest mismatches (#2707).

WHY THIS EXISTS
---------------
Release ``v1.9.0-beta.16`` shipped a ``deploy/docker-compose.yml`` that pinned a
digest whose image labels and ``/api/v1/version/`` reported ``1.9.0-beta.15``.
The default ``${REQOGNILOOM_VERSION:-...}`` tag also still named ``.15``. The
stack therefore announced one release while running another (#2707).

This guard makes that class of mismatch fail before publish/promote:

* **Static (no network, default):** the checked-in release carriers agree:
  ``VERSION`` == compose default ``${REQOGNILOOM_VERSION:-<default>}`` for every
  first-party image == ``deploy/first-party-release.json`` version ==
  ``.env.example`` ``REQOGNILOOM_VERSION``, and the record's digests match the
  compose pins. (During a declared release-cut window the pins/record name the
  published release while ``VERSION`` is the unreleased bump — the same rule
  ``scripts/release_compose.py`` already owns; pass ``--version`` to check a tag
  literally.)

* **Registry (``--check-registry``):** the OCI image config label
  ``org.opencontainers.image.version`` of the pinned digest equals the expected
  release version. This is the #2707 check: a digest can exist and even match a
  manifest while its image metadata reports the wrong version.

* **Deployed (``--deployed-url``):** the running ``/api/v1/version/`` reports
  ``app_version`` == expected release version (post-deploy verification).

Unit tests cover the logic without network; CI/release jobs perform the live
checks.
"""
from __future__ import annotations

import argparse
import base64
import json
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Callable, Mapping, Sequence

REPO_ROOT = Path(__file__).resolve().parents[1]
DEPLOY_DIR = REPO_ROOT / "deploy"
VERSION_FILE = REPO_ROOT / "VERSION"
ENV_EXAMPLE = REPO_ROOT / ".env.example"
RECORD_FILE = DEPLOY_DIR / "first-party-release.json"

# Reuse the existing release-compose logic (single source for tag/pin parsing and
# the declared cut-window rule) so this guard cannot disagree with it.
_SCRIPTS_DIR = Path(__file__).resolve().parent
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))
from release_compose import (  # type: ignore  # noqa: E402
    check_files as compose_check_files,
    compose_files as first_party_compose_files,
    expected_version as compose_expected_version,
    iter_references,
    normalize_version,
    tag_expectation,
)

_PIN_RE = re.compile(
    r"^(?P<repo>ghcr\.io/popoboxxo/(?P<name>reqogniloom-(?:backend|frontend)))"
    r":(?:\$\{REQOGNILOOM_VERSION:-(?P<default>[^}]+)\}|(?P<literal>[^@\s]+))"
    r"@(?P<digest>sha256:[0-9a-f]{64})$"
)
_IMAGE_LINE_RE = re.compile(r"^\s*(?:-\s*)?image:\s*(?P<value>.+?)\s*$")
_ENV_VERSION_RE = re.compile(r"^REQOGNILOOM_VERSION=(?P<version>\S+)\s*$", re.MULTILINE)
_VERSION_LABEL = "org.opencontainers.image.version"


def _display(path: Path) -> str:
    try:
        return str(path.relative_to(REPO_ROOT))
    except ValueError:
        return str(path)


def load_record(path: Path = RECORD_FILE) -> dict:
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError(f"{_display(path)}: expected a JSON object")
    return payload


def read_env_example_version(path: Path = ENV_EXAMPLE) -> str | None:
    match = _ENV_VERSION_RE.search(path.read_text(encoding="utf-8"))
    return match.group("version") if match else None


def collect_first_party_pins(paths: Sequence[Path]) -> list[dict[str, str]]:
    """Return parsed first-party pins from compose files."""
    pins: list[dict[str, str]] = []
    for path in paths:
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
            match = _IMAGE_LINE_RE.match(line)
            if not match:
                continue
            value = match.group("value").split(" #", 1)[0].strip().strip("'\"")
            if "ghcr.io/popoboxxo/" not in value:
                continue
            pin = _PIN_RE.match(value)
            if not pin:
                raise ValueError(
                    f"{_display(path)}:{number}: first-party image {value!r} is not a pinned "
                    "repo:${REQOGNILOOM_VERSION:-<tag>}@sha256:<64 hex> reference"
                )
            pins.append(
                {
                    "path": _display(path),
                    "line": str(number),
                    "name": pin.group("name"),
                    "repo": pin.group("repo"),
                    "tag": pin.group("default") or pin.group("literal"),
                    "digest": pin.group("digest"),
                    "image": f"{pin.group('repo')}@{pin.group('digest')}",
                }
            )
    return pins


def check_static(version: str, *, record_path: Path | None = None,
                 version_file: Path | None = None,
                 env_example_path: Path | None = None,
                 deploy_dir: Path | None = None,
                 note: str = "") -> list[str]:
    """Static consistency checks (no network)."""
    record_path = RECORD_FILE if record_path is None else record_path
    version_file = VERSION_FILE if version_file is None else version_file
    env_example_path = ENV_EXAMPLE if env_example_path is None else env_example_path
    deploy_dir = DEPLOY_DIR if deploy_dir is None else deploy_dir
    problems: list[str] = []
    try:
        release = normalize_version(version)
    except ValueError as exc:
        return [str(exc)]

    files = sorted(
        path for path in deploy_dir.glob("docker-compose*.yml")
        if iter_references(path.read_text(encoding="utf-8"))
    )
    if not files:
        return ["no deploy/docker-compose*.yml with first-party image pins found"]
    problems.extend(compose_check_files(files, release, note=note))

    pins = collect_first_party_pins(files)
    if not pins:
        problems.append("no first-party image pins found")

    # Record must agree with the expected release and with the pinned digests.
    try:
        record = load_record(record_path)
    except Exception as exc:  # noqa: BLE001
        problems.append(f"{_display(record_path)}: cannot read record ({exc})")
        record = None
    if isinstance(record, dict):
        record_version = record.get("version")
        if record_version != release:
            problems.append(
                f"{_display(record_path)}: version is {record_version!r}, expected {release!r}"
            )
        images = record.get("images")
        if isinstance(images, dict):
            by_name: dict[str, dict[str, str]] = {}
            for pin in pins:
                seen = by_name.get(pin["name"])
                if seen and (seen["tag"], seen["digest"]) != (pin["tag"], pin["digest"]):
                    problems.append(
                        f"{pin['path']}:{pin['line']}: {pin['name']} disagrees with "
                        f"{seen['path']}:{seen['line']} ({pin['tag']}@{pin['digest']} vs "
                        f"{seen['tag']}@{seen['digest']})"
                    )
                by_name.setdefault(pin["name"], pin)
            for name, pin in sorted(by_name.items()):
                recorded = images.get(name)
                if recorded != pin["digest"]:
                    problems.append(
                        f"{_display(record_path)}: images.{name} is {recorded!r}, "
                        f"but compose pins {pin['digest']!r}"
                    )
        else:
            problems.append(f"{_display(record_path)}: `images` must be an object")

    env_version = read_env_example_version(env_example_path)
    if env_version != release:
        problems.append(
            f"{_display(env_example_path)}: REQOGNILOOM_VERSION={env_version!r}, expected {release!r}"
        )

    # The VERSION file itself is the app_version source for local/dev builds.
    version_file_value = version_file.read_text(encoding="utf-8").strip()
    if version_file == VERSION_FILE:
        # The actual repo VERSION file must parse as a release version.
        try:
            normalize_version(version_file_value)
        except ValueError as exc:
            problems.append(f"{_display(version_file)}: {exc}")
    return problems


def _fetch_json(request: urllib.request.Request, timeout: float, opener: Callable[..., object]) -> object:
    with opener(request, timeout=timeout) as response:  # type: ignore[arg-type]
        return json.loads(response.read().decode("utf-8") or "{}")


def _request_token(repo_path: str, token: str | None, timeout: float, opener: Callable[..., object]) -> str:
    query = urllib.parse.urlencode({"scope": f"repository:{repo_path}:pull", "service": "ghcr.io"})
    request = urllib.request.Request(f"https://ghcr.io/token?{query}")
    if token:
        creds = base64.b64encode(f"x-access-token:{token}".encode("utf-8")).decode("ascii")
        request.add_header("Authorization", f"Basic {creds}")
    payload = _fetch_json(request, timeout, opener)
    tok = payload.get("token") if isinstance(payload, dict) else None
    if not isinstance(tok, str) or not tok:
        raise RuntimeError("pull token response carried no token")
    return tok


def ghcr_config_labels(image_ref: str, *, timeout: float = 30.0,
                       token: str | None = None,
                       opener: Callable[..., object] | None = None) -> dict[str, str]:
    """Return OCI config labels for a GHCR image ref (repo:tag or repo@digest)."""
    import os
    opener = opener or urllib.request.urlopen
    token = token or os.environ.get("GHCR_TOKEN") or os.environ.get("GITHUB_TOKEN")
    if "://" in image_ref:
        raise ValueError(f"expected repo ref, got {image_ref!r}")
    if "@sha256:" in image_ref:
        repository, ref = image_ref.split("@", 1)
    else:
        repository, _, ref = image_ref.rpartition(":")
        if not repository:
            raise ValueError(f"expected repo:tag or repo@digest, got {image_ref!r}")
    repo_path = repository.split("ghcr.io/", 1)[-1]
    try:
        pull_token = _request_token(repo_path, token, timeout, opener)
    except Exception:
        if not token:
            raise
        pull_token = _request_token(repo_path, None, timeout, opener)

    accept = ", ".join((
        "application/vnd.oci.image.index.v1+json",
        "application/vnd.docker.distribution.manifest.list.v2+json",
        "application/vnd.oci.image.manifest.v1+json",
        "application/vnd.docker.distribution.manifest.v2+json",
    ))

    def get_manifest(reference: str) -> dict:
        req = urllib.request.Request(f"https://ghcr.io/v2/{repo_path}/manifests/{reference}")
        req.add_header("Authorization", "Bearer " + pull_token)
        req.add_header("Accept", accept)
        payload = _fetch_json(req, timeout, opener)
        if not isinstance(payload, dict):
            raise RuntimeError(f"{image_ref}: manifest is not a JSON object")
        return payload

    manifest = get_manifest(ref)
    # Manifest list/index: pick linux/amd64 if present, else first manifest.
    if "manifests" in manifest:
        entries = manifest.get("manifests")
        if not isinstance(entries, list) or not entries:
            raise RuntimeError(f"{image_ref}: manifest list has no entries")
        chosen = None
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            platform = entry.get("platform") or {}
            if platform.get("os") == "linux" and platform.get("architecture") == "amd64":
                chosen = entry
                break
        if chosen is None:
            chosen = next((e for e in entries if isinstance(e, dict) and e.get("digest")), None)
        if not isinstance(chosen, dict) or not isinstance(chosen.get("digest"), str):
            raise RuntimeError(f"{image_ref}: cannot select a manifest from manifest list")
        manifest = get_manifest(chosen["digest"])

    config_desc = manifest.get("config")
    if not isinstance(config_desc, dict) or not isinstance(config_desc.get("digest"), str):
        raise RuntimeError(f"{image_ref}: manifest has no config digest")
    config_digest = config_desc["digest"]
    req = urllib.request.Request(f"https://ghcr.io/v2/{repo_path}/blobs/{config_digest}")
    req.add_header("Authorization", "Bearer " + pull_token)
    config = _fetch_json(req, timeout, opener)
    if not isinstance(config, dict):
        raise RuntimeError(f"{image_ref}: config blob is not a JSON object")
    cfg = config.get("config")
    labels = cfg.get("Labels") if isinstance(cfg, dict) else None
    if not isinstance(labels, dict):
        return {}
    return {str(k): str(v) for k, v in labels.items() if isinstance(k, str) and isinstance(v, str)}


def check_registry_labels(version: str, *, deploy_dir: Path = DEPLOY_DIR,
                          strict: bool = True,
                          label_fetcher: Callable[[str], Mapping[str, str]] = ghcr_config_labels) -> list[str]:
    """Verify pinned digest OCI version label matches expected version (#2707)."""
    problems: list[str] = []
    release = normalize_version(version)
    files = sorted(
        path for path in deploy_dir.glob("docker-compose*.yml")
        if iter_references(path.read_text(encoding="utf-8"))
    )
    pins = collect_first_party_pins(files)
    seen: set[tuple[str, str]] = set()
    for pin in pins:
        key = (pin["name"], pin["digest"])
        if key in seen:
            continue
        seen.add(key)
        ref = f"{pin['repo']}@{pin['digest']}"
        try:
            labels = dict(label_fetcher(ref))
        except Exception as exc:  # noqa: BLE001
            msg = f"{ref}: cannot read OCI config labels ({exc})"
            if strict:
                problems.append(msg)
            else:
                print(f"WARNING {msg}", file=sys.stderr)
            continue
        actual = labels.get(_VERSION_LABEL)
        if actual != release:
            problems.append(
                f"{ref}: {_VERSION_LABEL}={actual!r}, expected {release!r} "
                f"(pinned as {pin['name']}:{pin['tag']} in {_display(Path(pin['path']))})"
            )
        else:
            print(f"OK {pin['name']}@{pin['digest'][:19]}... version label == {release}")
    return problems


def check_deployed_version(version: str, url: str, *, timeout: float = 15.0,
                           opener: Callable[..., object] | None = None) -> list[str]:
    """Verify a deployed /api/v1/version/ reports the expected app_version."""
    opener = opener or urllib.request.urlopen
    release = normalize_version(version)
    request = urllib.request.Request(url, headers={"Accept": "application/json"})
    try:
        payload = _fetch_json(request, timeout, opener)
    except Exception as exc:  # noqa: BLE001
        return [f"{url}: cannot fetch deployed version ({exc})"]
    if not isinstance(payload, dict):
        return [f"{url}: version endpoint returned non-object JSON"]
    app_version = payload.get("app_version")
    if app_version != release:
        return [f"{url}: app_version={app_version!r}, expected {release!r}"]
    return []


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--version", default=None,
                        help="Expected release version/tag (default: VERSION, cut-window aware)")
    parser.add_argument("--check-registry", action="store_true",
                        help="Fetch GHCR image config labels and assert org.opencontainers.image.version matches")
    parser.add_argument("--no-strict-registry", action="store_true",
                        help="Warn instead of fail when registry is unreachable (static checks still fail)")
    parser.add_argument("--deployed-url", default=None,
                        help="Also verify deployed /api/v1/version/ app_version matches")
    args = parser.parse_args(argv)

    try:
        tag_version = normalize_version(args.version) if args.version else None
        expectation = tag_expectation(tag_version) if tag_version else None
        version = expectation.version if expectation else compose_expected_version()
    except Exception as exc:  # noqa: BLE001
        print(f"ERROR {exc}", file=sys.stderr)
        return 2

    problems: list[str] = []
    problems.extend(list(expectation.problems if expectation else ()))
    problems.extend(check_static(version, note=expectation.note if expectation else ""))

    if args.check_registry:
        problems.extend(check_registry_labels(version, strict=not args.no_strict_registry))

    if args.deployed_url:
        problems.extend(check_deployed_version(version, args.deployed_url))

    for problem in problems:
        print(f"ERROR {problem}")
    if problems:
        print(
            f"{len(problems)} release-consistency problem(s): compose default tag, pinned digest "
            f"version label, and deployed app_version must all equal {version!r} (#2707).",
            file=sys.stderr,
        )
        return 1

    mode = ["static"]
    if args.check_registry:
        mode.append("registry-labels")
    if args.deployed_url:
        mode.append("deployed-version")
    print(f"OK: release consistency ({', '.join(mode)}) matches {version}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
