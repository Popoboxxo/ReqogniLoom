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
``reaction_rules_probes.CELL_PROBES`` and one per writer in ``WRITER_PROBES``. A
create/update/transition probe installs a ``block`` rule, performs the call, and
asserts ``RULE_BLOCKED`` and an unchanged database. A delete probe asserts that
the recompute hook is called before the item goes.
"""

from __future__ import annotations

import ast
import json
from pathlib import Path

import pytest

from mcp_server.tests.entity_surface_matrix import (
    REST_WRITE_ONLY_BY_DESIGN,
    TOOL_REST_TWINS,
    WRITE_METHODS,
)
from persistence.artifact_backing import ARTIFACT_TYPE_MODELS
from persistence.models import Artifact
from rest_api.tests.reaction_rules_probes import (
    CELL_PROBES,
    SPECS,
    WRITER_PROBES,
    Cell,
    RULE_NAME,
    ContractEnv,
    contract_env,  # noqa: F401 -- fixture of the probes
    rest_collection,
)
from rest_api.tests.reaction_rules_write_paths import (
    BLIND_SPOTS,
    COMMAND_CTX_EXCEPTIONS,
    CONNECTED,
    EXCEPTIONS,
    PENDING_TASKS,
    SYSTEM_FIELD_CALLERS,
)

_BACKEND = Path(__file__).resolve().parents[2]
_OPEN_BASELINE = _BACKEND / "mcp_server/tests/rest_write_surface_baseline.json"

#: item type -> canonical REST collection (aliases share the same views). The
#: registered collection paths come from ``rest_api.urls.router`` via the
#: probes' specs, so no plural collection name is hardcoded a second time.
_COLLECTIONS: dict[str, str] = {
    item_type: rest_collection(spec.basename) for item_type, spec in SPECS.items()
}

_OPERATIONS: dict[str, tuple[str, str]] = {
    "create": ("POST", ""),
    "update": ("PATCH", "{id}/"),
    "transition": ("POST", "{id}/transitions/"),
    "reactivate": ("POST", "{id}/reactivate/"),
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
    if operation in ("transition", "reactivate"):
        return "Task 8"
    return "Task 6" if item_type in ("Requirement", "Risk") else "Task 7"


def _xfail_while_pending(task: str) -> list[pytest.MarkDecorator]:
    if task not in PENDING_TASKS:
        return []
    # Only "not connected yet" is expected; any other error is a real failure.
    return [
        pytest.mark.xfail(
            reason=f"connected by {task}", strict=True, raises=AssertionError
        )
    ]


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


@pytest.mark.django_db
@pytest.mark.parametrize("cell", _cells())
def test_write_cell_runs_the_reaction_rules(cell: Cell, request: pytest.FixtureRequest) -> None:
    probe = CELL_PROBES.get(cell)
    assert probe is not None, f"{cell}: not connected, no probe registered"
    probe(request.getfixturevalue("contract_env"))


def test_only_the_known_cells_do_not_exist() -> None:
    """A write surface that disappears must not turn its cells into skips."""
    skipped = {p.id for p in _cells() if any(m.name == "skip" for m in p.marks)}
    assert skipped == {
        "Goal-mcp-delete",
        "MainGoal-mcp-delete",
        "MainGoal-mcp-update",
        "MainGoal-mcp-reactivate",
        "MainGoal-rest-reactivate",
        "MainGoal-rest-delete",
        "MainGoal-rest-update",
    }


def test_every_artifact_type_has_cells() -> None:
    assert _COLLECTIONS.keys() == ARTIFACT_TYPE_MODELS.keys()
    # A measurement that finds no routes would skip every cell and stay green.
    for collection in _COLLECTIONS.values():
        assert ("POST", f"/api/v1/{collection}/") in _REST_OPERATIONS, collection


def test_no_write_path_still_claims_its_task_is_pending() -> None:
    """Every write path is connected (SPEC-reaction-rules AC-09)."""
    assert not PENDING_TASKS, sorted(PENDING_TASKS)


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
        "child_artifact",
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


def _defined_functions(writers: frozenset[str]) -> set[str]:
    """Those of *writers* (``module::Class.method``) that exist in the source."""
    defined = set()
    for writer in writers:
        module, _, qualname = writer.partition("::")
        body = ast.parse((_BACKEND / module).read_text(encoding="utf-8")).body
        for part in qualname.split("."):
            body = next((n.body for n in body if getattr(n, "name", None) == part), None)
            if body is None:
                break
        else:
            defined.add(writer)
    return defined


def test_every_writer_is_connected_or_a_listed_exception() -> None:
    listed = CONNECTED.keys() | EXCEPTIONS.keys()
    found = _discover_writers()
    assert not CONNECTED.keys() & EXCEPTIONS.keys()
    assert not found - listed, (
        "Unlisted artifact writers; connect them to the reaction rules or add "
        f"an exception with a reason: {sorted(found - listed)}"
    )
    assert BLIND_SPOTS <= EXCEPTIONS.keys()
    gone = (listed - found - BLIND_SPOTS) | (BLIND_SPOTS - _defined_functions(BLIND_SPOTS))
    assert not gone, f"Stale inventory entries: {sorted(gone)}"


def _writer_params(owners: dict[str, str]) -> list:
    return [
        pytest.param(name, marks=_xfail_while_pending(task), id=name)
        for name, task in sorted(owners.items())
    ]


# The probe fixture is fetched dynamically, so pytest-django cannot see the
# database requirement from the fixture closure; without this marker an
# isolated run (`-k`, a single module) never creates the test database and the
# probes would write into the empty real one.
@pytest.mark.django_db
@pytest.mark.parametrize("writer", _writer_params(CONNECTED))
def test_connected_writer_runs_the_reaction_rules(
    writer: str, request: pytest.FixtureRequest
) -> None:
    """Each writer on its own: a module counts as connected through no other."""
    probe = WRITER_PROBES.get(writer)
    assert probe is not None, f"{writer}: not connected, no probe registered"
    probe(request.getfixturevalue("contract_env"))


# ---------------------------------------------------------------------------
# System fields: written after the typed service, so both need one block
# ---------------------------------------------------------------------------

_SYSTEM_FIELD_WRITES = {"_apply_artifact_system_fields", "apply_system_fields"}


def _called(node: ast.AST) -> str | None:
    if not isinstance(node, ast.Call):
        return None
    return getattr(node.func, "attr", getattr(node.func, "id", None))


def _system_field_callers() -> dict[str, bool]:
    """Caller -> whether every call is inside a ``with rule_write(...)`` block."""
    callers: dict[str, bool] = {}

    def walk(module: str, node: ast.AST, scope: tuple[str, ...], inside: bool) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                walk(module, child, (*scope, child.name), False)
                continue
            if _called(child) in _SYSTEM_FIELD_WRITES:
                name = f"{module}::{'.'.join(scope)}"
                callers[name] = callers.get(name, True) and inside
            opens = isinstance(child, ast.With) and any(
                _called(item.context_expr) == "rule_write" for item in child.items
            )
            walk(module, child, scope, inside or opens)

    for folder in ("rest_api", "mcp_server/tools"):
        for path in (_BACKEND / folder).glob("*.py"):
            tree = ast.parse(path.read_text(encoding="utf-8"))
            walk(path.relative_to(_BACKEND).as_posix(), tree, (), False)
    return callers


def test_every_system_field_caller_is_listed() -> None:
    assert _system_field_callers().keys() == SYSTEM_FIELD_CALLERS.keys()


@pytest.mark.parametrize("caller", _writer_params(SYSTEM_FIELD_CALLERS))
def test_system_fields_share_one_block_with_the_service_write(caller: str) -> None:
    assert _system_field_callers()[caller], caller


def test_a_new_goal_version_keeps_manual_overrides(
    contract_env: ContractEnv,  # noqa: F811 -- the imported fixture
) -> None:
    goal = contract_env.item("Goal")
    Artifact.objects.filter(id=goal.artifact_id).update(
        manual_overrides=["description"]
    )
    answer = contract_env.service("Goal").update(goal.id, contract_env.ctx, title="Next")
    contract_env.arm()
    version = Artifact.objects.get(id=answer["artifact_id"])
    assert version.id != goal.artifact_id
    assert version.manual_overrides == ["description"]


@pytest.mark.parametrize(
    ("item_type", "path"), [("StakeholderNeed", "needs"), ("GlossaryTerm", "glossary")]
)
def test_system_fields_of_a_dto_type_run_the_rules(
    item_type: str,
    path: str,
    contract_env: ContractEnv,  # noqa: F811 -- the imported fixture
) -> None:
    item = contract_env.item(item_type)
    contract_env.block(item_type, "priority")
    before = contract_env.stored()
    response = contract_env.rest("patch", f"{path}/{item.id}/", {"priority": "high"})
    assert response.status_code == 400, response.content
    assert response.json()["error"]["details"] == {"rule_name": RULE_NAME}
    assert contract_env.stored() == before


# ---------------------------------------------------------------------------
# Icd and Diagram managers take no context of their own: a caller that leaves
# ``ctx`` out silently runs no rules.
# ---------------------------------------------------------------------------

_CTX_CALLS = frozenset(
    {
        "create_diagram",
        "update_diagram",
        "canvas_auto_save",
        "handle_stroke_update",
        "handle_source_update",
        "update_mermaid_source",
        "IcdCreateDTO",
        "IcdUpdateDTO",
    }
)


def test_every_manager_caller_passes_the_context() -> None:
    """Only the explicit management-command exceptions run without ``ctx``."""
    missing = []
    for path in _BACKEND.rglob("*.py"):
        relative = path.relative_to(_BACKEND)
        parts = relative.parts
        if {"tests", "migrations", ".venv", "venv"} & set(parts):
            continue
        if relative.as_posix() in COMMAND_CTX_EXCEPTIONS:
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if _called(node) in _CTX_CALLS and not any(
                keyword.arg == "ctx" for keyword in node.keywords
            ):
                missing.append(f"{'/'.join(parts)}:{node.lineno} {_called(node)}")
    assert not missing, sorted(missing)
