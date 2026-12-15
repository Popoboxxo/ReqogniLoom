"""Register the canonical ReqogniLoom process skills with the Hermes host.

Instead of requiring a second copy of every ``SKILL.md`` inside the Hermes
profile, the plugin points ``ctx.register_skill`` at the files the client
installer already maintains (``~/.hermes/skills/reqogniloom``) -- or at the
repository's ``dist/agent-skills`` for a checkout/symlink install.

Source order:

1. ``$REQOGNILOOM_SKILLS_DIR`` (explicit override, tests and custom layouts),
2. ``<repo>/dist/agent-skills`` (a checkout or symlink install).

``~/.hermes/skills`` is deliberately **not** a source: the installer copies the
canonical skills flat next to every other Hermes skill, and the host already
loads that directory itself -- registering it again would duplicate them (and
would sweep in the user's unrelated skills). A standalone plugin install
without the repository therefore has nothing to register; the host's own skill
loading still applies.

The first existing directory wins. One broken skill is skipped with a warning;
it never takes the plugin (or the other skills) down.
"""

from __future__ import annotations

import logging
import os
import re
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

SKILLS_DIR_ENV = "REQOGNILOOM_SKILLS_DIR"
SKILL_FILE = "SKILL.md"

# The frontmatter is a small YAML block, but PyYAML is not a guaranteed Hermes
# dependency -- read the two scalar fields we need with a line pattern instead.
_FIELD = re.compile(r"^(name|description):\s*(.+?)\s*$", re.MULTILINE)


def candidate_roots() -> list[Path]:
    """Every directory that may hold the canonical skills, in priority order."""
    roots: list[Path] = []
    configured = (os.environ.get(SKILLS_DIR_ENV) or "").strip()
    if configured:
        roots.append(Path(configured))
    roots.append(Path(__file__).resolve().parents[2] / "dist" / "agent-skills")
    seen: set[Path] = set()
    unique: list[Path] = []
    for root in roots:
        resolved = root.expanduser()
        if resolved not in seen:
            seen.add(resolved)
            unique.append(resolved)
    return unique


def active_root() -> Path | None:
    """The first candidate directory that exists, or ``None``."""
    for root in candidate_roots():
        if root.is_dir():
            return root
    return None


def parse_frontmatter(path: Path) -> tuple[str, str] | None:
    """Return ``(name, description)`` from a ``SKILL.md``, or ``None``.

    ``None`` means "not a usable skill": no frontmatter block, no name or no
    description. The directory name is the fallback name.
    """
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError:
        return None
    if not raw.startswith("---\n"):
        return None
    end = raw.find("\n---\n", 4)
    if end == -1:
        return None
    fields = {key: value.strip().strip("'\"") for key, value in _FIELD.findall(raw[4:end])}
    name = fields.get("name") or path.parent.name
    description = fields.get("description", "")
    if not name or not description:
        return None
    return name, description


def discover(root: Path) -> list[dict[str, Any]]:
    """Every valid skill under *root*, sorted by directory name."""
    skills: list[dict[str, Any]] = []
    if not root.is_dir():
        return skills
    for entry in sorted(root.iterdir()):
        if not entry.is_dir():
            continue
        skill_md = entry / SKILL_FILE
        if not skill_md.is_file():
            continue
        parsed = parse_frontmatter(skill_md)
        if parsed is None:
            logger.warning("reqogniloom: skipping malformed skill %s", skill_md)
            continue
        name, description = parsed
        skills.append({"name": name, "path": skill_md, "description": description})
    return skills


def register_skills(ctx: Any) -> list[str]:
    """Register every discovered skill on *ctx*; return the registered names.

    A host without ``register_skill`` (older Hermes, the dashboard's stub
    context, tests) gets a no-op. Each registration is guarded on its own.
    """
    register = getattr(ctx, "register_skill", None)
    if not callable(register):
        return []
    root = active_root()
    if root is None:
        logger.debug("reqogniloom: no skills directory found; nothing to register")
        return []
    registered: list[str] = []
    for skill in discover(root):
        try:
            register(
                name=skill["name"],
                path=skill["path"],
                description=skill["description"],
            )
        except Exception:  # noqa: BLE001 - one skill must not break the plugin
            logger.warning(
                "reqogniloom: could not register skill %s", skill["name"], exc_info=True
            )
            continue
        registered.append(skill["name"])
    return registered
