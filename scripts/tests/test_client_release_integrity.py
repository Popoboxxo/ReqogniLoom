"""Offline guard: the client release tarballs ship with a checksum list.

``release-client-artifacts.yml`` builds four tarballs and attaches them to a
draft GitHub release. The container images published from the same repo carry
an SBOM, build provenance and a cosign signature; the tarballs carried nothing,
so a download could not be verified at all.

The workflow now generates ``SHA256SUMS`` over exactly the four
``release-assets/*.tar.gz`` files, uploads it with the same ``gh release``
call, and self-checks that every published tarball has a line and that
``sha256sum -c`` passes. No new action and no signing: ``sha256sum`` is part of
coreutils, and cosign/SLSA is a separate decision.

This module pins the three properties that keep that honest:

* a generation step writes ``SHA256SUMS`` over the tarballs and fails closed
  when the archive count is not the expected four,
* a verification step re-checks coverage and digests (``sha256sum -c``) and
  exits non-zero when anything is uncovered or mismatched,
* both run after the build and before the release upload, so the upload's
  ``release-assets/*`` glob actually carries the checksum file.

``test_android_release_gate.py`` is the only other module that references this
workflow, and it uses it purely as the ``release`` environment precedent -- so
the integrity assertions live here rather than in the Android gate module.
Wired into ``agent-templates-test`` in ``.github/workflows/ci.yml`` next to the
other two workflow guards.
"""

from __future__ import annotations

import re
from pathlib import Path

# scripts/tests/<file>.py -> parents[2] is the repository root.
REPO_ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = REPO_ROOT / ".github" / "workflows" / "release-client-artifacts.yml"

#: The four clients the release workflow builds; the count guard names them.
EXPECTED_TARBALLS = 4


def _job(name: str) -> str:
    lines = WORKFLOW.read_text(encoding="utf-8").splitlines()
    jobs_line = next((i for i, line in enumerate(lines) if line.rstrip() == "jobs:"), None)
    assert jobs_line is not None, "release-client-artifacts.yml has no `jobs:`"
    starts: list[tuple[int, str]] = []
    for index, line in enumerate(lines[jobs_line + 1 :], start=jobs_line + 1):
        match = re.match(r"^  ([A-Za-z0-9_-]+):\s*$", line)
        if match:
            starts.append((index, match.group(1)))
    for position, (start, job_name) in enumerate(starts):
        if job_name != name:
            continue
        end = starts[position + 1][0] if position + 1 < len(starts) else len(lines)
        return "\n".join(lines[start:end])
    raise AssertionError(f"job {name!r} missing (jobs: {[n for _, n in starts]})")


def _steps() -> list[str]:
    blocks: list[list[str]] = []
    for line in _job("release").splitlines():
        if line.startswith("      - "):
            blocks.append([line])
        elif blocks:
            blocks[-1].append(line)
    return ["\n".join(block) for block in blocks]


def _step_name(block: str) -> str:
    match = re.match(r'^      - name:\s*"?(?P<name>.*?)"?\s*(?:#.*)?$', block.splitlines()[0])
    return match.group("name").strip() if match else ""


def _index_of(predicate, description: str) -> int:
    matches = [i for i, step in enumerate(_steps()) if predicate(step)]
    assert len(matches) == 1, f"expected exactly one {description} step, got {len(matches)}"
    return matches[0]


def _is_generate(step: str) -> bool:
    """The writer: it redirects `sha256sum` into SHA256SUMS."""
    return "sha256sum" in step and "> SHA256SUMS" in step


def _is_build(step: str) -> bool:
    return "tar -czf" in step


def _is_verify(step: str) -> bool:
    return "sha256sum -c SHA256SUMS" in step


def _is_upload(step: str) -> bool:
    return "gh release upload" in step or "gh release create" in step


# ---------------------------------------------------------------------------
# The checksum list itself
# ---------------------------------------------------------------------------
def test_a_generation_step_writes_sha256sums_over_the_tarballs() -> None:
    index = _index_of(_is_generate, "SHA256SUMS generation")
    body = _steps()[index]
    assert "release-assets" in body or "cd release-assets" in body, (
        "the generation step must run over release-assets/"
    )
    assert "*.tar.gz" in body, (
        "the checksum list must be derived from the tarballs in the directory, "
        "not from a hand-written file list"
    )
    assert re.search(rf"-ne\s+{EXPECTED_TARBALLS}\b", body), (
        f"the generation step must refuse anything but the {EXPECTED_TARBALLS} "
        "client tarballs, so a stray archive cannot ship unlisted"
    )
    assert "exit 1" in body, "the count guard must fail closed"


def test_a_verification_step_checks_coverage_and_digests() -> None:
    body = _steps()[_index_of(_is_verify, "SHA256SUMS verification")]
    assert "SHA256SUMS" in body
    assert "sha256sum -c SHA256SUMS" in body, (
        "the self-check must actually verify the digests, not only the file list"
    )
    assert "exit 1" in body, "an uncovered tarball must fail closed"
    assert re.search(r"\*\.tar\.gz", body), (
        "the self-check must iterate the published tarballs, so a tarball added "
        "later cannot ship without a checksum line"
    )


def test_checksums_are_generated_after_the_build_and_before_the_upload() -> None:
    """Order is the whole point: uploads happen before any later step runs."""
    build = _index_of(_is_build, "tarball build")
    generate = _index_of(_is_generate, "SHA256SUMS generation")
    verify = _index_of(_is_verify, "SHA256SUMS verification")
    upload = _index_of(_is_upload, "release upload")
    assert build < generate < verify < upload, (
        "expected build < generate < verify < upload, got "
        f"{build} < {generate} < {verify} < {upload}"
    )


def test_the_upload_glob_carries_the_checksum_file() -> None:
    """`gh release upload release-assets/*` must include SHA256SUMS."""
    upload = _steps()[_index_of(_is_upload, "release upload")]
    assert "release-assets/*" in upload, (
        "the upload must glob the whole release-assets directory so SHA256SUMS "
        "is attached with the tarballs; an explicit tarball list would drop it"
    )


def test_no_signing_tooling_is_pulled_in_by_the_checksum_step() -> None:
    """cosign/SLSA is a separate decision; the step stays coreutils-only."""
    generate = _steps()[_index_of(_is_generate, "SHA256SUMS generation")]
    verify = _steps()[_index_of(_is_verify, "SHA256SUMS verification")]
    for body in (generate, verify):
        for forbidden in ("cosign", "slsa", "sigstore", "gpg"):
            assert forbidden not in body.lower(), (
                f"the checksum steps must stay dependency-free, found {forbidden!r}"
            )
