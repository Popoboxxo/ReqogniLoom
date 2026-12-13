"""Offline guard: a workflow job that can write must pass a reviewer gate.

``environment: <name>`` alone is NOT a gate. Environment protection lives in
Repository Settings, not in git, so a fresh fork/clone (or an environment whose
``required_reviewers`` rule was deleted) auto-approves every job that names it.
``docker-publish.yml``, ``deploy-staging.yml`` and ``android-release.yml``
therefore each run a preflight that FAILS CLOSED unless the environment really
carries a ``required_reviewers`` protection rule. The four client-publish
workflows (``publish-npm.yml``, ``publish-marketplace.yml``,
``publish-mcp-registry.yml``, ``release-client-artifacts.yml``) declared
``environment: release`` with no such proof, so a deleted rule would have let
them publish silently.

This module scans every file in ``.github/workflows/`` and pins two properties
for every job that carries a write scope (``contents``, ``id-token``,
``packages``, ``actions``):

* the job declares an ``environment:`` (the approval surface), and
* the job's FIRST step is a fail-closed ``required_reviewers`` preflight using
  the established ``gh api .../environments/<name>`` mechanism -- the same
  wording and shape as ``docker-publish.yml``, ``deploy-staging.yml`` and
  ``android-release.yml``. A bespoke second mechanism is a finding, not a fix.

Job-level ``permissions:`` overrides the workflow-level block (GitHub
semantics), so the effective scopes are resolved the same way: a job with its
own block is judged on that block only.

Legitimate exceptions live in ``ALLOWLIST`` as ``(file, job)`` entries with a
written reason -- never a blanket skip. An entry that no longer describes a
write-capable job fails, so the list cannot rot into a permanent exemption.

Mirrors ``scripts/tests/test_android_release_gate.py``: stdlib only, reads the
repo as text, and is wired explicitly into ``agent-templates-test`` in
``.github/workflows/ci.yml``.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

# scripts/tests/<file>.py -> parents[2] is the repository root.
REPO_ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = REPO_ROOT / ".github" / "workflows"

#: The token scopes that make a job able to publish, push or sign something.
WRITE_SCOPES = ("contents", "id-token", "packages", "actions")


@dataclass(frozen=True)
class Allowance:
    """One documented exception: a write-capable job that needs no new gate."""

    filename: str
    job: str
    reason: str
    #: The file must still carry a fail-closed preflight somewhere, so the
    #: exception never means "this workflow has no gate at all".
    gate_elsewhere_in_file: bool = True


ALLOWLIST: tuple[Allowance, ...] = (
    Allowance(
        filename="docker-publish.yml",
        job="build-and-push",
        reason=(
            "The reviewer gate is the separate `staging-gate` job this job "
            "`needs:`. Moving `environment:` onto build-and-push would put the "
            "`packages: write` / `id-token: write` scopes on the approval "
            "surface, which is exactly what docker-publish.yml's own inline "
            "guard forbids (least privilege: the gate job is read-only). The "
            "file carries the fail-closed preflight in staging-gate."
        ),
    ),
    Allowance(
        filename="pages.yml",
        job="deploy",
        reason=(
            "`github-pages` is a GitHub-managed environment created for Pages "
            "deployments: a user cannot add a `required_reviewers` rule to it, "
            "so a required_reviewers preflight would fail closed forever. Its "
            "protection is the Pages deployment/branch policy. `id-token: write` "
            "is the Pages OIDC exchange, not a registry credential, and the job "
            "publishes the static marketing site only."
        ),
        gate_elsewhere_in_file=False,
    ),
)


def _workflow_files() -> list[Path]:
    return sorted(WORKFLOWS.glob("*.yml")) + sorted(WORKFLOWS.glob("*.yaml"))


def _indented_block(lines: list[str], start: int, indent: int) -> list[str]:
    """Lines after ``lines[start]`` that are blank or indented deeper."""
    block: list[str] = []
    for line in lines[start + 1 :]:
        if line.strip() and len(line) - len(line.lstrip()) <= indent:
            break
        block.append(line)
    return block


def _jobs(text: str) -> dict[str, str]:
    """Return ``{job name: job block}`` for every job under ``jobs:``.

    Only keys after the top-level ``jobs:`` line count: the ``on:`` block's
    ``push:`` / ``workflow_dispatch:`` entries are indented the same way and
    must not be mistaken for jobs.
    """
    lines = text.splitlines()
    jobs_line = next((i for i, line in enumerate(lines) if line.rstrip() == "jobs:"), None)
    assert jobs_line is not None, "workflow has no top-level `jobs:`"
    starts: list[tuple[int, str]] = []
    for index, line in enumerate(lines[jobs_line + 1 :], start=jobs_line + 1):
        match = re.match(r"^  ([A-Za-z0-9_-]+):\s*$", line)
        if match:
            starts.append((index, match.group(1)))
    jobs: dict[str, str] = {}
    for position, (start, name) in enumerate(starts):
        end = starts[position + 1][0] if position + 1 < len(starts) else len(lines)
        jobs[name] = "\n".join(lines[start:end])
    return jobs


def _parse_scopes(block: list[str]) -> dict[str, str]:
    """``{scope: level}`` from the lines of a ``permissions:`` block."""
    scopes: dict[str, str] = {}
    for line in block:
        match = re.match(r"\s+([A-Za-z0-9_-]+):\s*([A-Za-z-]+)\s*(?:#.*)?$", line)
        if match:
            scopes[match.group(1)] = match.group(2)
    return scopes


def _assert_block_style_permissions(text: str, filename: str) -> None:
    """Flow-style ``permissions: {contents: write}`` would slip past the parser.

    A guard that silently reads "no write scope" from a shape it cannot parse is
    worse than no guard, so the one alternative shape GitHub accepts is rejected
    by name.
    """
    for line in text.splitlines():
        match = re.match(r"^(\s*)permissions:\s*(.*)$", line)
        if not match:
            continue
        inline = match.group(2).strip()
        if inline and not inline.startswith("#"):
            raise AssertionError(
                f"{filename}: flow-style `permissions:` is not supported by this "
                "scanner -- expand the block onto its own lines so the job-level "
                f"write scopes are actually visible ({line.strip()})"
            )


def _workflow_scopes(text: str) -> dict[str, str]:
    lines = text.splitlines()
    for index, line in enumerate(lines):
        if line.rstrip() == "permissions:":
            return _parse_scopes(_indented_block(lines, index, 0))
    return {}


def _job_scopes(job: str) -> dict[str, str] | None:
    """The job's own ``permissions:`` block, or ``None`` when it inherits."""
    lines = job.splitlines()
    for index, line in enumerate(lines):
        if line.rstrip() == "    permissions:":
            return _parse_scopes(_indented_block(lines, index, 4))
    return None


def _writing_scopes(scopes: dict[str, str]) -> list[str]:
    return sorted(scope for scope in WRITE_SCOPES if scopes.get(scope) == "write")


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


def _is_fail_closed_preflight(block: str) -> bool:
    """The established mechanism, pinned by shape rather than by step title."""
    return all(
        needle in block
        for needle in (
            "gh api",
            "/environments/",
            ".protection_rules",
            "required_reviewers",
            '!= "true"',
            "exit 1",
        )
    )


def _allowance(filename: str, job: str) -> Allowance | None:
    return next(
        (
            entry
            for entry in ALLOWLIST
            if entry.filename == filename and entry.job == job
        ),
        None,
    )


def _write_capable_jobs() -> list[tuple[str, str, dict[str, str], list[str]]]:
    """``(filename, job, effective scopes, write scopes)`` for every writer."""
    found: list[tuple[str, str, dict[str, str], list[str]]] = []
    for path in _workflow_files():
        text = path.read_text(encoding="utf-8")
        _assert_block_style_permissions(text, path.name)
        inherited = _workflow_scopes(text)
        for name, job in _jobs(text).items():
            scopes = _job_scopes(job)
            effective = inherited if scopes is None else scopes
            writes = _writing_scopes(effective)
            if writes:
                found.append((path.name, name, effective, writes))
    assert found, "no write-capable job found — the scanner is broken, not the repo"
    return found


# ---------------------------------------------------------------------------
# The gate itself
# ---------------------------------------------------------------------------
def test_every_write_capable_job_is_environment_gated() -> None:
    """A write scope without an approval surface publishes unapproved material."""
    ungated: list[str] = []
    for filename, job, _scopes, writes in _write_capable_jobs():
        if _allowance(filename, job) is not None:
            continue
        text = (WORKFLOWS / filename).read_text(encoding="utf-8")
        if not re.search(r"(?m)^    environment:\s*(\S.*)?$", _jobs(text)[job]):
            ungated.append(f"{filename}:{job} ({', '.join(s + ': write' for s in writes)})")
    assert not ungated, (
        "these jobs can write but declare no `environment:`: "
        f"{ungated}. Add the approval surface, or an ALLOWLIST entry with a "
        "written reason."
    )


def test_every_gated_job_runs_a_fail_closed_preflight_first() -> None:
    """`environment:` alone auto-approves on any clone without the rule."""
    problems: list[str] = []
    for filename, job, _scopes, _writes in _write_capable_jobs():
        if _allowance(filename, job) is not None:
            continue
        steps = _steps(_jobs((WORKFLOWS / filename).read_text(encoding="utf-8"))[job])
        if not steps:
            problems.append(f"{filename}:{job} has no steps")
            continue
        first = steps[0]
        if not _is_fail_closed_preflight(first):
            problems.append(
                f"{filename}:{job} first step {_step_name(first)!r} is not a "
                "fail-closed required_reviewers preflight"
            )
        elif "preflight" not in _step_name(first).lower():
            problems.append(
                f"{filename}:{job} first step {_step_name(first)!r} looks like the "
                "preflight but is not named like one"
            )
    assert not problems, (
        "write-capable jobs must run the established gh-api required_reviewers "
        "preflight as their FIRST step: " + "; ".join(problems)
    )


def test_allowlist_entries_are_documented_and_still_needed() -> None:
    """No blanket skip, and no exemption that outlives its reason."""
    problems: list[str] = []
    for entry in ALLOWLIST:
        if len(entry.reason.strip()) < 80:
            problems.append(f"{entry.filename}:{entry.job} reason is too thin to audit")
        writers = {
            job
            for filename, job, _scopes, _writes in _write_capable_jobs()
            if filename == entry.filename
        }
        if entry.job not in writers:
            problems.append(
                f"{entry.filename}:{entry.job} is allowlisted but no longer "
                "write-capable — drop the stale entry"
            )
        if entry.gate_elsewhere_in_file:
            text = (WORKFLOWS / entry.filename).read_text(encoding="utf-8")
            if not any(_is_fail_closed_preflight(step) for step in _all_steps(text)):
                problems.append(
                    f"{entry.filename} is exempt only because its gate lives "
                    "elsewhere in the file, but no fail-closed preflight exists"
                )
    assert not problems, "; ".join(problems)


def _all_steps(text: str) -> list[str]:
    steps: list[str] = []
    for job in _jobs(text).values():
        steps.extend(_steps(job))
    return steps


def test_the_release_publish_workflows_are_gated_on_the_shared_environment() -> None:
    """The four client-publish workflows gate on `release`, not per-target names.

    A second environment name would need its own protection rules and would
    drift away from the one that is actually protected.
    """
    gated = (
        "publish-npm.yml",
        "publish-marketplace.yml",
        "publish-mcp-registry.yml",
        "release-client-artifacts.yml",
    )
    for filename in gated:
        text = (WORKFLOWS / filename).read_text(encoding="utf-8")
        assert re.search(r"(?m)^\s+environment:\s*release\s*$", text), (
            f"{filename} no longer gates on `environment: release`"
        )
        assert any(_is_fail_closed_preflight(step) for step in _all_steps(text)), (
            f"{filename} carries no fail-closed required_reviewers preflight"
        )
