"""``MCP-SURFACE.md`` §2 must be what the manifest says it is (#2318).

The document opens by claiming that
``docs/agent-templates/tool-manifest.json`` is authoritative and that §2's
tool-group table is "the human-readable summary of the same data". It was not:
the group set matched on both sides, but **15 of 50 groups** carried the wrong
tool count and the wrong tool names (``icd`` 4 vs 9, ``artifact`` 11 vs 14,
``workspace`` 10 vs 16, …). Nothing was red, because nothing compared the two.

This module is that comparison. It is deliberately *read-only*: CI checks the
written table, it never rewrites it — a gate that silently repairs the drift is
exactly the gate that lets a stale table ship (the rule
``scripts/tests/test_doc_number_drift.py`` states in its own docstring).

Three acceptance criteria from the issue, three assertions
---------------------------------------------------------
1. the **group set** is identical on both sides (no group only in one of them);
2. every group's **tool count** agrees;
3. every group's **tool names** agree.

A fourth assertion pins the stronger property the generator gives us: §2 is
*byte-for-byte* what ``scripts/generate_mcp_surface_table.py`` emits, so
formatting drift is caught by the same gate.

The generator is loaded by file path (it is a ``scripts/`` module, not a package)
and is stdlib-only, because the CI job ``agent-templates-test`` installs nothing
but pytest, PyYAML and cryptography. Same import trick as
``scripts/tests/test_doc_number_drift.py``.
"""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from typing import Dict

import pytest

# docs/agent-templates/<file>.py -> parents[2] is the repository root.
REPO_ROOT = Path(__file__).resolve().parents[2]
_GENERATOR_PATH = REPO_ROOT / "scripts" / "generate_mcp_surface_table.py"

_SPEC = importlib.util.spec_from_file_location(
    "generate_mcp_surface_table", _GENERATOR_PATH
)
assert _SPEC is not None and _SPEC.loader is not None
_generator = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(_generator)

MANIFEST = REPO_ROOT / _generator.MANIFEST_REL
SURFACE = REPO_ROOT / _generator.SURFACE_REL


def _manifest() -> Dict[str, object]:
    """The committed manifest, as the generator reads it."""
    return json.loads(MANIFEST.read_text(encoding="utf-8"))


def _surface() -> str:
    """The committed MCP surface reference, as written."""
    return SURFACE.read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# The real repository must be green (the positive gate)
# ---------------------------------------------------------------------------


def test_no_deviation_between_the_documented_table_and_the_manifest() -> None:
    """Group set, per-group counts and per-group names all agree."""
    problems = _generator.find_table_drift(_manifest(), _surface())
    assert not problems, (
        f"DOCS-DRIFT: {len(problems)} deviation(s) between "
        f"{_generator.SURFACE_REL.as_posix()} §2 and the manifest: "
        + "; ".join(problems)
        + "; regenerate (never hand-edit): "
        "python3 scripts/generate_mcp_surface_table.py --write"
    )


def test_section_is_byte_identical_to_the_generator_output() -> None:
    """§2 is the generator's output — no formatting drift either."""
    manifest = _manifest()
    text = _surface()
    assert _generator.replace_table(text, manifest) == text, (
        f"DOCS-DRIFT: {_generator.SURFACE_REL.as_posix()} §2 is not the "
        "generator's output; regenerate: "
        "python3 scripts/generate_mcp_surface_table.py --write"
    )


def test_generator_reports_the_catalog_it_documents() -> None:
    """The table covers the whole catalogue, not a subset of it."""
    manifest = _manifest()
    expected = _generator.group_tools(manifest)
    documented = _generator.parse_table(_surface())

    assert set(documented) == set(expected)
    assert sum(len(names) for names in documented.values()) == manifest["tool_count"]
    assert sum(len(names) for names in documented.values()) == len(manifest["tools"])


def test_generator_is_idempotent() -> None:
    """Running the generator twice is a no-op — the second pass changes nothing."""
    manifest = _manifest()
    once = _generator.replace_table(_surface(), manifest)
    twice = _generator.replace_table(once, manifest)
    assert twice == once


# ---------------------------------------------------------------------------
# NEGATIVE proofs — every deviation class the gate claims to catch
# ---------------------------------------------------------------------------

_MANIFEST_SAMPLE: Dict[str, object] = {
    "tool_count": 4,
    "tools": [
        {"name": "alpha.create"},
        {"name": "alpha.delete"},
        {"name": "beta.list"},
        {"name": "gamma.get"},
    ],
}


def _document(table: str) -> str:
    """The minimal §2 the parser needs, plus a neighbouring table to ignore."""
    return (
        "# MCP Surface Reference\n"
        "\n"
        "## 2. Tool groups\n"
        "\n"
        "3 prefixes, 4 tools. Tools are called as `<prefix>.<tool_name>`.\n"
        "\n"
        f"{table}\n"
        "\n"
        "### A subsection\n"
        "\n"
        "| Tool | Kind |\n"
        "|------|------|\n"
        "| `alpha.create` | write |\n"
        "| `beta.list` | read |\n"
        "\n"
        "## 3. What is deliberately not in the catalogue\n"
    )


def _rendered() -> str:
    """The generator's table for the sample manifest — the correct answer."""
    return _generator.render_table(_MANIFEST_SAMPLE)


def test_correct_table_is_accepted() -> None:
    """Control: the generator's own output must not trip the gate."""
    document = _document(_rendered())
    assert _generator.find_table_drift(_MANIFEST_SAMPLE, document) == []
    assert _generator.replace_table(document, _MANIFEST_SAMPLE) == document


def test_wrong_tool_count_goes_red() -> None:
    """A count that disagrees must fail, and must name the group."""
    stale = (
        "| Group | Tools | Names |\n"
        "|-------|------:|-------|\n"
        "| `alpha` | 1 | `alpha.create` |\n"
        "| `beta` | 1 | `beta.list` |\n"
        "| `gamma` | 1 | `gamma.get` |\n"
    )
    problems = _generator.find_table_drift(_MANIFEST_SAMPLE, _document(stale))
    assert any("'alpha'" in p and "2" in p for p in problems), problems


def test_wrong_tool_name_goes_red() -> None:
    """Same count, one wrong name — the names assertion must catch it."""
    swapped = (
        "| Group | Tools | Names |\n"
        "|-------|------:|-------|\n"
        "| `alpha` | 2 | `alpha.create`, `alpha.destroy` |\n"
        "| `beta` | 1 | `beta.list` |\n"
        "| `gamma` | 1 | `gamma.get` |\n"
    )
    problems = _generator.find_table_drift(_MANIFEST_SAMPLE, _document(swapped))
    assert any(
        "'alpha'" in p and "alpha.delete" in p and "alpha.destroy" in p
        for p in problems
    ), problems


def test_missing_and_extra_groups_go_red() -> None:
    """A group only on one side fails on the group-set assertion."""
    missing = (
        "| Group | Tools | Names |\n"
        "|-------|------:|-------|\n"
        "| `alpha` | 2 | `alpha.create`, `alpha.delete` |\n"
        "| `beta` | 1 | `beta.list` |\n"
    )
    problems = _generator.find_table_drift(_MANIFEST_SAMPLE, _document(missing))
    assert any("missing group(s)" in p and "gamma" in p for p in problems), problems

    extra = missing.replace(
        "| `beta` | 1 | `beta.list` |\n",
        "| `beta` | 1 | `beta.list` |\n| `delta` | 1 | `delta.get` |\n",
    )
    problems = _generator.find_table_drift(_MANIFEST_SAMPLE, _document(extra))
    assert any(
        "documents group(s) the manifest does not have" in p and "delta" in p
        for p in problems
    ), problems


def test_reordered_names_go_red() -> None:
    """The table is generated; a reordering is drift, not a cosmetic edit."""
    reordered = (
        "| Group | Tools | Names |\n"
        "|-------|------:|-------|\n"
        "| `alpha` | 2 | `alpha.delete`, `alpha.create` |\n"
        "| `beta` | 1 | `beta.list` |\n"
        "| `gamma` | 1 | `gamma.get` |\n"
    )
    problems = _generator.find_table_drift(_MANIFEST_SAMPLE, _document(reordered))
    assert any("'alpha'" in p for p in problems), problems


def test_neighbouring_tool_table_is_not_parsed_as_a_group() -> None:
    """§2 carries a ``| Tool | Kind |`` table; it must not leak into the parse."""
    documented = _generator.parse_table(_document(_rendered()))
    assert documented == {
        "alpha": ["alpha.create", "alpha.delete"],
        "beta": ["beta.list"],
        "gamma": ["gamma.get"],
    }


@pytest.mark.parametrize("heading", ["## 2. Tool groups", "## 9. Somewhere else"])
def test_missing_table_raises_rather_than_passing_silently(heading: str) -> None:
    """A document without the owned table is an error, never a vacuous pass."""
    document = f"{heading}\n\n| Tool | Kind |\n|------|------|\n| `a.b` | read |\n"
    with pytest.raises(ValueError):
        _generator.parse_table(document)
