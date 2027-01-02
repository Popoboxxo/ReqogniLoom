"""Unit tests for ``scripts/image_pin_registry.py`` (#2135).

The gate has two halves and both are exercised without a network:

* the **offline** half reads ``deploy/first-party-release.json`` and the pins in
  ``deploy/docker-compose*.yml`` — the repository's own state, asserted to be
  self-consistent, plus one drift case per field;
* the **registry** half is driven through ``ManifestRegistry`` fakes: a matching
  manifest is green, a moved manifest and a missing tag are red with the tag,
  the pinned digest and the actual digest in the message.

The real HTTP adapter is only exercised by ``--check`` in CI; one test pins its
404 → ``TagNotFound`` mapping and its ``Docker-Content-Digest`` read, because a
silent "no digest" there would turn a missing tag into a pass.
"""

from __future__ import annotations

import dataclasses
import importlib.util
import io
import json
import sys
import urllib.error
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location(
    "image_pin_registry_gate", REPO_ROOT / "scripts" / "image_pin_registry.py"
)
registry_gate = importlib.util.module_from_spec(SPEC)
assert SPEC.loader is not None
# dataclasses resolve string annotations through sys.modules (repo precedent:
# scripts/test_bump_version.py loads its module the same way).
sys.modules[SPEC.name] = registry_gate
SPEC.loader.exec_module(registry_gate)

RECORD = registry_gate.load_record()
PINS = registry_gate.collect_pins()
VERSION = registry_gate.read_version()
ENV_VERSION = registry_gate.read_env_example_version()

OTHER_DIGEST = "sha256:" + "f" * 64


class FakeRegistry(registry_gate.ManifestRegistry):
    """Registry double: ``{image: digest}``; anything else is a 404."""

    def __init__(self, digests: dict[str, str], *, error: Exception | None = None) -> None:
        self._digests = digests
        self._error = error
        self.requested: list[str] = []

    def manifest_digest(self, image: str) -> str:
        self.requested.append(image)
        if self._error is not None:
            raise self._error
        try:
            return self._digests[image]
        except KeyError:
            raise registry_gate.TagNotFound(f"{image}: manifest unknown") from None


def _published_digests() -> dict[str, str]:
    return {
        f"{pin.repo}:{RECORD['version']}": RECORD["images"][pin.name]
        for pin in PINS.values()
    }


# ---------------------------------------------------------------------------
# Repository state — the pins must be honest about what runs
# ---------------------------------------------------------------------------


def test_every_first_party_image_is_pinned_exactly_once() -> None:
    assert set(PINS) == set(registry_gate.FIRST_PARTY_IMAGES)
    for pin in PINS.values():
        assert pin.tag == RECORD["version"]
        assert pin.digest == RECORD["images"][pin.name]


def test_repository_pin_state_is_consistent() -> None:
    """The checked-out pins, the record and .env.example agree."""
    problems = registry_gate.verify_record(PINS, RECORD, VERSION, ENV_VERSION)
    assert problems == []


def test_repository_pins_match_the_registry() -> None:
    """With a registry that answers the recorded digests, the gate is green."""
    assert registry_gate.verify_registry(PINS, RECORD, FakeRegistry(_published_digests())) == []


def test_record_is_either_published_or_declares_the_cut_release() -> None:
    """#2135: VERSION may be ahead of the pins, but only as a declared exemption.

    The repository moves through both phases (cut → publish), so this asserts
    the invariant for the phase it is in instead of freezing one of them.
    """
    if RECORD["unpublished_version"] is None:
        assert RECORD["version"] == VERSION
    else:
        assert RECORD["unpublished_version"] == VERSION
        assert RECORD["version"] != VERSION


# ---------------------------------------------------------------------------
# Offline drift cases
# ---------------------------------------------------------------------------


def test_pin_digest_drift_against_the_record_is_reported() -> None:
    name = sorted(PINS)[0]
    drifted = dict(PINS)
    drifted[name] = dataclasses.replace(PINS[name], digest=OTHER_DIGEST)

    problems = registry_gate.verify_record(drifted, RECORD, VERSION, ENV_VERSION)

    assert any(
        name in problem and OTHER_DIGEST in problem and RECORD["images"][name] in problem
        for problem in problems
    ), problems


def test_pin_tag_drift_against_the_record_is_reported() -> None:
    name = sorted(PINS)[0]
    drifted = dict(PINS)
    drifted[name] = dataclasses.replace(PINS[name], tag="0.0.0-stale")

    problems = registry_gate.verify_record(drifted, RECORD, VERSION, ENV_VERSION)

    assert any("0.0.0-stale" in problem for problem in problems), problems


def test_version_ahead_of_the_record_without_exemption_is_reported() -> None:
    record = dict(RECORD, unpublished_version=None)

    problems = registry_gate.verify_record(PINS, record, "2.0.0", ENV_VERSION)

    assert any("unpublished_version" in problem and "2.0.0" in problem for problem in problems)


def test_exemption_must_name_the_current_version() -> None:
    record = dict(RECORD, unpublished_version="1.0.0-old")

    problems = registry_gate.verify_record(PINS, record, VERSION, ENV_VERSION)

    assert any("1.0.0-old" in problem for problem in problems), problems


def test_record_and_exemption_cannot_name_the_same_release() -> None:
    record = dict(RECORD, unpublished_version=RECORD["version"])

    problems = registry_gate.verify_record(PINS, record, RECORD["version"], ENV_VERSION)

    assert any("both" in problem for problem in problems), problems


def test_env_example_must_name_the_pinned_release() -> None:
    # Synthetic record so the test does not depend on the repository's current
    # release phase: the pinned release must be the one .env.example names.
    record = dict(RECORD, version="1.0.0-old", unpublished_version=VERSION)

    problems = registry_gate.verify_record(PINS, record, VERSION, VERSION)

    assert any(".env.example" in problem for problem in problems), problems


def test_record_and_pins_must_cover_the_same_images() -> None:
    record = dict(RECORD, images={"reqogniloom-backend": OTHER_DIGEST})

    problems = registry_gate.verify_record(PINS, record, VERSION, ENV_VERSION)

    assert any("reqogniloom-frontend" in problem for problem in problems), problems


def test_unparseable_first_party_reference_is_rejected(tmp_path: Path) -> None:
    compose = tmp_path / "docker-compose.yml"
    compose.write_text(
        "services:\n"
        "  backend:\n"
        "    image: ghcr.io/popoboxxo/reqogniloom-backend:1.9.0-beta.8\n",
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="not in the expected form"):
        list(registry_gate.iter_pins(compose))


# ---------------------------------------------------------------------------
# Registry half — match is green, everything else is red
# ---------------------------------------------------------------------------


def test_registry_digest_mismatch_names_tag_and_both_digests() -> None:
    name = sorted(PINS)[0]
    pin = PINS[name]
    digests = _published_digests()
    digests[pin.image] = OTHER_DIGEST

    problems = registry_gate.verify_registry(PINS, RECORD, FakeRegistry(digests))

    assert len(problems) == 1
    problem = problems[0]
    assert pin.tag in problem
    assert pin.digest in problem
    assert OTHER_DIGEST in problem


def test_registry_tag_missing_is_a_failure() -> None:
    name = sorted(PINS)[0]
    pin = PINS[name]
    digests = _published_digests()
    del digests[pin.image]

    problems = registry_gate.verify_registry(PINS, RECORD, FakeRegistry(digests))

    assert any("not published" in problem and pin.tag in problem for problem in problems), problems


def test_unreachable_registry_fails_closed() -> None:
    error = registry_gate.RegistryUnavailable("network unreachable")
    # A synthetic cut record keeps the exemption probe in scope regardless of
    # the repository's current release phase.
    record = dict(RECORD, version="1.0.0-old", unpublished_version=VERSION)

    problems = registry_gate.verify_registry(PINS, record, FakeRegistry({}, error=error))

    # Every lookup fails (the pinned tags AND the exemption probe): an
    # unanswerable registry is an ERROR, never a skip.
    assert len(problems) == 2 * len(PINS)
    assert all("cannot verify" in problem for problem in problems)
    for pin in PINS.values():
        assert any(pin.tag in problem for problem in problems)


def test_unreachable_registry_degrades_when_not_strict() -> None:
    """DEV-06: a registry incident must not fail every PR.

    The offline record check has already run in ``check()``; with
    ``strict=False`` the only remaining source of failures is a real
    mismatch/404, so an unreachable registry yields no problems and only warns.
    """
    error = registry_gate.RegistryUnavailable("network unreachable")
    record = dict(RECORD, version="1.0.0-old", unpublished_version=VERSION)

    problems = registry_gate.verify_registry(
        PINS, record, FakeRegistry({}, error=error), strict=False
    )

    assert problems == []


def test_published_exemption_becomes_a_failure() -> None:
    """Once the cut release is published the exemption is stale — red."""
    cut = "1.0.0-cut"
    record = dict(RECORD, version="1.0.0-old", unpublished_version=cut)
    digests = _published_digests()
    for pin in PINS.values():
        digests[f"{pin.repo}:{cut}"] = OTHER_DIGEST

    problems = registry_gate.verify_registry(PINS, record, FakeRegistry(digests))

    assert any("no longer" in problem or "IS published" in problem for problem in problems), problems


# ---------------------------------------------------------------------------
# HTTP adapter — the seams the CI run depends on
# ---------------------------------------------------------------------------


class _FakeResponse:
    def __init__(self, body: bytes = b"{}", headers: dict[str, str] | None = None) -> None:
        self._body = body
        self.headers = headers or {}

    def read(self) -> bytes:
        return self._body

    def __enter__(self) -> "_FakeResponse":
        return self

    def __exit__(self, *exc_info: Any) -> None:
        return None


def test_adapter_reads_the_docker_content_digest_header() -> None:
    calls: list[str] = []

    def opener(request: Any, timeout: float = 0) -> _FakeResponse:  # noqa: ARG001
        url = request.full_url
        calls.append(url)
        if "/token?" in url:
            return _FakeResponse(json.dumps({"token": "t"}).encode())
        return _FakeResponse(headers={"Docker-Content-Digest": OTHER_DIGEST})

    adapter = registry_gate.GhcrRegistry(opener=opener)
    pin = sorted(PINS.values(), key=lambda item: item.name)[0]

    assert adapter.manifest_digest(pin.image) == OTHER_DIGEST
    assert calls[0].startswith("https://ghcr.io/token?")
    assert calls[1].endswith(f"/manifests/{pin.tag}")


def test_adapter_maps_404_to_tag_not_found() -> None:
    def opener(request: Any, timeout: float = 0) -> _FakeResponse:  # noqa: ARG001
        if "/token?" in request.full_url:
            return _FakeResponse(json.dumps({"token": "t"}).encode())
        raise urllib.error.HTTPError(request.full_url, 404, "Not Found", {}, io.BytesIO())

    adapter = registry_gate.GhcrRegistry(opener=opener)

    with pytest.raises(registry_gate.TagNotFound):
        adapter.manifest_digest("ghcr.io/popoboxxo/reqogniloom-backend:0.0.0-missing")


def test_adapter_maps_a_missing_digest_header_to_unavailable() -> None:
    def opener(request: Any, timeout: float = 0) -> _FakeResponse:  # noqa: ARG001
        if "/token?" in request.full_url:
            return _FakeResponse(json.dumps({"token": "t"}).encode())
        return _FakeResponse(headers={})

    adapter = registry_gate.GhcrRegistry(opener=opener)

    with pytest.raises(registry_gate.RegistryUnavailable):
        adapter.manifest_digest("ghcr.io/popoboxxo/reqogniloom-backend:0.0.0-x")


def test_adapter_falls_back_to_anonymous_when_the_token_is_refused() -> None:
    """A rejected CI token must not red the gate — public packages are open."""
    seen: list[dict[str, str]] = []

    def opener(request: Any, timeout: float = 0) -> _FakeResponse:  # noqa: ARG001
        if "/token?" in request.full_url:
            seen.append(dict(request.headers))
            if "Authorization" in request.headers:
                raise urllib.error.HTTPError(
                    request.full_url, 401, "Unauthorized", {}, io.BytesIO()
                )
            return _FakeResponse(json.dumps({"token": "anonymous"}).encode())
        return _FakeResponse(headers={"Docker-Content-Digest": OTHER_DIGEST})

    adapter = registry_gate.GhcrRegistry(token="rejected", opener=opener)
    pin = sorted(PINS.values(), key=lambda item: item.name)[0]

    assert adapter.manifest_digest(pin.image) == OTHER_DIGEST
    assert len(seen) == 2
    assert "Authorization" in seen[0]
    assert "Authorization" not in seen[1]


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def test_main_offline_passes_on_this_checkout(capsys: pytest.CaptureFixture[str]) -> None:
    assert registry_gate.main(["--offline"]) == 0
    assert "OK" in capsys.readouterr().out


def test_check_without_a_registry_skips_the_network_half() -> None:
    assert registry_gate.check(registry=None) == []


# ---------------------------------------------------------------------------
# #2707: version label mismatch (digest exists but image self-reports wrong version)
# ---------------------------------------------------------------------------


class FakeRegistryWithLabels(registry_gate.ManifestRegistry):
    """Registry double that also exposes OCI config labels."""

    def __init__(self, digests: dict[str, str], labels: dict[str, dict[str, str]] | None = None):
        self._digests = digests
        self._labels = labels or {}

    def manifest_digest(self, image: str) -> str:
        try:
            return self._digests[image]
        except KeyError:
            raise registry_gate.TagNotFound(f"{image}: manifest unknown") from None

    def config_labels(self, image_ref: str) -> dict[str, str]:
        return dict(self._labels.get(image_ref, {}))


def test_version_label_mismatch_is_reported() -> None:
    """#2707: pinned digest exists but reports wrong org.opencontainers.image.version."""
    digests = _published_digests()
    labels = {}
    for pin in PINS.values():
        # Simulate the beta.16 bug: digest exists, manifest matches, but label says beta.15.
        labels[f"{pin.repo}@{RECORD['images'][pin.name]}"] = {
            registry_gate.VERSION_LABEL: "1.9.0-beta.15",
        }
    problems = registry_gate.verify_registry(PINS, RECORD, FakeRegistryWithLabels(digests, labels))
    assert problems
    assert any("self-reports a different release version" in p for p in problems)
    assert any("1.9.0-beta.15" in p for p in problems)


def test_version_label_match_passes() -> None:
    digests = _published_digests()
    labels = {
        f"{pin.repo}@{RECORD['images'][pin.name]}": {registry_gate.VERSION_LABEL: RECORD["version"]}
        for pin in PINS.values()
    }
    assert registry_gate.verify_registry(PINS, RECORD, FakeRegistryWithLabels(digests, labels)) == []


def test_version_label_check_skipped_when_registry_has_no_label_support() -> None:
    """Backward compat: existing manifest-only fakes do not trigger label checks."""
    assert registry_gate.verify_registry(PINS, RECORD, FakeRegistry(_published_digests())) == []
