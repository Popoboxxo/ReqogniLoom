#!/usr/bin/env python3
"""Verify that the first-party image pins name a PUBLISHED release on GHCR (#2135).

WHY THIS EXISTS
---------------
``deploy/docker-compose.yml`` and ``deploy/docker-compose.minimal.yml`` reference
the first-party images as ``repo:${REQOGNILOOM_VERSION:-<tag>}@sha256:<digest>``.
Docker resolves such a reference **by digest** — the tag is decorative. The
release cut (``scripts/bump_version.py``) rewrites the tag text only, so a cut
that runs before the images are published leaves the previous build's digest in
place while every file claims the new version: the stack starts, reports an older
``app_version`` and nothing fails loudly.

The guards that existed could not see it:

* ``scripts/tests/test_deploy_image_pins.py`` checks the *format* of a pin
  (64 hex digits) and that the tag equals ``VERSION`` — both true for an
  unpublished tag.
* ``scripts/release_digests.py check`` does resolve the tag on the registry, but
  it is a manual release-time script, not a CI gate.

This module is that gate, and it is the single reader of the pin's *meaning*
rather than its shape. It verifies two independent things:

1. **Offline (no network):** the pins in the two Compose files agree with
   ``deploy/first-party-release.json`` — one checked-in record of which release
   the pins name and the manifest digest that release published per image. A
   hand edit to a pin without updating the record is a mismatch, and so is a
   ``VERSION`` that moved on without the record being reconciled.
2. **Against the registry (``--check`` in CI):** a pinned tag must exist on GHCR
   and its manifest digest must equal the pinned digest. A tag with no manifest
   is a failure, not an empty answer.

The record also carries ``unpublished_version``: between a release cut and the
image publish, ``VERSION`` legitimately names a release whose images do not
exist yet. That state is allowed, but it must be *declared* — and the registry
check fails once that version actually becomes published, so the exemption
cannot linger and turn into the bug above.

``unpublished_version`` semantics
--------------------------------
* ``null``: ``VERSION`` is published; the pins must name it.
* ``"X"``: ``"X"`` must equal ``VERSION`` (the release cut but not yet
  published); the pins must name the last published release, and GHCR must still
  answer 404 for ``"X"``.

TESTABILITY
-----------
The registry is a small object with one method, ``manifest_digest(image)``.
Every test injects a fake, so the unit suite never touches the network; the real
HTTP adapter is exercised only by the ``--check`` path in CI.
"""
from __future__ import annotations

import argparse
import base64
import dataclasses
import json
import logging
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Callable, Iterable, Iterator, Mapping, Sequence

logger = logging.getLogger(__name__)

REPO_ROOT = Path(__file__).resolve().parents[1]
DEPLOY_DIR = REPO_ROOT / "deploy"
RECORD_PATH = DEPLOY_DIR / "first-party-release.json"
VERSION_PATH = REPO_ROOT / "VERSION"
ENV_EXAMPLE_PATH = REPO_ROOT / ".env.example"

#: The pins this gate owns. Extend here when another first-party image is added.
FIRST_PARTY_IMAGES: tuple[str, ...] = ("reqogniloom-backend", "reqogniloom-frontend")

#: ``image:`` lines (plain or list style), same shape the pin-format guard reads.
_IMAGE_LINE_RE = re.compile(r"^\s*(?:-\s*)?image:\s*(?P<value>.+?)\s*$")

#: One first-party reference: repo, the tag (literal or ``${REQOGNILOOM_VERSION:-…}``
#: default) and the digest.
_PIN_RE = re.compile(
    r"^(?P<repo>ghcr\.io/popoboxxo/(?P<name>reqogniloom-(?:backend|frontend)))"
    r":(?:\$\{REQOGNILOOM_VERSION:-(?P<default>[^}]+)\}|(?P<literal>[^@\s]+))"
    r"@(?P<digest>sha256:[0-9a-f]{64})$"
)

_ENV_VERSION_RE = re.compile(
    r"^REQOGNILOOM_VERSION=(?P<version>\S+)\s*$", re.MULTILINE
)

_GHCR = "ghcr.io"
#: Every manifest media type the registry may answer with; without the OCI ones
#: a single-arch OCI tag answers 404 ("MANIFEST_UNKNOWN") even though it exists.
_MANIFEST_ACCEPT = ", ".join(
    (
        "application/vnd.oci.image.index.v1+json",
        "application/vnd.docker.distribution.manifest.list.v2+json",
        "application/vnd.oci.image.manifest.v1+json",
        "application/vnd.docker.distribution.manifest.v2+json",
    )
)

#: OCI label that carries the release version stamped into the image (#2707).
VERSION_LABEL = "org.opencontainers.image.version"


class RegistryError(RuntimeError):
    """Base class for registry lookups that did not produce a digest."""


class TagNotFound(RegistryError):
    """The registry has no manifest for that tag (HTTP 404)."""


class RegistryUnavailable(RegistryError):
    """The registry could not be asked (network, auth, throttling, 5xx)."""


@dataclasses.dataclass(frozen=True)
class Pin:
    """One first-party image reference as written in a Compose file."""

    name: str
    repo: str
    tag: str
    digest: str
    path: Path
    line: int

    @property
    def image(self) -> str:
        """``repo:tag`` — the reference a registry lookup takes."""
        return f"{self.repo}:{self.tag}"


def _display_path(path: Path) -> Path | str:
    """Return *path* relative to the repo root when it lives inside it."""
    try:
        return path.relative_to(REPO_ROOT)
    except ValueError:
        return path


def iter_pins(path: Path) -> Iterator[Pin]:
    """Yield every first-party image pin of *path*.

    Raises:
        ValueError: a first-party ``ghcr.io/popoboxxo/…`` image line does not
            have the expected ``repo:tag@sha256:<64 hex>`` shape. Silent
            skipping would let a reworded pin evade the gate.
    """
    relative = _display_path(path)
    for number, line in enumerate(
        path.read_text(encoding="utf-8").splitlines(), start=1
    ):
        match = _IMAGE_LINE_RE.match(line)
        if match is None:
            continue
        value = match.group("value").split(" #", 1)[0].strip().strip("'\"")
        if "ghcr.io/popoboxxo/" not in value:
            continue
        pin_match = _PIN_RE.match(value)
        if pin_match is None:
            raise ValueError(
                f"{relative}:{number}: first-party image {value!r} is not in the "
                "expected form repo:${REQOGNILOOM_VERSION:-<tag>}@sha256:<64 hex>"
            )
        tag = pin_match.group("default") or pin_match.group("literal")
        yield Pin(
            name=pin_match.group("name"),
            repo=pin_match.group("repo"),
            tag=tag,
            digest=pin_match.group("digest"),
            path=relative,
            line=number,
        )


def compose_files() -> list[Path]:
    """Return the Compose files this gate reads (sorted, deterministic)."""
    return [
        path
        for path in sorted(DEPLOY_DIR.glob("docker-compose*.yml"))
        if "_PIN_SKIP" not in path.name
    ]


def collect_pins(paths: Iterable[Path] | None = None) -> dict[str, Pin]:
    """Return ``{image name: pin}`` for every first-party pin, cross-file checked.

    Raises:
        ValueError: an expected image is missing entirely, or the files disagree
            about its tag/digest (a partial release edit).
    """
    by_name: dict[str, Pin] = {}
    for path in paths if paths is not None else compose_files():
        for pin in iter_pins(path):
            seen = by_name.get(pin.name)
            if seen is None:
                by_name[pin.name] = pin
            elif (seen.tag, seen.digest) != (pin.tag, pin.digest):
                raise ValueError(
                    f"{pin.path}:{pin.line}: {pin.name} is pinned to "
                    f"{pin.tag}@{pin.digest} but {seen.path}:{seen.line} pins "
                    f"{seen.tag}@{seen.digest}"
                )
    missing = sorted(set(FIRST_PARTY_IMAGES) - set(by_name))
    if missing:
        raise ValueError(f"no pin found for first-party image(s): {', '.join(missing)}")
    return by_name


def load_record(path: Path = RECORD_PATH) -> dict:
    """Load the checked-in record of the published first-party release."""
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError(f"{path}: expected a JSON object")
    return payload


def read_version(path: Path = VERSION_PATH) -> str:
    """Return the repository's ``VERSION``."""
    return path.read_text(encoding="utf-8").strip()


def read_env_example_version(path: Path = ENV_EXAMPLE_PATH) -> str | None:
    """Return the active ``REQOGNILOOM_VERSION`` of ``.env.example`` (or None)."""
    match = _ENV_VERSION_RE.search(path.read_text(encoding="utf-8"))
    return match.group("version") if match else None


def verify_record(
    pins: Mapping[str, Pin],
    record: Mapping,
    version: str,
    env_version: str | None,
) -> list[str]:
    """Check the pins and ``.env.example`` against the record, without a network.

    Args:
        pins: ``{image name: pin}`` from :func:`collect_pins`.
        record: the parsed ``deploy/first-party-release.json``.
        version: the repository's ``VERSION``.
        env_version: ``REQOGNILOOM_VERSION`` as documented in ``.env.example``.

    Returns:
        A list of problems; empty means the recorded state is self-consistent.
    """
    problems: list[str] = []
    published = record.get("version")
    unpublished = record.get("unpublished_version")
    images = record.get("images")

    if not isinstance(published, str) or not published:
        return ["deploy/first-party-release.json: `version` must be a version string"]
    if not isinstance(images, dict):
        return ["deploy/first-party-release.json: `images` must be an object"]
    if unpublished is not None and not isinstance(unpublished, str):
        return [
            "deploy/first-party-release.json: `unpublished_version` must be a "
            "version string or null"
        ]

    if unpublished == "":
        problems.append(
            "deploy/first-party-release.json: `unpublished_version` is empty; "
            "use null when VERSION is published"
        )
    elif unpublished is not None and unpublished != version:
        problems.append(
            f"deploy/first-party-release.json: `unpublished_version` is "
            f"{unpublished!r} but VERSION is {version!r} — record the release "
            "that is actually cut, or null"
        )
    elif unpublished is not None and unpublished == published:
        problems.append(
            f"deploy/first-party-release.json: {published!r} is recorded as both "
            "the published pin and the unpublished release"
        )
    elif unpublished is None and published != version:
        problems.append(
            f"deploy/first-party-release.json pins {published!r} but VERSION is "
            f"{version!r}: resolve the release digests "
            "(`scripts/release_digests.py resolve --version \"$(cat VERSION)\"`) "
            "or record VERSION in `unpublished_version` while its images are "
            "still missing on GHCR"
        )

    if set(images) != set(pins):
        problems.append(
            "deploy/first-party-release.json: `images` lists "
            f"{sorted(images)}, the Compose files pin {sorted(pins)}"
        )

    for name in sorted(set(images) & set(pins)):
        pin = pins[name]
        if pin.tag != published:
            problems.append(
                f"{pin.path}:{pin.line}: {name} is tagged {pin.tag!r}, the "
                f"published release recorded for the pins is {published!r}"
            )
        recorded_digest = images[name]
        if pin.digest != recorded_digest:
            problems.append(
                f"{pin.path}:{pin.line}: {name} pins {pin.digest}, "
                f"deploy/first-party-release.json records {recorded_digest}"
            )

    if env_version != published:
        problems.append(
            f".env.example: REQOGNILOOM_VERSION is {env_version!r}, the published "
            f"release the pins name is {published!r} — the variable changes the "
            "tag label, the digest decides what runs"
        )

    return problems


def verify_registry(
    pins: Mapping[str, Pin],
    record: Mapping,
    registry: "ManifestRegistry",
    *,
    strict: bool = True,
) -> list[str]:
    """Check the published tags and the exemption against the registry.

    ``strict=True`` (default, and what the unit tests pin) treats an
    unreachable registry as a failure. ``strict=False`` degrades: a network
    outage is logged as a warning and only a real mismatch/404 fails the run
    (DEV-06) — a registry incident must not block every PR.
    """
    problems: list[str] = []
    for name in sorted(pins):
        pin = pins[name]
        try:
            actual = registry.manifest_digest(pin.image)
        except TagNotFound:
            problems.append(
                f"{pin.image}: tag is not published on {_GHCR} (pinned digest "
                f"{pin.digest}) — the pin names a release whose bytes do not "
                "exist"
            )
        except RegistryUnavailable as exc:
            if strict:
                problems.append(
                    f"{pin.image}: cannot verify against {_GHCR} ({exc})"
                )
            else:
                logger.warning(
                    "%s: registry unreachable (%s); relying on the offline "
                    "record check",
                    pin.image,
                    exc,
                )
        else:
            if actual != pin.digest:
                problems.append(
                    f"{pin.image}: pinned digest {pin.digest}, but the manifest "
                    f"of tag {pin.tag} is {actual}"
                )
            # #2707: the digest may exist but the image inside may self-report the
            # wrong release version (beta.16 tag shipped a beta.15 image). Verify
            # the OCI version label of the pinned digest when the registry supports
            # config-label inspection.
            config_labels = getattr(registry, "config_labels", None)
            if callable(config_labels):
                try:
                    labels = config_labels(f"{pin.repo}@{pin.digest}")
                except NotImplementedError:
                    labels = None  # registry does not support label inspection
                except TagNotFound as exc:
                    problems.append(
                        f"{pin.repo}@{pin.digest}: pinned digest not found on {_GHCR} ({exc})"
                    )
                    labels = None
                except RegistryUnavailable as exc:
                    msg = f"{pin.repo}@{pin.digest}: cannot read image config labels ({exc})"
                    if strict:
                        problems.append(msg)
                    else:
                        logger.warning("%s; skipping label check", msg)
                    labels = None
                if isinstance(labels, dict):
                    actual_version = labels.get(VERSION_LABEL)
                    if actual_version != pin.tag:
                        problems.append(
                            f"{pin.repo}@{pin.digest}: image label {VERSION_LABEL}="
                            f"{actual_version!r}, expected {pin.tag!r} — the pinned "
                            f"digest self-reports a different release version (#2707)"
                        )

    unpublished = record.get("unpublished_version")
    if isinstance(unpublished, str) and unpublished:
        for name in sorted(pins):
            pin = pins[name]
            image = f"{pin.repo}:{unpublished}"
            try:
                registry.manifest_digest(image)
            except TagNotFound:
                continue
            except RegistryUnavailable as exc:
                if strict:
                    problems.append(
                        f"{image}: cannot verify against {_GHCR} ({exc})"
                    )
                else:
                    logger.warning(
                        "%s: registry unreachable (%s); skipping the stale "
                        "exemption probe",
                        image,
                        exc,
                    )
            else:
                problems.append(
                    f"{image}: tag now exists on {_GHCR} — {unpublished} IS "
                    "published, so the `unpublished_version` exemption is stale: "
                    "re-pin with `scripts/release_digests.py resolve` and set "
                    "`unpublished_version` to null"
                )
    return problems


class ManifestRegistry:
    """The unit-test seam for :func:`verify_registry`.

    ``manifest_digest`` is required. ``config_labels`` is optional (#2707): when
    present, :func:`verify_registry` also asserts the pinned digest's
    ``org.opencontainers.image.version`` label matches the release tag.
    """

    def manifest_digest(self, image: str) -> str:  # pragma: no cover - protocol
        raise NotImplementedError

    def config_labels(self, image_ref: str) -> dict[str, str]:  # pragma: no cover - protocol
        raise NotImplementedError


class GhcrRegistry(ManifestRegistry):
    """GHCR adapter: anonymous (or ``GITHUB_TOKEN``) pull token + manifest GET."""

    def __init__(
        self,
        *,
        timeout: float = 30.0,
        token: str | None = None,
        opener: Callable[..., object] | None = None,
    ) -> None:
        self._timeout = timeout
        self._token = token or os.environ.get("GHCR_TOKEN") or os.environ.get(
            "GITHUB_TOKEN"
        )
        self._opener = opener or urllib.request.urlopen

    def _pull_token(self, repository: str) -> str:
        """Return a pull token, falling back to anonymous when one is refused.

        A token that GHCR rejects (missing ``packages: read``, expired) must not
        turn the gate red on its own: public packages resolve anonymously too.
        Only a failure of BOTH attempts is reported, so the registry stays the
        thing that decides.
        """
        try:
            return self._request_token(repository, self._token)
        except RegistryUnavailable:
            if not self._token:
                raise
            return self._request_token(repository, None)

    def _request_token(self, repository: str, token: str | None) -> str:
        query = urllib.parse.urlencode(
            {"scope": f"repository:{repository}:pull", "service": _GHCR}
        )
        request = urllib.request.Request(f"https://{_GHCR}/token?{query}")
        if token:
            credentials = base64.b64encode(
                f"x-access-token:{token}".encode("utf-8")
            ).decode("ascii")
            request.add_header("Authorization", f"Basic {credentials}")
        try:
            with self._opener(request, timeout=self._timeout) as response:
                payload = json.loads(response.read().decode("utf-8") or "{}")
        except (urllib.error.URLError, OSError, ValueError) as exc:
            raise RegistryUnavailable(f"pull token request failed: {exc}") from exc
        token_value = payload.get("token") if isinstance(payload, dict) else None
        if not isinstance(token_value, str) or not token_value:
            raise RegistryUnavailable("pull token response carried no token")
        return token_value

    def _get_json(self, url: str, token: str, accept: str | None = None) -> object:
        request = urllib.request.Request(url)
        request.add_header("Authorization", f"Bearer {token}")
        if accept:
            request.add_header("Accept", accept)
        try:
            with self._opener(request, timeout=self._timeout) as response:
                return json.loads(response.read().decode("utf-8") or "{}")
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                raise TagNotFound(f"{url}: manifest unknown") from exc
            raise RegistryUnavailable(f"HTTP {exc.code} for {url}") from exc
        except (urllib.error.URLError, OSError, ValueError) as exc:
            raise RegistryUnavailable(str(exc)) from exc

    def manifest_digest(self, image: str) -> str:
        """Return the manifest digest ``image`` (``repo:tag``) resolves to."""
        if "://" in image:
            raise ValueError(f"expected repo:tag, got {image!r}")
        repository, _, tag = image.rpartition(":")
        if not repository or not tag:
            raise ValueError(f"expected repo:tag, got {image!r}")
        repository_path = repository.split(f"{_GHCR}/", 1)[-1]
        token = self._pull_token(repository_path)
        request = urllib.request.Request(
            f"https://{_GHCR}/v2/{repository_path}/manifests/{tag}"
        )
        request.add_header("Authorization", f"Bearer {token}")
        request.add_header("Accept", _MANIFEST_ACCEPT)
        try:
            with self._opener(request, timeout=self._timeout) as response:
                digest = response.headers.get("Docker-Content-Digest")
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                raise TagNotFound(f"{image}: manifest unknown") from exc
            raise RegistryUnavailable(f"HTTP {exc.code} for {image}") from exc
        except (urllib.error.URLError, OSError) as exc:
            raise RegistryUnavailable(str(exc)) from exc
        if not isinstance(digest, str) or not digest.startswith("sha256:"):
            raise RegistryUnavailable(
                f"{image}: response carried no Docker-Content-Digest header"
            )
        return digest

    def config_labels(self, image_ref: str) -> dict[str, str]:
        """Return OCI image config labels for *image_ref* (``repo:tag`` or ``repo@digest``).

        Follows manifest lists/indexes to a linux/amd64 image manifest, then reads
        the config blob. Used by the #2707 version/digest consistency guard.
        """
        if "://" in image_ref:
            raise ValueError(f"expected repo ref, got {image_ref!r}")
        if "@sha256:" in image_ref:
            repository, ref = image_ref.split("@", 1)
        else:
            repository, _, ref = image_ref.rpartition(":")
            if not repository or not ref:
                raise ValueError(f"expected repo:tag or repo@digest, got {image_ref!r}")
        repository_path = repository.split(f"{_GHCR}/", 1)[-1]
        token = self._pull_token(repository_path)

        def _manifest(reference: str) -> dict:
            payload = self._get_json(
                f"https://{_GHCR}/v2/{repository_path}/manifests/{reference}",
                token,
                _MANIFEST_ACCEPT,
            )
            if not isinstance(payload, dict):
                raise RegistryUnavailable(f"{image_ref}: manifest is not a JSON object")
            return payload

        manifest = _manifest(ref)
        manifests = manifest.get("manifests")
        if isinstance(manifests, list):
            chosen = None
            for entry in manifests:
                if not isinstance(entry, dict):
                    continue
                platform = entry.get("platform") or {}
                if platform.get("os") == "linux" and platform.get("architecture") == "amd64":
                    chosen = entry
                    break
            if chosen is None:
                chosen = next((e for e in manifests if isinstance(e, dict) and e.get("digest")), None)
            if not isinstance(chosen, dict) or not isinstance(chosen.get("digest"), str):
                raise RegistryUnavailable(f"{image_ref}: manifest list has no selectable entry")
            manifest = _manifest(chosen["digest"])

        config_desc = manifest.get("config")
        if not isinstance(config_desc, dict) or not isinstance(config_desc.get("digest"), str):
            raise RegistryUnavailable(f"{image_ref}: manifest has no config digest")
        config = self._get_json(
            f"https://{_GHCR}/v2/{repository_path}/blobs/{config_desc['digest']}",
            token,
        )
        if not isinstance(config, dict):
            raise RegistryUnavailable(f"{image_ref}: config blob is not a JSON object")
        cfg = config.get("config")
        labels = cfg.get("Labels") if isinstance(cfg, dict) else None
        if not isinstance(labels, dict):
            return {}
        return {str(k): str(v) for k, v in labels.items() if isinstance(k, str) and isinstance(v, str)}


def check(
    *,
    record_path: Path = RECORD_PATH,
    version_path: Path = VERSION_PATH,
    env_example_path: Path = ENV_EXAMPLE_PATH,
    registry: ManifestRegistry | None = None,
    strict: bool = True,
) -> list[str]:
    """Run the whole gate; ``registry=None`` skips the network half."""
    pins = collect_pins()
    record = load_record(record_path)
    problems = verify_record(
        pins,
        record,
        read_version(version_path),
        read_env_example_version(env_example_path),
    )
    if registry is not None:
        problems.extend(verify_registry(pins, record, registry, strict=strict))
    return problems


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--check",
        action="store_true",
        help="verify the pins against GHCR as well (the default)",
    )
    mode.add_argument(
        "--offline",
        action="store_true",
        help="skip the GHCR lookup (pins vs. deploy/first-party-release.json only)",
    )
    parser.add_argument(
        "--strict",
        action="store_true",
        help=(
            "fail when GHCR is unreachable (release gate). Default: degrade to "
            "the offline record check and warn (DEV-06)."
        ),
    )
    args = parser.parse_args(argv)

    registry = None if args.offline else GhcrRegistry()
    try:
        problems = check(registry=registry, strict=args.strict)
    except (ValueError, RegistryError) as exc:
        print(f"ERROR {exc}")
        return 1

    for problem in problems:
        print(f"ERROR {problem}")
    if problems:
        print(
            f"{len(problems)} first-party image pin problem(s); the pins must "
            "name a published release with its manifest digest (#2135)",
            file=sys.stderr,
        )
        return 1
    scope = "record" if args.offline else "record + GHCR"
    print(f"OK: first-party image pins match the published release ({scope})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
