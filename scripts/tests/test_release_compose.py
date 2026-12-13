"""Guard for the release tag of the first-party images (#2208).

``deploy/docker-compose*.yml`` references the first-party images as
``repo:${REQOGNILOOM_VERSION:-<default>}@sha256:<digest>``. Docker resolves by
digest, but the default tag is the release label an operator reads — a stale
literal there is how ``v1.9.0-beta.10`` shipped a manifest that still said
``1.9.0-beta.8``.

The tests cover the two halves of ``scripts/release_compose.py``:

* the **generator**: rendering the manifest for a fake tag rewrites *every*
  first-party tag and preserves the digest (and the env-var override form);
* the **guard**: the checked-in state names ``VERSION``, and a stale literal is
  reported instead of passing.

The guard has two modes and both are pinned here: ``check`` (workflow dispatch,
``VERSION`` or the published release of a cut window) and ``check --version``
(a pushed tag). The tag mode accepts the *declared* cut window — the state the
release cut (``scripts/bump_version.py``, #2135) deliberately creates, in which
the pins still name the last published release because the new images do not
exist on GHCR yet (`test_tag_mode_accepts_the_declared_cut_window`, and the CLI
test that a tag for ``VERSION`` passes). Outside that window it stays exactly as
strict as #2208 requires, which the no-record/no-window tests pin.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location(
    "release_compose", REPO_ROOT / "scripts" / "release_compose.py"
)
release_compose = importlib.util.module_from_spec(SPEC)
assert SPEC.loader is not None
sys.modules[SPEC.name] = release_compose
SPEC.loader.exec_module(release_compose)

BACKEND_DIGEST = "sha256:" + "b" * 64
FRONTEND_DIGEST = "sha256:" + "c" * 64
COMPOSE = f"""
services:
  backend:
    image: ghcr.io/popoboxxo/reqogniloom-backend:${{REQOGNILOOM_VERSION:-1.9.0-beta.8}}@{BACKEND_DIGEST}
  frontend:
    image: ghcr.io/popoboxxo/reqogniloom-frontend:${{REQOGNILOOM_VERSION:-1.9.0-beta.8}}@{FRONTEND_DIGEST}
"""


def _pinned(tag: str) -> str:
    """Return the fixture manifest with both first-party tags set to *tag*."""
    return COMPOSE.replace("1.9.0-beta.8", tag)


def _record(
    tmp_path: Path, *, version: str, unpublished: str | None
) -> Path:
    """Write a ``first-party-release.json`` record and return its path."""
    path = tmp_path / "first-party-release.json"
    path.write_text(
        json.dumps({"version": version, "unpublished_version": unpublished}),
        encoding="utf-8",
    )
    return path


def test_render_derives_every_first_party_tag_from_the_release_version() -> None:
    """A fake tag is applied to ALL first-party images, digests untouched."""
    rendered = release_compose.render_release_compose(COMPOSE, "9.9.9-fake")

    tags = [tag for _, tag, _ in release_compose.references(rendered)]
    assert tags == ["9.9.9-fake", "9.9.9-fake"]
    assert BACKEND_DIGEST in rendered
    assert FRONTEND_DIGEST in rendered
    assert "1.9.0-beta.8" not in rendered
    # The documented deploy-time override must survive the rewrite (#2137).
    assert "${REQOGNILOOM_VERSION:-9.9.9-fake}" in rendered


def test_render_accepts_a_v_prefixed_git_tag() -> None:
    rendered = release_compose.render_release_compose(COMPOSE, "v9.9.9-fake")
    assert all(
        tag == "9.9.9-fake" for _, tag, _ in release_compose.references(rendered)
    )


def test_render_can_re_pin_the_digest_in_the_same_pass() -> None:
    new_digest = "sha256:" + "d" * 64
    rendered = release_compose.render_release_compose(
        COMPOSE, "1.9.0-beta.9", digest_for=lambda image: new_digest
    )
    assert f"@sha256:{'d' * 64}" in rendered
    assert BACKEND_DIGEST not in rendered


@pytest.mark.parametrize(
    "version",
    ["1.9.0-beta.10", "v1.9.0-beta.10", "2.0.0", "1.9.0-rc.1+build.5"],
)
def test_normalize_version_strips_the_tag_prefix(version: str) -> None:
    assert release_compose.normalize_version(version) == version.removeprefix("v")


def test_normalize_version_rejects_a_non_version() -> None:
    with pytest.raises(ValueError):
        release_compose.normalize_version("latest")


def test_verify_accepts_a_manifest_that_names_the_release() -> None:
    rendered = release_compose.render_release_compose(COMPOSE, "1.9.0-beta.9")
    assert release_compose.verify(rendered, "1.9.0-beta.9") == []


def test_verify_reports_a_stale_literal() -> None:
    """The beta.10-shipped-beta.8 regression is a hard failure, not a warning."""
    problems = release_compose.verify(COMPOSE, "1.9.0-beta.9")
    assert len(problems) == 2
    assert all("1.9.0-beta.8" in problem for problem in problems)


def test_verify_is_not_vacuous() -> None:
    """A file without a first-party reference must fail, never pass silently."""
    assert release_compose.verify("services: {}\n", "1.9.0-beta.9") == [
        "no first-party image reference found"
    ]


def test_every_shipped_compose_names_the_expected_release() -> None:
    """The repository's own manifests name the release the pins must name.

    Outside a cut that is ``VERSION``; a declared cut window
    (``unpublished_version == VERSION``) legitimately still names the last
    published release. A tag is always checked against the tag version directly.
    """
    version = release_compose.expected_version()
    files = release_compose.compose_files()
    assert files, "no Compose file with a first-party reference found"
    problems = release_compose.check_files(files, version)
    assert problems == [], (
        f"first-party image tags do not name {version}:\n" + "\n".join(problems)
    )


def test_expected_version_uses_the_published_release_in_a_cut_window(
    tmp_path: Path,
) -> None:
    """The cut window is sanctioned by the record, not by a stale literal."""
    version_file = tmp_path / "VERSION"
    version_file.write_text("1.9.0-beta.11\n", encoding="utf-8")
    record_file = tmp_path / "record.json"
    record_file.write_text(
        '{"version": "1.9.0-beta.10", "unpublished_version": "1.9.0-beta.11"}',
        encoding="utf-8",
    )

    assert (
        release_compose.expected_version(version_file, record_file)
        == "1.9.0-beta.10"
    )

    # Without the declared exemption the new VERSION is authoritative.
    record_file.write_text(
        '{"version": "1.9.0-beta.11", "unpublished_version": null}',
        encoding="utf-8",
    )
    assert (
        release_compose.expected_version(version_file, record_file)
        == "1.9.0-beta.11"
    )


def test_dispatch_mode_resolves_exactly_as_before(tmp_path: Path) -> None:
    """``check`` without ``--version`` is untouched by the tag-mode change."""
    version_file = tmp_path / "VERSION"
    version_file.write_text("1.9.0-beta.12\n", encoding="utf-8")

    window = _record(
        tmp_path, version="1.9.0-beta.11", unpublished="1.9.0-beta.12"
    )
    assert release_compose.expected_version(version_file, window) == "1.9.0-beta.11"

    closed = _record(tmp_path, version="1.9.0-beta.12", unpublished=None)
    assert release_compose.expected_version(version_file, closed) == "1.9.0-beta.12"

    # A window declared for a *different* version does not apply either.
    other = _record(tmp_path, version="1.9.0-beta.11", unpublished="1.9.0-beta.13")
    assert release_compose.expected_version(version_file, other) == "1.9.0-beta.12"

    # An inconsistent record is reported by scripts/image_pin_registry.py; the
    # dispatch path keeps resolving it as before instead of failing here.
    inconsistent = _record(
        tmp_path, version="1.9.0-beta.12", unpublished="1.9.0-beta.12"
    )
    assert (
        release_compose.expected_version(version_file, inconsistent)
        == "1.9.0-beta.12"
    )


def test_tag_mode_accepts_the_declared_cut_window(tmp_path: Path) -> None:
    """The beta.11 failure: pins on the published release must pass their tag."""
    record = _record(tmp_path, version="1.9.0-beta.11", unpublished="1.9.0-beta.12")

    assert (
        release_compose.verify_tag(_pinned("1.9.0-beta.11"), "1.9.0-beta.12", record)
        == []
    )
    # The tag arrives as github.ref_name, i.e. v-prefixed.
    assert (
        release_compose.verify_tag(_pinned("1.9.0-beta.11"), "v1.9.0-beta.12", record)
        == []
    )
    assert release_compose.tag_expectation("1.9.0-beta.12", record).version == (
        "1.9.0-beta.11"
    )


def test_tag_mode_rejects_a_pin_that_names_a_third_release(tmp_path: Path) -> None:
    """The window licenses exactly one version, not "anything but the tag"."""
    record = _record(tmp_path, version="1.9.0-beta.11", unpublished="1.9.0-beta.12")

    problems = release_compose.verify_tag(
        _pinned("1.9.0-beta.10"), "1.9.0-beta.12", record
    )

    assert len(problems) == 2
    assert all(
        "is tagged '1.9.0-beta.10', expected the published release "
        "'1.9.0-beta.11'" in problem
        for problem in problems
    )
    # The message must name the window, not just the expected literal.
    assert all(
        "declares 1.9.0-beta.12 as the unpublished cut" in problem
        for problem in problems
    )


def test_tag_mode_without_a_record_keeps_the_strict_2208_rule(
    tmp_path: Path,
) -> None:
    """No record means no window: the tag version is mandatory (#2208)."""
    absent = tmp_path / "first-party-release.json"

    assert (
        release_compose.verify_tag(_pinned("1.9.0-beta.12"), "1.9.0-beta.12", absent)
        == []
    )

    problems = release_compose.verify_tag(
        _pinned("1.9.0-beta.11"), "1.9.0-beta.12", absent
    )
    assert len(problems) == 2
    assert all(
        "is tagged '1.9.0-beta.11', expected '1.9.0-beta.12'" in problem
        for problem in problems
    )
    assert not any("published release" in problem for problem in problems)


def test_tag_mode_without_a_declared_window_keeps_the_strict_2208_rule(
    tmp_path: Path,
) -> None:
    """A closed (`null`) window is the ordinary published state (#2208)."""
    record = _record(tmp_path, version="1.9.0-beta.12", unpublished=None)

    assert (
        release_compose.verify_tag(_pinned("1.9.0-beta.12"), "1.9.0-beta.12", record)
        == []
    )

    problems = release_compose.verify_tag(
        _pinned("1.9.0-beta.11"), "1.9.0-beta.12", record
    )
    assert len(problems) == 2
    assert all("expected '1.9.0-beta.12'" in problem for problem in problems)

    # A window for a different version does not widen this tag either.
    other = _record(tmp_path, version="1.9.0-beta.11", unpublished="1.9.0-beta.13")
    problems = release_compose.verify_tag(
        _pinned("1.9.0-beta.11"), "1.9.0-beta.12", other
    )
    assert len(problems) == 2
    assert all("expected '1.9.0-beta.12'" in problem for problem in problems)


def test_tag_mode_refuses_a_record_that_is_its_own_predecessor(
    tmp_path: Path,
) -> None:
    """A version recorded as both published and unpublished is no licence."""
    record = _record(
        tmp_path, version="1.9.0-beta.12", unpublished="1.9.0-beta.12"
    )

    # Even with pins that would pass, the invalid record fails the run ...
    problems = release_compose.verify_tag(
        _pinned("1.9.0-beta.12"), "1.9.0-beta.12", record
    )
    assert len(problems) == 1
    assert "both the published pin and the unpublished release" in problems[0]

    # ... and it is not reported as a usable window.
    expectation = release_compose.tag_expectation("1.9.0-beta.12", record)
    assert expectation.version == "1.9.0-beta.12"
    assert expectation.note == ""
    assert expectation.problems



def test_cli_check_passes_on_this_checkout(capsys: pytest.CaptureFixture[str]) -> None:
    assert release_compose.main(["check"]) == 0
    assert "OK" in capsys.readouterr().out


def test_cli_tag_mode_accepts_the_tag_of_the_current_version(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The CI step ``check --version "$EXPECTED"`` must pass for a real tag.

    Red before this fix: during a declared cut the pins name the published
    release while the tag names the cut, so a release tag failed its own gate
    (beta.11 needed three failed runs plus a manual dispatch).
    """
    version = (REPO_ROOT / "VERSION").read_text(encoding="utf-8").strip()

    assert release_compose.main(["check", "--version", version]) == 0
    assert "OK" in capsys.readouterr().out


def test_cli_tag_mode_still_rejects_an_unrelated_tag(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """#2208 stays strict: only the release the record sanctions may pass."""
    unrelated = "99.9.9-fake"

    assert release_compose.main(["check", "--version", unrelated]) == 1
    captured = capsys.readouterr()
    assert unrelated in captured.err
    assert "#2208" in captured.err



def test_cli_render_emits_the_fake_tag(capsys: pytest.CaptureFixture[str]) -> None:
    assert release_compose.main(["render", "--version", "9.9.9-fake"]) == 0
    rendered = capsys.readouterr().out
    tags = [tag for _, tag, _ in release_compose.references(rendered)]
    assert tags, "render emitted no first-party reference"
    assert set(tags) == {"9.9.9-fake"}
