"""Tests for the dynamic skill registration (#hermes-real-plugin A2)."""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from _loader import load_plugin


@pytest.fixture(scope="module")
def plugin():
    return load_plugin()


@pytest.fixture(scope="module")
def skills(plugin):
    import importlib

    return importlib.import_module(f"{plugin.__name__}.reqogniloom_skills")


def _write_skill(root, name: str, description: str = "Does a thing.") -> None:
    directory = root / name
    directory.mkdir(parents=True)
    (directory / "SKILL.md").write_text(
        f"---\nname: {name}\ndescription: {description}\n---\n\n# {name}\n",
        encoding="utf-8",
    )


def test_registers_every_valid_skill(skills, tmp_path, monkeypatch) -> None:
    _write_skill(tmp_path, "alpha")
    _write_skill(tmp_path, "beta", description="Second skill.")
    monkeypatch.setenv(skills.SKILLS_DIR_ENV, str(tmp_path))
    calls = []
    ctx = SimpleNamespace(register_skill=lambda **kw: calls.append(kw))

    registered = skills.register_skills(ctx)

    assert registered == ["alpha", "beta"]
    assert calls[0]["name"] == "alpha"
    assert calls[0]["path"].name == "SKILL.md"
    assert calls[1]["description"] == "Second skill."


def test_a_malformed_skill_is_skipped_not_fatal(skills, tmp_path, monkeypatch) -> None:
    _write_skill(tmp_path, "good")
    broken = tmp_path / "broken"
    broken.mkdir()
    (broken / "SKILL.md").write_text("# no frontmatter\n", encoding="utf-8")
    monkeypatch.setenv(skills.SKILLS_DIR_ENV, str(tmp_path))
    ctx = SimpleNamespace(register_skill=lambda **kw: None)

    assert skills.register_skills(ctx) == ["good"]


def test_one_failing_registration_does_not_stop_the_others(skills, tmp_path, monkeypatch) -> None:
    _write_skill(tmp_path, "alpha")
    _write_skill(tmp_path, "beta")
    monkeypatch.setenv(skills.SKILLS_DIR_ENV, str(tmp_path))

    def register(**kw):
        if kw["name"] == "alpha":
            raise RuntimeError("host refused")

    assert skills.register_skills(SimpleNamespace(register_skill=register)) == ["beta"]


def test_a_host_without_register_skill_is_a_noop(skills, tmp_path, monkeypatch) -> None:
    _write_skill(tmp_path, "alpha")
    monkeypatch.setenv(skills.SKILLS_DIR_ENV, str(tmp_path))

    assert skills.register_skills(SimpleNamespace()) == []


def test_parse_frontmatter_handles_quotes_and_falls_back_to_the_directory(skills, tmp_path) -> None:
    directory = tmp_path / "dir-name"
    directory.mkdir()
    path = directory / "SKILL.md"
    path.write_text(
        '---\ndescription: "Quoted description."\n---\n', encoding="utf-8"
    )

    assert skills.parse_frontmatter(path) == ("dir-name", "Quoted description.")


def test_candidate_roots_puts_the_explicit_override_first(skills, tmp_path, monkeypatch) -> None:
    monkeypatch.setenv(skills.SKILLS_DIR_ENV, str(tmp_path))

    roots = skills.candidate_roots()

    repo_root = Path(__file__).resolve().parents[3]
    assert roots == [tmp_path, repo_root / "dist" / "agent-skills"]
    # ~/.hermes/skills holds every Hermes skill (the host loads it itself);
    # registering it from the plugin would duplicate them.
    hermes_skills = Path.home() / ".hermes" / "skills"
    assert not any(str(root).startswith(str(hermes_skills)) for root in roots)
