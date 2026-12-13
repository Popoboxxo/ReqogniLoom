"""Offline guards for the Android release approval gate.

``android-release.yml`` is the release path, not a PR check: a ``v*`` tag push
builds the signed APK and attaches it to the tag's GitHub release with
``contents: write``. It used to run with no ``environment:`` at all, while the
very same tag push publishes the container images behind a reviewer gate
(``docker-publish.yml``, ``staging-gate``) -- one tag, two artifacts, an
approval for only one of them.

Pins four properties so none of them can quietly disappear:

* ``release-apks`` declares job-level ``environment: release``. That is the
  repo's release-publish environment (``release-client-artifacts.yml``,
  ``publish-npm.yml``, ``publish-marketplace.yml``,
  ``publish-mcp-registry.yml``), not a new per-target environment: a second
  name would need its own protection rules and would drift away from the one
  that is actually protected.
* The gate is fail-closed. ``environment:`` alone is not a gate -- protection
  lives in repo settings, not in git, so a fresh fork/clone auto-approves --
  hence a preflight refuses to continue unless ``release`` really carries a
  ``required_reviewers`` rule. Same ``gh api .../environments/<name>``
  mechanism as ``docker-publish.yml`` and ``deploy-staging.yml``; this module
  pins that mechanism rather than letting a bespoke check replace it.
* The preflight is the first step, so no build or release work starts before
  the gate has run.
* Adding the gate did not widen the scopes: the workflow level stays
  ``contents: read`` and ``contents: write`` stays on the job. ``actions: read``
  is the one added scope, required by the environments API the preflight reads.

Mirrors ``scripts/tests/test_security_scan_config_guard.py``: stdlib only, reads
the repo as text, and is wired explicitly into ``agent-templates-test`` in
``.github/workflows/ci.yml``.
"""

from __future__ import annotations

import re
from pathlib import Path

# scripts/tests/<file>.py -> parents[2] is the repository root.
REPO_ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = REPO_ROOT / ".github" / "workflows"
ANDROID_RELEASE = WORKFLOWS / "android-release.yml"

# The workflows that publish a release artifact or registry entry and therefore
# carry the repo's release-publish approval environment.
RELEASE_PUBLISH_WORKFLOWS = (
    "release-client-artifacts.yml",
    "publish-npm.yml",
    "publish-marketplace.yml",
    "publish-mcp-registry.yml",
)


def _jobs() -> dict[str, str]:
    """Return ``{job name: job block}`` for every job under ``jobs:``.

    Only keys after the top-level ``jobs:`` line count: the ``on:`` block's
    ``push:`` / ``workflow_dispatch:`` entries are indented the same way and
    must not be mistaken for jobs.
    """
    lines = ANDROID_RELEASE.read_text(encoding="utf-8").splitlines()
    jobs_line = next((i for i, line in enumerate(lines) if line.rstrip() == "jobs:"), None)
    assert jobs_line is not None, "android-release.yml has no top-level `jobs:`"
    starts: list[tuple[int, str]] = []
    for index, line in enumerate(lines[jobs_line + 1 :], start=jobs_line + 1):
        match = re.match(r"^  ([A-Za-z0-9_-]+):\s*$", line)
        if match:
            starts.append((index, match.group(1)))
    assert starts, "android-release.yml declares no job"
    jobs: dict[str, str] = {}
    for position, (start, name) in enumerate(starts):
        end = starts[position + 1][0] if position + 1 < len(starts) else len(lines)
        jobs[name] = "\n".join(lines[start:end])
    return jobs


def _steps(job: str) -> list[str]:
    """Return each step of a job as its own block (a step starts at ``- ``)."""
    blocks: list[list[str]] = []
    for line in job.splitlines():
        if line.startswith("      - "):
            blocks.append([line])
        elif blocks:
            blocks[-1].append(line)
    return ["\n".join(block) for block in blocks]


def _step_name(block: str) -> str:
    match = re.match(r'^      - name:\s*"?(?P<name>.*?)"?\s*(?:#.*)?$', block.splitlines()[0])
    return match.group("name").strip() if match else ""


def _release_job() -> str:
    jobs = _jobs()
    assert "release-apks" in jobs, f"release-apks job missing (jobs: {list(jobs)})"
    return jobs["release-apks"]


def _preflight(job: str) -> str:
    matches = [block for block in _steps(job) if "preflight" in _step_name(block).lower()]
    assert len(matches) == 1, (
        "expected exactly one release preflight step, got "
        f"{[_step_name(block) for block in matches]}"
    )
    return matches[0]


# ---------------------------------------------------------------------------
# The approval gate itself
# ---------------------------------------------------------------------------
def test_release_job_declares_the_release_environment() -> None:
    """A tag push must not ship an unapproved APK next to an approved image."""
    job = _release_job()
    assert re.search(r"(?m)^    environment:\s*release\s*$", job), (
        "release-apks must declare job-level `environment: release`; the same "
        "`v*` tag publishes the container images behind docker-publish.yml's "
        "reviewer gate, and the signed APK reaches a public release"
    )


def test_preflight_fails_closed_on_an_unprotected_environment() -> None:
    """`environment:` alone is not a gate -- the preflight must enforce it."""
    body = _preflight(_release_job())
    for needle in (
        "gh api",
        "environments/release",
        ".protection_rules",
        "required_reviewers",
        '!= "true"',
        "exit 1",
    ):
        assert needle in body, f"release preflight lost {needle!r}"
    assert "secrets.GITHUB_TOKEN" in body, (
        "the preflight must read the environments API with GITHUB_TOKEN"
    )


def test_preflight_runs_before_any_build_step() -> None:
    """No checkout, build or release write may precede the gate check."""
    steps = _steps(_release_job())
    assert steps, "release-apks has no steps"
    assert "preflight" in _step_name(steps[0]).lower(), (
        f"the release preflight must be the first step, found {_step_name(steps[0])!r}"
    )


def test_every_release_writing_job_is_gated() -> None:
    """A second writing job added later must not bypass the gate."""
    for name, job in _jobs().items():
        if re.search(r"(?m)^\s*contents:\s*write\b", job):
            assert re.search(r"(?m)^    environment:\s*\S", job), (
                f"job {name!r} writes to the release without an environment gate"
            )


# ---------------------------------------------------------------------------
# Scope discipline -- the gate must not cost least privilege
# ---------------------------------------------------------------------------
def test_gate_did_not_widen_the_workflow_scopes() -> None:
    text = ANDROID_RELEASE.read_text(encoding="utf-8")
    workflow_permissions = re.search(r"(?ms)^permissions:\s*\n(?P<body>.*?)(?=^jobs:|\Z)", text)
    assert workflow_permissions, "workflow-level permissions block missing"
    body = workflow_permissions.group("body")
    assert "contents: read" in body, "workflow-level permissions lost `contents: read`"
    assert not re.search(r"(?m)^\s*[A-Za-z_][\w-]*:\s*write\b", body), (
        "workflow-level permissions must stay read-only; the write scope belongs "
        "to the gated job"
    )

    job_permissions = re.search(
        r"(?ms)^    permissions:\s*\n(?P<body>.*?)(?=^    [A-Za-z_]|\Z)", _release_job()
    )
    assert job_permissions, "release-apks has no job-level permissions block"
    job_body = job_permissions.group("body")
    assert re.search(r"(?m)^\s*contents:\s*write\b", job_body), (
        "release-apks lost the `contents: write` scope it needs to attach assets"
    )
    assert re.search(r"(?m)^\s*actions:\s*read\b", job_body), (
        "the preflight reads GET /repos/{owner}/{repo}/environments/{name}, which "
        "needs `actions: read` on a private repo; without it the gate 403s"
    )


def test_environment_name_matches_the_release_publish_precedent() -> None:
    """One protected environment for release writes, not one per artifact."""
    match = re.search(r"(?m)^    environment:\s*(?:name:\s*)?(?P<name>[A-Za-z0-9_.-]+)\s*$", _release_job())
    assert match, "release-apks declares no environment"
    name = match.group("name")

    adopters: list[str] = []
    for filename in RELEASE_PUBLISH_WORKFLOWS:
        text = (WORKFLOWS / filename).read_text(encoding="utf-8")
        declared = set(
            re.findall(r"(?m)^\s+environment:\s*(?:name:\s*)?([A-Za-z0-9_.-]+)\s*$", text)
        )
        if name in declared:
            adopters.append(filename)

    assert len(adopters) >= 2, (
        f"environment {name!r} is not the repo's release-publish environment "
        f"(only {adopters} of {list(RELEASE_PUBLISH_WORKFLOWS)} use it); a "
        "per-target environment needs its own protection rules and would drift "
        "away from the protected one"
    )
