"""Tests for the release version bump (issues #1349 / #1353).

The bump must reach *every* carrier, including the four hand-maintained Hermes
desktop-plugin files, and must repair a carrier that is already stale. It also
re-renders the client docs (checked separately by ``render.py --check``).
"""
from __future__ import annotations

import importlib.util
import json
import re
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
_SCRIPT_PATH = REPO_ROOT / "scripts" / "bump_version.py"


def _load_bump():
    spec = importlib.util.spec_from_file_location("reqlo_bump_version", _SCRIPT_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


bump = _load_bump()


def _set_pointer(data: object, pointer: tuple[object, ...], value: str) -> None:
    current = data
    for index, key in enumerate(pointer[:-1]):
        following = pointer[index + 1]
        if isinstance(key, int):
            while len(current) <= key:  # type: ignore[arg-type]
                current.append({} if not isinstance(following, int) else [])  # type: ignore[attr-defined]
            current = current[key]  # type: ignore[index]
        else:
            if key not in current:  # type: ignore[operator]
                current[key] = [] if isinstance(following, int) else {}  # type: ignore[index]
            current = current[key]  # type: ignore[index]
    current[pointer[-1]] = value  # type: ignore[index]


def _write_fixture_tree(root: Path, version: str = "1.0.0") -> None:
    (root / "VERSION").write_text(f"{version}\n", encoding="utf-8")

    per_file: dict[str, dict] = {}
    for loc in bump.VERSION_COUPLED:
        data = per_file.setdefault(loc.path, {})
        _set_pointer(data, loc.pointer, version)
    for rel_path, data in per_file.items():
        target = root / rel_path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")

    (root / ".env.example").write_text(
        f"# {version}; keep REQOGNILOOM_VERSION in step with the release you deploy.\n"
        f"REQOGNILOOM_VERSION={version}\n",
        encoding="utf-8",
    )
    for rel_path in ("deploy/docker-compose.yml", "deploy/docker-compose.minimal.yml"):
        target = root / rel_path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(
            f"image: x:${{REQOGNILOOM_VERSION:-{version}}}\n", encoding="utf-8"
        )
    (root / "site").mkdir(parents=True, exist_ok=True)
    (root / "site/index.html").write_text(
        f'<span class="badge badge--info">v{version}</span>\n'
        f'<span class="mono">{version}</span>\n',
        encoding="utf-8",
    )
    for rel_path, text in (
        ("docs/CODEBASE_OVERVIEW.md", f"Stand `v{version}`\n"),
        ("docs/api/MCP-SURFACE.md", f"| Version | `v{version}` (`VERSION`, `{version}`) |\n"),
        ("systemagents/reqogniloom-operator.md", f"as of `v{version}`\n"),
    ):
        target = root / rel_path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")


def test_bump_reaches_every_carrier(tmp_path: Path) -> None:
    _write_fixture_tree(tmp_path)
    changes = bump.apply_bumps(tmp_path, "2.0.0")
    changed_paths = {rel_path for rel_path, _ in changes}

    assert (tmp_path / "VERSION").read_text(encoding="utf-8").strip() == "2.0.0"
    for loc in bump.VERSION_COUPLED:
        assert loc.path in changed_paths, f"carrier never bumped: {loc.path}"
        data = json.loads((tmp_path / loc.path).read_text(encoding="utf-8"))
        value = data
        for key in loc.pointer:
            value = value[key]
        assert value == "2.0.0", f"{loc.path} {loc.pointer} still {value!r}"

    env = (tmp_path / ".env.example").read_text(encoding="utf-8")
    assert "1.0.0" not in env
    assert "REQOGNILOOM_VERSION=2.0.0" in env
    compose = (tmp_path / "deploy/docker-compose.yml").read_text(encoding="utf-8")
    assert "${REQOGNILOOM_VERSION:-2.0.0}" in compose


def test_bump_keeps_pins_on_the_published_release(tmp_path: Path) -> None:
    """#2135: a cut must not point the pins at a tag whose images do not exist.

    The compose tag is only a label and the digest decides the bytes, so the
    cut keeps ``REQOGNILOOM_VERSION`` and the compose defaults on the recorded
    published release and declares the new version as ``unpublished_version``.
    """
    _write_fixture_tree(tmp_path)
    record = tmp_path / "deploy/first-party-release.json"
    record.write_text(
        json.dumps(
            {
                "_comment": ["contract"],
                "version": "1.0.0",
                "unpublished_version": None,
                "images": {
                    "reqogniloom-backend": "sha256:" + "a" * 64,
                    "reqogniloom-frontend": "sha256:" + "b" * 64,
                },
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )

    changes = bump.apply_bumps(tmp_path, "2.0.0")

    env = (tmp_path / ".env.example").read_text(encoding="utf-8")
    # The informational header names the cut, the active pin stays published.
    assert "# 2.0.0; keep REQOGNILOOM_VERSION" in env
    assert "REQOGNILOOM_VERSION=1.0.0" in env
    compose = (tmp_path / "deploy/docker-compose.yml").read_text(encoding="utf-8")
    assert "${REQOGNILOOM_VERSION:-1.0.0}" in compose

    data = json.loads(record.read_text(encoding="utf-8"))
    assert data["version"] == "1.0.0"
    assert data["unpublished_version"] == "2.0.0"
    assert data["images"]["reqogniloom-backend"] == "sha256:" + "a" * 64
    assert "deploy/first-party-release.json" in {rel for rel, _ in changes}


def test_bump_to_the_published_version_clears_the_exemption(tmp_path: Path) -> None:
    """Re-cutting the already published version leaves no dangling exemption."""
    _write_fixture_tree(tmp_path)
    record = tmp_path / "deploy/first-party-release.json"
    record.write_text(
        json.dumps(
            {
                "version": "1.0.0",
                "unpublished_version": "2.0.0",
                "images": {},
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )

    bump.apply_bumps(tmp_path, "1.0.0")

    data = json.loads(record.read_text(encoding="utf-8"))
    assert data["unpublished_version"] is None


def test_bump_repairs_a_stale_hermes_carrier(tmp_path: Path) -> None:
    _write_fixture_tree(tmp_path)
    stale = tmp_path / "integrations/hermes-plugin/reqogniloom/hermes-plugin.json"
    data = json.loads(stale.read_text(encoding="utf-8"))
    data["version"] = "0.9.0"
    stale.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")

    bump.apply_bumps(tmp_path, "2.0.0")

    assert json.loads(stale.read_text(encoding="utf-8"))["version"] == "2.0.0"


def test_second_bump_is_a_no_op(tmp_path: Path) -> None:
    _write_fixture_tree(tmp_path)
    bump.apply_bumps(tmp_path, "2.0.0")
    assert bump.apply_bumps(tmp_path, "2.0.0") == []


def test_invalid_version_is_refused(tmp_path: Path) -> None:
    _write_fixture_tree(tmp_path)
    for invalid in ("2.0", "v2.0.0", "latest"):
        try:
            bump.apply_bumps(tmp_path, invalid)
        except bump.BumpError:
            continue
        raise AssertionError(f"accepted invalid version {invalid!r}")


def test_refuses_to_bump_on_main(tmp_path: Path) -> None:
    """The release bump must never run on main/master (branch guard)."""
    import subprocess

    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=tmp_path, check=True)
    subprocess.run(
        [
            "git",
            "-c",
            "user.email=release@example.test",
            "-c",
            "user.name=Release",
            "commit",
            "--allow-empty",
            "-q",
            "-m",
            "init",
        ],
        cwd=tmp_path,
        check=True,
    )
    try:
        bump.assert_release_branch(tmp_path)
    except bump.BumpError as exc:
        assert "refusing" in str(exc)
    else:
        raise AssertionError("bump was allowed on main")


def test_every_compose_file_with_a_version_tag_is_a_bump_carrier() -> None:
    """A new standalone compose file must not silently keep the old image tag.

    Overlays (TLS/offhost/override) carry no ``REQOGNILOOM_VERSION`` and are
    therefore allowed to stay out of ``TEXT_CARRIERS``.
    """
    carriers = set(bump.TEXT_CARRIERS)
    offenders = []
    for path in sorted((REPO_ROOT / "deploy").glob("docker-compose*.yml")):
        text = path.read_text(encoding="utf-8")
        # Only an actual image tag counts; a comment mentioning the variable
        # (the TLS overlay explains why it has none) must not trip the guard.
        if not re.search(r"image:\s*\S*REQOGNILOOM_VERSION", text):
            continue
        relative = str(path.relative_to(REPO_ROOT))
        if relative not in carriers:
            offenders.append(relative)
    assert not offenders, (
        "compose files interpolate REQOGNILOOM_VERSION but are missing from "
        f"TEXT_CARRIERS: {offenders}"
    )


def test_codex_snippet_is_registered_as_a_builder_payload() -> None:
    """The hand-formatted Codex snippet must be rebuilt by the bump, not hand-edited.

    Its version lives in a TOML comment line, so no JSON pointer can carry it:
    the builder is the only writer, and ``PACKAGE_BUILDERS`` is what makes the
    bump re-run that builder. Dropping the entry silently reintroduces the stale
    snippet that ``dist/test_full_regeneration.py`` only reports one test run
    later.
    """
    builder = "dist/codex/build_codex_package.py"
    assert builder in bump.PACKAGE_BUILDERS, (
        f"{builder} is not registered in PACKAGE_BUILDERS: a version bump would "
        "leave dist/codex/config.toml.snippet on the previous release"
    )
    payload = REPO_ROOT / bump.PACKAGE_BUILDERS[builder]
    version = (REPO_ROOT / "VERSION").read_text(encoding="utf-8").strip()
    first_line = payload.read_text(encoding="utf-8").splitlines()[0]
    assert version in first_line, (
        f"{payload} does not carry {version} in its version marker: {first_line!r}"
    )


def test_registered_builders_exist_and_declare_a_payload() -> None:
    """Every registered builder is a real script with a real payload file."""
    for builder, payload in bump.PACKAGE_BUILDERS.items():
        assert (REPO_ROOT / builder).is_file(), f"missing builder: {builder}"
        assert (REPO_ROOT / payload).is_file(), f"missing payload: {payload}"

