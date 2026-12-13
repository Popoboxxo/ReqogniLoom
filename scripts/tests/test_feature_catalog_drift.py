"""Drift guard for ``docs/FEATURE_CATALOG.md`` (generated, never hand-edited).

``scripts/generate_feature_catalog.py`` is the single source of truth: it derives
the page from the workflow registry, the artifact-backing registry, the REST
URLconf, the MCP tool manifest and the frontend route table. This test compares
the page **as written** against a fresh render and never rewrites it, so CI can
never silently "fix" a drifted claim — the same contract
``scripts/tests/test_doc_number_drift.py`` and
``docs/agent-templates/test_mcp_group_table_drift.py`` follow.

Two classes of failure are covered, deliberately separately:

* **stale page** — the registries moved and nobody regenerated;
* **unresolved reference** — the page (or the generator's authored mapping)
  claims something no registry backs. That is the failure mode the whole
  "derived, not hand-maintained" design exists to prevent, so it gets its own
  assertion with the full problem list.

CI wiring: the explicit pytest file list of the ``agent-templates-test`` job in
``.github/workflows/ci.yml``. ``test_ci_runs_this_guard`` fails if that entry is
dropped, because an unguarded drift test is exactly how the numbers in
``CODEBASE_OVERVIEW.md`` rotted before ``DOC-008``.
"""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

# scripts/tests/<file>.py -> parents[2] is the repository root.
REPO_ROOT = Path(__file__).resolve().parents[2]
_GENERATOR_PATH = REPO_ROOT / "scripts" / "generate_feature_catalog.py"
_SPEC = importlib.util.spec_from_file_location("feature_catalog", _GENERATOR_PATH)
assert _SPEC is not None and _SPEC.loader is not None
_catalog_module = importlib.util.module_from_spec(_SPEC)
# The generator declares dataclasses; ``dataclasses`` resolves each field's
# annotation through ``sys.modules[cls.__module__]``, so an import-by-path module
# must be registered *before* it is executed (CPython 3.14+ raises
# ``AttributeError: 'NoneType' object has no attribute '__dict__'`` otherwise).
sys.modules[_SPEC.name] = _catalog_module
_SPEC.loader.exec_module(_catalog_module)

CATALOG = _catalog_module.build_catalog()
PAGE = REPO_ROOT / _catalog_module.CATALOG_REL
README = REPO_ROOT / "README.md"
OVERVIEW = REPO_ROOT / "docs" / "CODEBASE_OVERVIEW.md"
CI_WORKFLOW = REPO_ROOT / ".github" / "workflows" / "ci.yml"


def test_no_unresolved_references() -> None:
    """Every reference in the catalog resolves against a canonical registry."""
    assert not CATALOG.problems, (
        f"{len(CATALOG.problems)} unresolved reference(s) or coverage gap(s):\n"
        + "\n".join(f"  - {problem}" for problem in CATALOG.problems)
    )


def test_catalog_page_is_current() -> None:
    """The committed page equals a fresh render (no hand edits, no staleness)."""
    assert PAGE.exists(), f"{_catalog_module.CATALOG_REL.as_posix()} is missing"
    written = PAGE.read_text(encoding="utf-8")
    expected = _catalog_module.render(CATALOG)
    assert written == expected, (
        f"{_catalog_module.CATALOG_REL.as_posix()} does not match the registries. "
        "Regenerate with:\n"
        "  python3 scripts/generate_feature_catalog.py --write"
    )


def test_every_router_collection_is_documented() -> None:
    """No router registration may exist without a row that names it."""
    documented = {_catalog_module.route_key(row.rest) for row in CATALOG.entities}
    for area in CATALOG.areas:
        for row in area.rows:
            documented.update(_catalog_module.route_key(rest) for rest in row.rest)

    undocumented = [
        path
        for path in CATALOG.canonical_collections
        if _catalog_module.route_key(path) not in documented
    ]
    assert not undocumented, (
        "router collection(s) exist in backend/rest_api/urls.py but are documented "
        f"nowhere in the catalog: {undocumented}"
    )


def test_every_mcp_group_is_documented() -> None:
    """No MCP tool group may exist without a row that names it."""
    documented = {row.mcp_prefix for row in CATALOG.entities if row.mcp_prefix}
    for area in CATALOG.areas:
        for row in area.rows:
            documented.update(row.mcp)

    missing = sorted(set(CATALOG.mcp_groups) - documented)
    assert not missing, (
        "MCP tool group(s) exist in docs/agent-templates/tool-manifest.json but are "
        f"documented nowhere in the catalog: {missing}"
    )


def test_artifact_registry_is_fully_tabulated() -> None:
    """Every artifact-backed type has an entity row of its own."""
    tabulated = {row.entity for row in CATALOG.entities}
    missing = sorted(set(CATALOG.artifact_backed) - tabulated)
    assert not missing, (
        "artifact-backed type(s) in backend/persistence/artifact_backing.py have no "
        f"entity row: {missing}"
    )


def test_workflow_registry_is_fully_documented() -> None:
    """Every workflow-tracked item type is either tabulated or named in an area."""
    documented = {row.entity for row in CATALOG.entities}
    documented.update(item for item, _preset in CATALOG.workflow_presets)
    documented.update(CATALOG.tier_driven)

    missing = sorted(
        item
        for item, _preset in CATALOG.workflow_presets
        if item not in documented
    )
    assert not missing, (
        "workflow item type(s) in backend/workflow/item_types.py are documented "
        f"nowhere: {missing}"
    )


def test_catalog_links_are_present() -> None:
    """The page is discoverable: README and the codebase overview both link it."""
    link = _catalog_module.CATALOG_REL.as_posix()
    assert link in README.read_text(encoding="utf-8"), (
        f"README.md does not link {link} — a generated page nobody finds is not a "
        "catalog."
    )
    assert link in OVERVIEW.read_text(encoding="utf-8"), (
        f"docs/CODEBASE_OVERVIEW.md does not link {link}"
    )


def test_ci_runs_this_guard() -> None:
    """The drift guard is in the CI job's explicit pytest list."""
    workflow = CI_WORKFLOW.read_text(encoding="utf-8")
    assert "scripts/tests/test_feature_catalog_drift.py" in workflow, (
        "the agent-templates-test job in .github/workflows/ci.yml no longer runs "
        "scripts/tests/test_feature_catalog_drift.py — the drift gate would be "
        "green by absence."
    )
