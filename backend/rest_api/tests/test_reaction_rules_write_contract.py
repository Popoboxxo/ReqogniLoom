"""Contract: every write path runs the reaction rules (SPEC-reaction-rules AC-09).

Two halves, both measured from the write side:

* **Cells** -- item type x {REST, MCP} x {create, update, transition, delete}.
  Which cells exist comes from the sources of ``test_rest_write_surface_parity``
  (``TOOL_REST_TWINS``, ``REST_WRITE_ONLY_BY_DESIGN``, the OPEN baseline); a
  cell without a route or an MCP tool is skipped. The import from
  ``mcp_server.tests`` is deliberate.
* **Writers** -- every production function that persists artifact data, found by
  an AST scan, is connected or a listed exception.

Scaffold: unconnected parametrizations are strict xfail until their task leaves
``PENDING_TASKS``. A connecting task registers one probe per cell in
:data:`PROBES`. A create/update/transition probe installs a ``block`` rule,
performs the call, and asserts ``RULE_BLOCKED`` and an unchanged database. A
delete probe asserts that the recompute is enqueued before the item goes.
"""

from __future__ import annotations

import ast
import json
from collections.abc import Callable
from pathlib import Path

import pytest

from mcp_server.tests.entity_surface_matrix import (
    REST_WRITE_ONLY_BY_DESIGN,
    TOOL_REST_TWINS,
    WRITE_METHODS,
)
from persistence.artifact_backing import ARTIFACT_TYPE_MODELS
from rest_api.tests.reaction_rules_write_paths import (
    CONNECTED,
    EXCEPTIONS,
    PENDING_TASKS,
)

Cell = tuple[str, str, str]  # item type, adapter, operation

#: cell -> probe; filled by the connecting tasks.
PROBES: dict[Cell, Callable[[pytest.FixtureRequest], None]] = {}

_BACKEND = Path(__file__).resolve().parents[2]
_OPEN_BASELINE = _BACKEND / "mcp_server/tests/rest_write_surface_baseline.json"

#: item type -> canonical REST collection (aliases share the same views).
_COLLECTIONS: dict[str, str] = {
    "Requirement": "requirements",
    "StakeholderNeed": "needs",
    "ArchitectureElement": "architecture",
    "TestCase": "test-cases",
    "GlossaryTerm": "glossary",
    "Adr": "adrs",
    "Risk": "risks",
    "Issue": "issues",
    "Goal": "goals",
    "MainGoal": "main-goals",
    "ChangeRequest": "change-requests",
    "Diagram": "diagrams",
    "Icd": "icds",
    "Document": "documents",
    "WorkItem": "work-items",
    "TestPlan": "test-plans",
}

_OPERATIONS: dict[str, tuple[str, str]] = {
    "create": ("POST", ""),
    "update": ("PATCH", "{id}/"),
    "transition": ("POST", "{id}/transitions/"),
    "delete": ("DELETE", "{id}/"),
}

_MCP_OPERATIONS = frozenset(
    pair for pairs in TOOL_REST_TWINS.values() for pair in pairs if pair[0] in WRITE_METHODS
)


def _rest_operations() -> frozenset[tuple[str, str]]:
    open_entries = json.loads(_OPEN_BASELINE.read_text(encoding="utf-8"))["violations"]
    return (
        _MCP_OPERATIONS
        | {(e.method, e.path) for e in REST_WRITE_ONLY_BY_DESIGN}
        | {tuple(entry.split()[:2]) for entry in open_entries}
    )


_REST_OPERATIONS = _rest_operations()


def _owner(item_type: str, operation: str) -> str:
    if operation == "transition":
        return "Task 8"
    return "Task 6" if item_type in ("Requirement", "Risk") else "Task 7"


def _xfail_while_pending(task: str) -> list[pytest.MarkDecorator]:
    if task not in PENDING_TASKS:
        return []
    return [pytest.mark.xfail(reason=f"connected by {task}", strict=True)]


def _cells() -> list:
    params = []
    for item_type, collection in _COLLECTIONS.items():
        for operation, (method, suffix) in _OPERATIONS.items():
            pair = (method, f"/api/v1/{collection}/{suffix}")
            for adapter, offered in (
                ("rest", _REST_OPERATIONS),
                ("mcp", _MCP_OPERATIONS),
            ):
                if pair in offered:
                    marks = _xfail_while_pending(_owner(item_type, operation))
                else:
                    reason = f"no {adapter} write for {method} {pair[1]}"
                    marks = [pytest.mark.skip(reason=reason)]
                params.append(
                    pytest.param(
                        (item_type, adapter, operation),
                        marks=marks,
                        id=f"{item_type}-{adapter}-{operation}",
                    )
                )
    return params


@pytest.mark.parametrize("cell", _cells())
def test_write_cell_runs_the_reaction_rules(cell: Cell, request: pytest.FixtureRequest) -> None:
    probe = PROBES.get(cell)
    assert probe is not None, f"{cell}: not connected, no probe registered"
    probe(request)


def test_every_artifact_type_has_cells() -> None:
    assert _COLLECTIONS.keys() == ARTIFACT_TYPE_MODELS.keys()
    # A measurement that finds no routes would skip every cell and stay green.
    for collection in _COLLECTIONS.values():
        assert ("POST", f"/api/v1/{collection}/") in _REST_OPERATIONS, collection


# ---------------------------------------------------------------------------
# Writer inventory
# ---------------------------------------------------------------------------

_MODELS = frozenset(ARTIFACT_TYPE_MODELS) | {"Artifact"}
#: Receivers of a dynamic ``<x>.objects.create``.
_DYNAMIC_MODELS = frozenset({"model", "model_cls", "Model", "spec"})
#: Variable names an artifact or its specialised row is saved under.
_SAVED_NAMES = frozenset(
    {
        "artifact",
        "requirement",
        "need",
        "arch_el",
        "element",
        "test_case",
        "gt",
        "term",
        "adr",
        "risk",
        "issue",
        "goal",
        "main_goal",
        "cr",
        "diagram",
        "icd",
        "document",
        "item",
        "test_plan",
        "work_item",
        "obj",
        "entity",
        "existing",
    }
)
_QUERY_WRITES = frozenset(
    {
        "create",
        "bulk_create",
        "bulk_update",
        "get_or_create",
        "update_or_create",
        "update",
    }
)


def _writes(node: ast.AST) -> bool:
    """Whether *node* itself persists artifact data."""
    if isinstance(node, ast.Assign):
        return any(isinstance(t, ast.Attribute) and t.attr == "custom_fields" for t in node.targets)
    if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)):
        return False
    method, receiver = node.func.attr, node.func.value
    if method == "save":
        name = getattr(receiver, "attr", getattr(receiver, "id", None))
        return name in _SAVED_NAMES
    source = ast.unparse(receiver)
    if method == "write":
        return "gateway" in source.lower()
    if method not in _QUERY_WRITES:
        return False
    parts = source.replace("(", " ").replace(")", " ").replace(".", " ").split()
    if not {"objects", "unscoped"} & set(parts):
        return False
    return bool(_MODELS & set(parts)) or parts[0] in _DYNAMIC_MODELS


def _discover_writers() -> set[str]:
    found: set[str] = set()

    def walk(module: str, node: ast.AST, scope: tuple[str, ...]) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                walk(module, child, (*scope, child.name))
                continue
            if _writes(child):
                found.add(f"{module}::{'.'.join(scope) or '<module>'}")
            walk(module, child, scope)

    for path in _BACKEND.rglob("*.py"):
        relative = path.relative_to(_BACKEND)
        skipped = {"tests", "migrations", ".venv", "venv", "node_modules"}
        if skipped & set(relative.parts) or path.name == "conftest.py":
            continue
        walk(relative.as_posix(), ast.parse(path.read_text(encoding="utf-8")), ())
    return found


def test_every_writer_is_connected_or_a_listed_exception() -> None:
    listed = CONNECTED.keys() | EXCEPTIONS.keys()
    found = _discover_writers()
    assert not CONNECTED.keys() & EXCEPTIONS.keys()
    assert not found - listed, (
        "Unlisted artifact writers; connect them to the reaction rules or add "
        f"an exception with a reason: {sorted(found - listed)}"
    )
    assert not listed - found, f"Stale inventory entries: {sorted(listed - found)}"


@pytest.mark.parametrize(
    "module",
    [
        pytest.param(module, marks=_xfail_while_pending(task), id=module)
        for module, task in sorted(
            {(writer.split("::")[0], task) for writer, task in CONNECTED.items()}
        )
    ],
)
def test_connected_module_reaches_the_engine(module: str) -> None:
    tree = ast.parse((_BACKEND / module).read_text(encoding="utf-8"))
    imported = {
        name
        for node in ast.walk(tree)
        if isinstance(node, (ast.Import, ast.ImportFrom))
        for name in (getattr(node, "module", None), *(a.name for a in node.names))
        if name
    }
    assert any("reaction_rules" in name for name in imported), module
