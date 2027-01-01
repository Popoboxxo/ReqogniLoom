"""Drift guard for ``docs/FEATURE_CATALOG.md`` (generated, never hand-edited).

``scripts/generate_feature_catalog.py`` is the single source of truth: it derives
the page from the workflow registry, the artifact-backing registry, the REST
URLconf, the ViewSet ``@action`` decorators, the MCP tool manifest and the
frontend route table. This test compares the page **as written** against a fresh
render and never rewrites it, so CI can never silently "fix" a drifted claim —
the same contract ``scripts/tests/test_doc_number_drift.py`` and
``docs/agent-templates/test_mcp_group_table_drift.py`` follow.

The assertions are deliberately separate, because they fail for different
reasons:

* **stale page** — the registries moved and nobody regenerated;
* **unresolved reference** — the page (or the generator's authored mapping)
  claims something no registry backs. That is the failure mode the whole
  "derived, not hand-maintained" design exists to prevent, so it gets its own
  assertion with the full problem list;
* **blind gate** — the parser that feeds the completeness check cannot see a
  registration the URLconf actually contains. That failure mode was live before
  #issue: the router regex required ``r"..."`` in lowercase, so a legal
  ``router.register("widgets", ...)`` was invisible *and* the completeness check
  stayed green because both sides came from the same parse. The cross-check and
  the spelling test below exist to keep that closed.

CI wiring: the explicit pytest file list of the ``agent-templates-test`` job in
``.github/workflows/ci.yml``. ``test_ci_runs_this_guard`` fails if that entry is
dropped, because an unguarded drift test is exactly how the numbers in
``CODEBASE_OVERVIEW.md`` rotted before ``DOC-008``.
"""
from __future__ import annotations

import dataclasses
import importlib.util
import re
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


# ---------------------------------------------------------------------------
# Page state and reference resolution
# ---------------------------------------------------------------------------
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
        f"DOCS-DRIFT: {_catalog_module.CATALOG_REL.as_posix()} does not match "
        "the registries; regenerate: "
        "python3 scripts/generate_feature_catalog.py --write"
    )


def _documented_paths() -> set[str]:
    """Every REST path the catalog names, converter-collapsed."""
    documented = {_catalog_module.route_key(row.rest) for row in CATALOG.entities}
    for area in CATALOG.areas:
        for row in area.rows:
            documented.update(_catalog_module.route_key(rest) for rest in row.rest)
    return documented


def test_every_router_collection_is_documented() -> None:
    """No router registration may exist without a row that names it."""
    documented = _documented_paths()
    undocumented = [
        path
        for path in CATALOG.canonical_collections
        if not _catalog_module.documented_path(path, documented)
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


def test_workflow_registry_is_fully_tabulated() -> None:
    """Every workflow-tracked item type owns a §3 row (not just an area mention).

    The previous version of this test added the registry's own item types to the
    set it compared against, so it could never fail: deleting the ``Interview``
    row left it green. The comparison is now against the table rows only.
    """
    tabulated = {row.entity for row in CATALOG.entities}
    missing = sorted(
        {item for item, _preset in CATALOG.workflow_presets} - tabulated
    ) + sorted(set(CATALOG.tier_driven) - tabulated)
    assert not missing, (
        "workflow item type(s) in backend/workflow/item_types.py have no entity row "
        f"in §3: {missing}"
    )


def test_removing_a_workflow_entity_row_fails_validation() -> None:
    """The same invariant is enforced by ``validate()``, so ``--check`` bites too.

    Without this, the invariant would only exist in the test: the CLI — which is
    what a contributor actually runs — would still report a green page.
    """
    without_interview = tuple(
        row for row in CATALOG.entities if row.entity != "Interview"
    )
    broken = dataclasses.replace(CATALOG, entities=without_interview)
    problems = _catalog_module.validate(broken)
    assert any("Interview" in problem for problem in problems), (
        "validate() did not notice the missing Interview row: " f"{problems}"
    )


# ---------------------------------------------------------------------------
# The parser must see what it claims to see
# ---------------------------------------------------------------------------
def test_router_registrations_are_parsed_in_every_legal_spelling() -> None:
    """``r"..."``, ``"..."``, underscores, upper case and multi-line all parse."""
    text = (
        'router.register(r"widgets", WidgetViewSet)\n'
        'router.register("gadgets", GadgetViewSet)\n'
        'router.register(r"sub_things", SubThingViewSet)\n'
        'router.register(\n'
        '    r"multi",\n'
        '    MultiViewSet,\n'
        ')\n'
        'router.register(r"Mixed-Case9", MixedViewSet)\n'
    )
    entries, _includes = _catalog_module.parse_rest_urlconf(text)
    assert [entry.template for entry in entries] == [
        "widgets/",
        "gadgets/",
        "sub_things/",
        "multi/",
        "Mixed-Case9/",
    ]


def test_dynamic_registration_is_detected_as_unparsed() -> None:
    """A loop-based registration is one call site and zero parsed entries."""
    loop_text = (
        "for prefix, view in REGISTRY:\n"
        "    router.register(prefix, view)\n"
    )
    assert len(_catalog_module._ROUTER_SITE_RE.findall(loop_text)) == 1
    entries, _includes = _catalog_module.parse_rest_urlconf(loop_text)
    assert entries == (), (
        "a dynamic registration must stay visible via the site counter instead of "
        "silently parsing as nothing"
    )


def test_router_site_cross_check_reports_a_divergence() -> None:
    """The completeness gate is not fed by its own blind spot."""
    broken = dataclasses.replace(CATALOG, router_sites=CATALOG.router_sites + 1)
    problems = _catalog_module.validate(broken)
    assert any("call site" in problem for problem in problems), (
        "a registration the parser missed did not fail validation: " f"{problems}"
    )


def test_action_routes_are_materialised() -> None:
    """``@action`` routes are derived, not asserted, and stay under the API mount."""
    prefix = CATALOG.api_prefix + "/"
    assert CATALOG.action_routes, "no @action route was derived at all"
    assert all(route.path.startswith(prefix) for route in CATALOG.action_routes)
    assert len(CATALOG.action_routes) >= len(CATALOG.action_viewsets)
    # Inherited actions are the reason sites and routes differ; if the parse ever
    # stopped resolving base classes this number would collapse to zero.
    assert CATALOG.inherited_action_routes, (
        "no inherited @action route was resolved — the base-class closure is broken"
    )


def test_frontend_route_buckets_are_disjoint_and_raw() -> None:
    """The three UI buckets do not overlap and keep the templates as written."""
    routes = CATALOG.frontend_routes
    buckets = {"pages": set(routes.pages), "templates": set(routes.templates)}
    buckets["excluded"] = {route for route, _reason in routes.excluded}
    sizes = sum(len(bucket) for bucket in buckets.values())
    assert sizes == len(routes.raw), (
        "the buckets do not cover the raw route table exactly once: "
        f"{sizes} entries in the buckets, {len(routes.raw)} raw templates"
    )
    assert "/diagrams/:id/canvas" in routes.raw, (
        "the raw template of the canvas editor is gone — the parser is collapsing "
        "parameters again"
    )
    assert "/diagrams/canvas" not in routes.raw, (
        "a collapsed 'page' path reappeared — that spelling does not occur in the "
        "source and cannot be verified"
    )
    for page in routes.pages:
        assert ":" not in page, f"{page} is a template, not a page"


def test_ui_references_are_raw_templates_or_named_surfaces() -> None:
    """Every §4 UI cell is either a raw route or an asserted ``file#Symbol``."""
    for area in CATALOG.areas:
        for row in area.rows:
            for entry in row.ui:
                assert entry.startswith("/") or "#" in entry, (
                    f"{row.fid}: {entry!r} is neither a route nor a file#Symbol pair"
                )


# ---------------------------------------------------------------------------
# CLI behaviour
# ---------------------------------------------------------------------------
def test_check_exits_one_on_a_stale_page(monkeypatch, tmp_path: Path) -> None:
    """``--check`` fails when the committed page disagrees with the registries."""
    page = tmp_path / "FEATURE_CATALOG.md"
    page.write_text("stale\n", encoding="utf-8")
    monkeypatch.setattr(_catalog_module, "CATALOG_REL", page)
    assert _catalog_module.main(["--check"]) == 1


def test_check_exits_zero_on_a_current_page(monkeypatch, tmp_path: Path) -> None:
    """``--check`` passes on a freshly rendered page and writes nothing."""
    page = tmp_path / "FEATURE_CATALOG.md"
    page.write_text(_catalog_module.render(CATALOG), encoding="utf-8")
    monkeypatch.setattr(_catalog_module, "CATALOG_REL", page)
    before = page.read_text(encoding="utf-8")
    assert _catalog_module.main(["--check"]) == 0
    assert page.read_text(encoding="utf-8") == before


def test_write_refuses_a_target_outside_docs(monkeypatch, tmp_path: Path) -> None:
    """A symlinked or rerouted target cannot be written through (§A10)."""
    page = tmp_path / "FEATURE_CATALOG.md"
    monkeypatch.setattr(_catalog_module, "CATALOG_REL", page)
    assert _catalog_module.main(["--write"]) == 1
    assert not page.exists(), "the generator wrote outside docs/"


# ---------------------------------------------------------------------------
# Discoverability and CI wiring
# ---------------------------------------------------------------------------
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


def _ci_pytest_block(workflow: str) -> str:
    """The pytest invocation of the ``agent-templates-test`` job, and nothing else.

    The whole-file variant of this assertion passed for a file mentioned anywhere
    in ``ci.yml`` — including a comment or another job's install step. Scoping it
    to the one step that actually runs pytest is what makes it a gate.
    """
    job_start = workflow.index("agent-templates-test:")
    step_start = workflow.index("Run pytest", job_start)
    next_step = re.search(r"^      - name:", workflow[step_start:], re.MULTILINE)
    end = step_start + next_step.start() if next_step is not None else len(workflow)
    return workflow[step_start:end]


def test_ci_runs_this_guard() -> None:
    """The drift guard is in the CI job's explicit pytest list."""
    block = _ci_pytest_block(CI_WORKFLOW.read_text(encoding="utf-8"))
    assert "pytest" in block, "the extracted block is not a pytest invocation"
    assert "scripts/tests/test_feature_catalog_drift.py" in block, (
        "the agent-templates-test job in .github/workflows/ci.yml no longer runs "
        "scripts/tests/test_feature_catalog_drift.py — the drift gate would be "
        "green by absence."
    )
