"""Guard that Honcho's reasoning model derives from ``LLM_MODEL`` (#1736).

The deployed Honcho profile used to pin every engine module to the literal
``mimo-v2.5``. When that id was retired at the provider, the app kept working
while the server-side deriver/summary/dream jobs silently produced nothing.

This guard fails if a literal model reappears in any Honcho configuration, and
pins that every module resolves through the deployment-wide ``LLM_MODEL`` (an
explicit ``HONCHO_LLM_MODEL`` may still override it). The embedding model is a
separate contract (``EMBEDDING_MODEL_CONFIG__MODEL``, tested in
``backend/memory/tests/test_honcho_deploy_contract.py``) and is skipped here.

Runs on the host, no Docker/Django required.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
BASE = REPO_ROOT / "deploy" / "docker-compose.yml"
MINIMAL = REPO_ROOT / "deploy" / "docker-compose.minimal.yml"
ENV_EXAMPLE = REPO_ROOT / ".env.example"

#: A reasoning-model assignment: ``<MODULE>_MODEL_CONFIG__MODEL: <value>``.
_MODEL_LINE = re.compile(
    r"^\s*(?P<key>[A-Za-z0-9_]+MODEL_CONFIG__MODEL):\s*(?P<value>.+?)\s*$",
    re.MULTILINE,
)

#: The nine documented Honcho engine modules (4 explicit + 5 dialectic levels).
_EXPECTED_MODULES = 9


def _reasoning_model_values(text: str) -> dict[str, str]:
    """Return ``{key: value}`` for every non-embedding model assignment."""
    return {
        match.group("key"): match.group("value")
        for match in _MODEL_LINE.finditer(text)
        if not match.group("key").startswith("EMBEDDING_")
    }


def test_no_honcho_config_contains_a_retired_model_literal() -> None:
    """The exact regression: ``mimo-v2.5`` must not be pinned anywhere."""
    for path in (BASE, MINIMAL, ENV_EXAMPLE):
        if not path.is_file():
            continue
        text = path.read_text(encoding="utf-8")
        assert "mimo-v2.5" not in text, (
            f"{path.relative_to(REPO_ROOT)} pins the retired model literal; "
            "derive the model from LLM_MODEL instead (#1736)"
        )


def test_every_reasoning_module_derives_from_llm_model() -> None:
    """All nine modules resolve through ``LLM_MODEL`` (no literal pin)."""
    values = _reasoning_model_values(BASE.read_text(encoding="utf-8"))
    assert len(values) >= _EXPECTED_MODULES, (
        f"expected >= {_EXPECTED_MODULES} reasoned model pins, found {len(values)}"
    )
    problems = [
        f"{key}={value!r}"
        for key, value in values.items()
        if "LLM_MODEL" not in value or not value.startswith("${")
    ]
    assert problems == [], (
        "Honcho model pins must derive from LLM_MODEL, not a literal: "
        f"{problems!r}"
    )


@pytest.mark.parametrize("key", ["DERIVER_MODEL_CONFIG__MODEL"])
def test_deriver_is_included(key: str) -> None:
    """Non-vacuity: the deriver is the module whose failure was invisible."""
    assert key in _reasoning_model_values(BASE.read_text(encoding="utf-8"))
