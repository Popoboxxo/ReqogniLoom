"""#2134: the dev/minimal/wipe Compose project name is pinned.

#1387 hardened the test stack with a `-p`; the dev, minimal and wipe stacks
still inherited their project name from `COMPOSE_PROJECT_NAME` (process env or
`.env`) or the checkout directory's basename. An exported
``COMPOSE_PROJECT_NAME`` therefore re-pointed `make up`, `make minimal` **and**
`make wipe` at another project — and `make wipe` is `down -v`, so it deleted
that other stack's volumes.

`-p` is the only Compose precedence level above ``COMPOSE_PROJECT_NAME``, so it
is what the Makefile pins. The three ``deploy/`` files additionally declare a
``name:`` fallback, so a direct ``docker compose -f deploy/...`` call without
the Makefile cannot fall back to the directory basename either.

The Docker-dependent test is skipped where Docker is unavailable; the static
assertions keep guarding the wiring there. The negative control (no `-p`) proves
the test would catch a regression instead of passing vacuously.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import NamedTuple

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
MAKEFILE = REPO_ROOT / "Makefile"

#: The three Makefile variables that address the dev/minimal/wipe stack.
PINNED_VARIABLES = ("DEV_COMPOSE", "MINIMAL_COMPOSE", "WIPE_COMPOSE")


def _makefile_text() -> str:
    return MAKEFILE.read_text(encoding="utf-8")


def _variable(name: str) -> str:
    match = re.search(rf"^{name}\s*:?=\s*(?P<value>.+)$", _makefile_text(), re.MULTILINE)
    assert match is not None, f"{name} is not defined in the Makefile"
    return match.group("value").strip()


def _dev_project() -> str:
    match = re.search(
        r"^DEV_PROJECT\s*\?=\s*(?P<value>\S+)\s*$", _makefile_text(), re.MULTILINE
    )
    assert match is not None, "DEV_PROJECT ?= <name> is missing from the Makefile"
    return match.group("value")


class _ComposeLoader(yaml.SafeLoader):
    """SafeLoader that understands Compose's `!override`/`!reset` merge tags."""


def _construct_any_tag(loader: _ComposeLoader, tag_suffix: str, node: yaml.Node):
    """Return the node's plain value — the merge tag does not affect `name:`."""
    if isinstance(node, yaml.SequenceNode):
        return loader.construct_sequence(node, deep=True)
    if isinstance(node, yaml.MappingNode):
        return loader.construct_mapping(node, deep=True)
    return loader.construct_scalar(node)  # type: ignore[arg-type]


_ComposeLoader.add_multi_constructor("!", _construct_any_tag)


def _load_compose(relative_path: str) -> dict:
    text = (REPO_ROOT / relative_path).read_text(encoding="utf-8")
    document = yaml.load(text, Loader=_ComposeLoader)  # noqa: S506 - SafeLoader subclass
    assert isinstance(document, dict), f"{relative_path}: expected a mapping"
    return document


def test_makefile_pins_dash_p_for_dev_minimal_and_wipe() -> None:
    for name in PINNED_VARIABLES:
        value = _variable(name)
        assert "-p $(DEV_PROJECT)" in value, (
            f"{name} does not pass `-p $(DEV_PROJECT)`; COMPOSE_PROJECT_NAME from "
            f"the environment would re-point it: {value}"
        )


def test_dev_project_default_is_a_literal_not_the_environment() -> None:
    project = _dev_project()
    assert project == "reqogniloom"
    assert "COMPOSE_PROJECT_NAME" not in project, (
        "the pinned project name must not derive from COMPOSE_PROJECT_NAME — "
        "that is the variable it has to outrank"
    )
    # `?=` keeps a deliberate override possible (second checkout, CI sandbox).
    match = re.search(r"^DEV_PROJECT\s*(\?|\+|:)?=", _makefile_text(), re.MULTILINE)
    assert match is not None and match.group(1) == "?", (
        "DEV_PROJECT must use `?=` so an explicit override stays possible"
    )


@pytest.mark.parametrize(
    "relative_path",
    [
        "deploy/docker-compose.yml",
        "deploy/docker-compose.override.yml",
        "deploy/docker-compose.minimal.yml",
    ],
)
def test_deploy_compose_files_declare_the_fallback_name(relative_path: str) -> None:
    document = _load_compose(relative_path)
    assert document.get("name") == _dev_project(), (
        f"{relative_path} has no `name: {_dev_project()}` fallback; a direct "
        "`docker compose -f` call would use the checkout directory's basename"
    )


@pytest.mark.parametrize("target", ["up", "minimal", "wipe"])
def test_make_dry_run_keeps_the_pin_with_the_variable_exported(target: str) -> None:
    """`make -n` must expand `-p reqogniloom` even with COMPOSE_PROJECT_NAME set."""
    make = shutil.which("make")
    if make is None:
        pytest.skip("make is not installed")

    env = {**os.environ, "COMPOSE_PROJECT_NAME": "eviscerate"}
    result = subprocess.run(
        [make, "--no-print-directory", "-n", target],
        cwd=REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )

    assert result.returncode == 0, result.stderr
    assert f"-p {_dev_project()}" in result.stdout, (
        f"`make -n {target}` does not pin the project name:\n{result.stdout}"
    )


class _ComposeProject(NamedTuple):
    """Throwaway project directory: interpolation values + the service env file."""

    env_file: Path
    directory: Path


def _compose_config(
    compose_files: list[str],
    *,
    pin: str | None,
    project: _ComposeProject,
) -> dict:
    command = ["docker", "compose", "--env-file", str(project.env_file)]
    if pin is not None:
        command += ["-p", pin]
    # Absolute paths: the assertions must run against THIS repository's real
    # deploy files, not against a copy staged next to the throwaway directory.
    for compose_file in compose_files:
        command += ["-f", str(REPO_ROOT / compose_file)]
    command += [
        "--project-directory",
        str(project.directory),
        "config",
        "--format",
        "json",
    ]
    result = subprocess.run(
        command,
        cwd=REPO_ROOT,
        env={**os.environ, "COMPOSE_PROJECT_NAME": "eviscerate"},
        capture_output=True,
        text=True,
        timeout=180,
    )
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


@pytest.fixture
def compose_project(tmp_path: Path) -> _ComposeProject:
    """Throwaway project directory standing in for the checkout root.

    The deploy files read configuration through a service-level ``env_file: .env``,
    which Compose resolves against the PROJECT directory and refuses to resolve at
    all when the file is absent ("env file .../.env not found"). A fresh clone — and
    every CI runner — has no ``.env`` (it is git-ignored and holds real secrets), so
    a test that ran with ``--project-directory .`` passed only on a machine where a
    developer happened to have one. The throwaway directory supplies both the
    ``.env`` the services load and the values the ``:?`` interpolations demand; the
    compose files themselves stay the real ones (absolute ``-f`` paths).
    """
    (tmp_path / ".env").write_text("COMPOSE_TEST_PLACEHOLDER=ci\n", encoding="utf-8")
    env_file = tmp_path / "compose.env"
    env_file.write_text(
        "SECRET_KEY=ci\n"
        "DB_PASSWORD=ci\n"
        "DB_APP_PASSWORD=ci\n"
        "HONCHO_DB_PASSWORD=ci\n"
        "REQOGNILOOM_VERSION=0.0.0\n"
        f"BACKUP_OFFHOST_DIR={tmp_path.as_posix()}/offhost\n",
        encoding="utf-8",
    )
    return _ComposeProject(env_file=env_file, directory=tmp_path)


@pytest.mark.parametrize(
    ("compose_files", "label"),
    [
        (["deploy/docker-compose.yml", "deploy/docker-compose.override.yml"], "dev"),
        (["deploy/docker-compose.minimal.yml"], "minimal"),
        (["deploy/docker-compose.yml", "deploy/docker-compose.offhost.yml"], "wipe"),
    ],
)
def test_compose_resolves_the_pinned_name_over_the_environment(
    compose_files: list[str], label: str, compose_project: _ComposeProject
) -> None:
    """`-p` outranks an exported COMPOSE_PROJECT_NAME (the #2134 blast radius)."""
    if shutil.which("docker") is None:
        pytest.skip("docker is not installed")

    project = _dev_project()
    config = _compose_config(compose_files, pin=project, project=compose_project)

    assert config["name"] == project, (
        f"{label}: -p {project} did not pin the project name, got {config['name']!r}"
    )
    # The dev override names its locally built images after the resolved project;
    # a pin that only fixed `name` would leave them pointing at another project.
    if label == "dev":
        assert config["services"]["backend"]["image"] == f"{project}-backend:dev"


def test_without_the_pin_the_environment_wins(
    compose_project: _ComposeProject,
) -> None:
    """Negative control: proves the assertion above can fail (#2134)."""
    if shutil.which("docker") is None:
        pytest.skip("docker is not installed")

    config = _compose_config(
        ["deploy/docker-compose.yml", "deploy/docker-compose.override.yml"],
        pin=None,
        project=compose_project,
    )

    assert config["name"] == "eviscerate"
    assert config["services"]["backend"]["image"] == "eviscerate-backend:dev"
