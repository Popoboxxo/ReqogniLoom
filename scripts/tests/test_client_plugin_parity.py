"""Client-plugin parity: every provider ships the same skills and the listen command.

The binding rule is `.meta-config/project.yaml -> rules.client-feature-parity`:
a feature added to one client plugin must be added to the others in the same
work package, or documented as `partial`/`unsupported` with evidence. This test
covers the artifact half of that rule for the two surfaces the parity request
named explicitly — **skills** and **commands** — so a future package can no
longer silently ship a smaller set.

Live host wiring stays a capability-matrix concern (Hermes/Antigravity runtimes
are not installed in CI); this test proves the shipped inventory.
"""
from __future__ import annotations

import importlib.util
import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
CANONICAL_SKILLS_DIR = REPO_ROOT / "dist" / "agent-skills"
INSTALLER = REPO_ROOT / "scripts" / "clients" / "install.sh"


def _skill_names(directory: Path) -> set[str]:
    if not directory.is_dir():
        return set()
    return {
        entry.name
        for entry in directory.iterdir()
        if entry.is_dir() and (entry / "SKILL.md").is_file()
    }


def canonical_skills() -> set[str]:
    names = _skill_names(CANONICAL_SKILLS_DIR)
    assert len(names) >= 8, f"canonical skill set is unexpectedly small: {sorted(names)}"
    return names


def test_every_client_package_ships_the_canonical_skills() -> None:
    expected = canonical_skills()
    packages = {
        "claude-code": REPO_ROOT / "dist/plugins/claude-code/reqogniloom/skills",
        "antigravity": REPO_ROOT / "dist/plugins/antigravity/reqogniloom/skills",
        "opencode (dist)": REPO_ROOT / "dist/opencode/skills",
        "opencode (npm)": REPO_ROOT / "dist/npm/reqogniloom-opencode/skills",
    }
    for client, directory in packages.items():
        assert _skill_names(directory) == expected, (
            f"{client} ships {sorted(_skill_names(directory))}, "
            f"expected {sorted(expected)}"
        )


def test_hermes_installer_copies_the_canonical_skills() -> None:
    text = INSTALLER.read_text(encoding="utf-8")
    hermes = text.split("install_hermes()", 1)[1].split("\n}", 1)[0]
    assert "copy_skills" in hermes
    assert "dist/agent-skills" in hermes, (
        "Hermes must install the same canonical skills as the other clients, "
        "not only the single wrapper skill"
    )
    assert "hermes-skill/reqogniloom" in hermes


def test_listen_command_exists_for_every_client() -> None:
    assert (REPO_ROOT / "dist/plugins/claude-code/reqogniloom/commands/listen.md").is_file()
    assert (
        REPO_ROOT / "dist/npm/reqogniloom-opencode/command/reqogniloom-listen.md"
    ).is_file()
    assert (REPO_ROOT / "dist/plugins/antigravity/reqogniloom/LISTEN.md").is_file()
    hermes = (REPO_ROOT / "integrations/hermes-agent-plugin/__init__.py").read_text(
        encoding="utf-8"
    )
    for switch in ("listen on", "listen off", "listen status"):
        assert switch in hermes, (
            "Hermes must expose the shared listen switch in its slash command"
        )


def test_opencode_installer_installs_the_listen_command() -> None:
    text = INSTALLER.read_text(encoding="utf-8")
    # The command is installed by one helper both OpenCode paths share (#2442),
    # so the literal lives there and each path delegates to it.
    helper = text.split("install_listen_command() {", 1)
    assert len(helper) == 2, "install.sh has no install_listen_command helper"
    assert "reqogniloom-listen.md" in helper[1].split("\n}", 1)[0], (
        "install_listen_command must install the listen command, like the skills"
    )
    for section in ("install_opencode_v1()", "install_opencode_v2()"):
        body = text.split(section, 1)[1].split("\n}", 1)[0]
        assert 'install_listen_command "$skills_dir"' in body, (
            f"{section} must install the listen command via install_listen_command"
        )


def _builtin_link_types() -> tuple[dict, dict]:
    """Load the import-free link-type catalog (no Django needed)."""
    spec = importlib.util.spec_from_file_location(
        "link_types_builtin", REPO_ROOT / "backend" / "link_types" / "builtin.py"
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.BUILTIN_LINK_TYPES, module.LEGACY_LINK_TYPE_MAPPING


def test_domain_model_lists_exactly_the_builtin_link_types() -> None:
    """#2577: the model shipped to every client must match the server catalog.

    The old document claimed 15 types, listed five retired keys and omitted
    ``mitigates``/``validates``/``references`` — a client following it built
    links the server rejects with 400.
    """
    builtin, legacy = _builtin_link_types()
    text = (REPO_ROOT / "docs" / "agent-templates" / "DOMAIN_MODEL.md").read_text(
        encoding="utf-8"
    )
    section = text.split("## Trace-Link-Typen", 1)[1].split("\n## ", 1)[0]
    listed = set(re.findall(r"^\| `([a-z0-9-]+)` \|", section, re.MULTILINE))

    assert listed == set(builtin), (
        "DOMAIN_MODEL rows drift from BUILTIN_LINK_TYPES; "
        f"missing={sorted(set(builtin) - listed)}, extra={sorted(listed - set(builtin))}"
    )
    retired_only = set(legacy) - set(builtin)
    assert not (listed & retired_only), (
        "retired keys must not be presented as current link types: "
        f"{sorted(listed & retired_only)}"
    )


def test_packaged_domain_model_copies_are_byte_identical() -> None:
    source = (REPO_ROOT / "docs" / "agent-templates" / "DOMAIN_MODEL.md").read_bytes()
    for relative in (
        "dist/plugins/claude-code/reqogniloom/DOMAIN_MODEL.md",
        "dist/plugins/antigravity/reqogniloom/DOMAIN_MODEL.md",
        "dist/npm/reqogniloom-opencode/DOMAIN_MODEL.md",
    ):
        assert (REPO_ROOT / relative).read_bytes() == source, (
            f"{relative} is stale; regenerate it from docs/agent-templates/DOMAIN_MODEL.md"
        )
