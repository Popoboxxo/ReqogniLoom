"""Contract-surface tests for ``application.reqif_contract``.

The ReqIF attribute contract is the single definition site for the
``SPEC-OBJECT-TYPE`` / ``ATTR-*`` identifiers and the per-type known-attribute
sets. Both the export and import services bind those names by re-import so
existing consumers keep the exact same objects; no module re-defines them.
"""
from __future__ import annotations

import ast
from pathlib import Path

import application.reqif_contract as reqif_contract
import application.reqif_export_service as export_service
import application.reqif_import_service as import_service

_APPLICATION_DIR = Path(__file__).resolve().parent.parent

# Names originally defined by reqif_export_service and now owned by the contract.
_EXPORT_CONSTANTS = [
    "_SPEC_OBJECT_TYPE_NEED",
    "_SPEC_OBJECT_TYPE_REQUIREMENT",
    "_SPEC_OBJECT_TYPE_TESTCASE",
    "_SPEC_OBJECT_TYPE_ICD",
    "_ATTR_UID",
    "_ATTR_TITLE",
    "_ATTR_DESCRIPTION",
    "_ATTR_STATUS",
    "_ATTR_CATEGORY",
    "_ATTR_CUSTOM_FIELDS",
    "_ATTR_VERIFICATION_METHOD",
    "_ATTR_MOSCOW_PRIORITY",
    "_ATTR_TIER_KEY",
    "_ATTR_TIER_NAME",
    "_ATTR_TEST_TYPE",
    "_ATTR_SCENARIO_KIND",
    "_ATTR_STEPS_JSON",
    "_ATTR_ORIGIN",
    "_ATTR_REVIEWED",
    "_ATTR_TEST_SUSPECT",
    "_ATTR_ICD_NAME",
    "_ATTR_ICD_SOURCE_ELEMENT",
    "_ATTR_ICD_TARGET_ELEMENT",
    "_ATTR_ICD_DIRECTION",
    "_ATTR_ICD_INTERFACE_TYPE",
    "_ATTR_ICD_SEMANTIC_DESCRIPTION",
    "_ATTR_ICD_PRECONDITIONS",
    "_ATTR_ICD_POSTCONDITIONS",
    "_ATTR_ICD_INVARIANTS",
    "_ATTR_ICD_CURRENT_REVISION",
]

# P3 Requirement attributes previously defined in reqif_import_service; moved
# into the contract so _REQUIREMENT_KNOWN_ATTRS can live beside the constants.
_IMPORT_EXTRA_CONSTANTS = [
    "_ATTR_LEVEL",
    "_ATTR_COMPLEXITY_FIBONACCI",
    "_ATTR_SUSPECT",
]

_KNOWN_ATTR_SETS = [
    "_NEED_KNOWN_ATTRS",
    "_REQUIREMENT_KNOWN_ATTRS",
    "_TESTCASE_KNOWN_ATTRS",
    "_ICD_KNOWN_ATTRS",
]


def _parse(filename: str) -> ast.Module:
    return ast.parse((_APPLICATION_DIR / filename).read_text(encoding="utf-8"))


def _top_level_assigned_names(tree: ast.Module) -> set[str]:
    names: set[str] = set()
    for node in tree.body:
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name):
                    names.add(target.id)
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            names.add(node.target.id)
    return names


def _imported_names_from(tree: ast.Module, module: str) -> set[str]:
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module == module:
            names.update(alias.name for alias in node.names)
    return names


def _import_roots(tree: ast.Module) -> set[str]:
    roots: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            roots.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            roots.add(node.module.split(".")[0])
    return roots


def test_contract_defines_every_shared_name():
    for name in _EXPORT_CONSTANTS + _IMPORT_EXTRA_CONSTANTS + _KNOWN_ATTR_SETS:
        assert hasattr(reqif_contract, name), f"reqif_contract lacks {name}"


def test_export_service_rebinds_contract_constants_by_identity():
    tree = _parse("reqif_export_service.py")
    assert set(_EXPORT_CONSTANTS) <= _imported_names_from(
        tree, "application.reqif_contract"
    )
    for name in _EXPORT_CONSTANTS:
        assert getattr(export_service, name) is getattr(reqif_contract, name), name


def test_import_service_rebinds_contract_constants_and_sets_by_identity():
    tree = _parse("reqif_import_service.py")
    # `_ATTR_TIER_NAME` is exported but was never imported by the import
    # service (pre-existing drift, deliberately preserved by this extraction).
    expected = (
        (set(_EXPORT_CONSTANTS) - {"_ATTR_TIER_NAME"})
        | set(_IMPORT_EXTRA_CONSTANTS)
        | set(_KNOWN_ATTR_SETS)
    )
    imported = _imported_names_from(tree, "application.reqif_contract")
    assert expected <= imported
    assert "_ATTR_TIER_NAME" not in imported
    for name in expected:
        assert getattr(import_service, name) is getattr(reqif_contract, name), name


def test_export_service_does_not_redefine_contract_names():
    assigned = _top_level_assigned_names(_parse("reqif_export_service.py"))
    duplicates = assigned & set(_EXPORT_CONSTANTS)
    assert not duplicates, f"duplicate definitions in export service: {duplicates}"


def test_import_service_does_not_redefine_contract_names():
    tree = _parse("reqif_import_service.py")
    moved = (
        set(_EXPORT_CONSTANTS)
        | set(_IMPORT_EXTRA_CONSTANTS)
        | set(_KNOWN_ATTR_SETS)
    )
    duplicates = _top_level_assigned_names(tree) & moved
    assert not duplicates, f"duplicate definitions in import service: {duplicates}"


def test_import_service_no_longer_imports_from_export_service():
    tree = _parse("reqif_import_service.py")
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            assert node.module != "application.reqif_export_service"
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert alias.name != "application.reqif_export_service"


def test_contract_imports_no_reqif_or_domain_modules():
    """The contract stays stdlib-only so it cannot create cycles or pull reqif."""
    roots = _import_roots(_parse("reqif_contract.py"))
    allowed_stdlib = {"__future__", "typing", "collections.abc", "dataclasses", "enum"}
    assert roots <= allowed_stdlib, f"unexpected imports in reqif_contract: {roots}"
    forbidden_prefixes = (
        "reqif",
        "application",
        "persistence",
        "django",
        "auth_tenancy",
        "workflow",
        "traceability",
    )
    assert not any(root.startswith(forbidden_prefixes) for root in roots)
